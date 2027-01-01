#!/usr/bin/env python
# Retrieves data from external data source applications and stores in a dataset file.
# Data source application parameters are temporarily stored in the dataset file.
import ipaddress
import json
import os
import re
import sys
from contextlib import contextmanager
from urllib.parse import (
    urlencode,
    urljoin,
    urlparse,
)
from urllib.request import (
    build_opener,
    Request,
)

from galaxy.datatypes import sniff
from galaxy.datatypes.registry import Registry
from galaxy.exceptions import (
    MessageException,
    RequestParameterInvalidException,
)
from galaxy.files.uris import (
    validate_non_local,
    ValidatingFTPHandler,
    ValidatingSession,
)
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    get_charset_from_http_headers,
    stream_to_path,
)
from galaxy.util.config_parsers import parse_allowlist_ips
from galaxy.util.user_agent import get_default_headers

GALAXY_PARAM_PREFIX = "GALAXY"
GALAXY_ROOT_DIR = os.path.realpath(os.path.join(os.path.dirname(__file__), os.pardir, os.pardir))
GALAXY_DATATYPES_CONF_FILE = os.path.join(GALAXY_ROOT_DIR, "datatypes_conf.xml")
URL_SCHEMES = ("http", "https", "ftp")
# what follows the scheme of a URL, up to the first slash
AUTHORITY = re.compile(r"[^:]+://([^/]*)")
AMBIGUOUS_AUTHORITY = re.compile(r"\\|[?#].*@", re.DOTALL)
PORT = re.compile(r":[0-9]*$")
NUMBER = re.compile(r"[0-9]+|0[xX][0-9A-Fa-f]*")


def validate_host_is_unambiguous(url):
    """Refuse a URL of which an outbound proxy could read the host differently from Galaxy.

    Galaxy checks the address of the host and connects to that address. A proxy for http or ftp is sent the
    whole URL instead and finds the host in it itself.
    """
    # urllib ends the host at the first slash, question mark or number sign. Other readers end it only at a
    # slash, or take a backslash for a slash.
    authority = AUTHORITY.match(url)
    if not authority or AMBIGUOUS_AUTHORITY.search(authority.group(1)):
        raise RequestParameterInvalidException("The host of this URL is ambiguous.")
    # A host that ends in a number is an address. Only the usual notation is read the same way everywhere.
    host = PORT.sub("", authority.group(1).rpartition("@")[2]).rstrip(".")
    if NUMBER.fullmatch(host.rpartition(".")[2]):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            raise RequestParameterInvalidException(f"{host!r} is not a host name or an IP address.")


class _CheckedSession(ValidatingSession):
    """A session that also refuses a redirect to a URL with an ambiguous host, or to one that is not http(s).

    requests sends a redirect target on as it is given, and it does not fetch URLs of other schemes.
    """

    def get_redirect_target(self, resp):
        target = super().get_redirect_target(resp)
        if target is not None:
            url = urljoin(resp.url, target)
            validate_host_is_unambiguous(url)
            if urlparse(url).scheme.lower() not in ("http", "https"):
                raise RequestParameterInvalidException(
                    "A redirect to a URL that is not an http or https URL is not allowed."
                )
        return target


@contextmanager
def _open_remote_source(url, method, incoming_request_params, headers, ip_allowlist):
    """Open ``url`` and follow its redirects, connecting only to addresses Galaxy may fetch data from.

    Local addresses are refused unless they are in ``ip_allowlist``, the parsed ``fetch_url_allowlist``.
    """
    scheme = urlparse(url).scheme
    if method not in ("get", "post"):
        raise ValueError(f"Unknown URL_method specified: {method}")
    validate_host_is_unambiguous(url)
    validate_non_local(url, ip_allowlist, schemes=URL_SCHEMES)

    if scheme == "ftp":
        data = urlencode(incoming_request_params).encode("utf-8") if method == "post" else None
        request = Request(url, data=data, headers=headers)
        opener = build_opener(ValidatingFTPHandler(ip_allowlist))
        with opener.open(request, timeout=DEFAULT_SOCKET_TIMEOUT) as response:
            yield response, response.headers
        return

    data = incoming_request_params if method == "post" else None
    with _CheckedSession(ip_allowlist) as session:
        request_method = session.get if method == "get" else session.post
        with request_method(
            url,
            data=data,
            headers=headers,
            stream=True,
            timeout=DEFAULT_SOCKET_TIMEOUT,
        ) as response:
            response.raise_for_status()
            response.raw.decode_content = True
            yield response.raw, response.headers


def __main__():
    if len(sys.argv) >= 3:
        max_file_size = int(sys.argv[2])
    else:
        max_file_size = 0

    with open(sys.argv[1]) as fh:
        params = json.load(fh)
    # The parameters are not left in the dataset when the download fails.
    open(sys.argv[1], "w").close()

    out_data_name = params["output_data"][0]["out_data_name"]

    URL = params["param_dict"].get("URL", None)  # using exactly URL indicates that only one dataset is being downloaded
    URL_method = params["param_dict"].get("URL_method", "get")
    # A job without an allowlist is checked against an empty one: local addresses are refused for it.
    ip_allowlist = parse_allowlist_ips(params["job_config"].get("FETCH_URL_ALLOWLIST") or [])

    datatypes_registry = Registry()
    datatypes_registry.load_datatypes(
        root_dir=params["job_config"]["GALAXY_ROOT_DIR"],
        config=params["job_config"]["GALAXY_DATATYPES_CONF_FILE"],
    )

    for data_dict in params["output_data"]:
        cur_filename = data_dict["file_name"]
        cur_URL = params["param_dict"].get("{}|{}|URL".format(GALAXY_PARAM_PREFIX, data_dict["out_data_name"]), URL)
        if not cur_URL or urlparse(cur_URL).scheme not in URL_SCHEMES:
            open(cur_filename, "w").write("")
            sys.exit("The remote data source application has not sent back a URL parameter in the request.")

        headers = get_default_headers()
        try:
            remote_source = _open_remote_source(
                cur_URL,
                URL_method,
                params["param_dict"].get("incoming_request_params", {}),
                headers,
                ip_allowlist,
            )
            page, response_headers = remote_source.__enter__()
        except MessageException as e:
            sys.exit(str(e))
        except Exception as e:
            sys.exit("The remote data source application may be off line, please try again later. Error: %s" % str(e))
        try:
            if max_file_size:
                file_size = int(response_headers.get("Content-Length", 0))
                if file_size > max_file_size:
                    sys.exit(
                        f"The size of the data ({file_size} bytes) you have requested exceeds the maximum allowed "
                        f"({max_file_size} bytes) on this server."
                    )
            cur_filename = stream_to_path(
                page,
                cur_filename,
                source_encoding=get_charset_from_http_headers(response_headers),
            )
        except Exception as e:
            sys.exit(f"Unable to fetch {cur_URL}:\n{e}")
        finally:
            remote_source.__exit__(None, None, None)

        # here import checks that upload tool performs
        try:
            ext = sniff.handle_uploaded_dataset_file(cur_filename, datatypes_registry, ext=data_dict["ext"])
        except Exception as e:
            sys.exit(str(e))

        tool_provided_metadata = {out_data_name: {"ext": ext}}

        with open(params["job_config"]["TOOL_PROVIDED_JOB_METADATA_FILE"], "w") as json_file:
            json.dump(tool_provided_metadata, json_file)


if __name__ == "__main__":
    __main__()
