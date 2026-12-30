#!/usr/bin/env python
# Retrieves data from external data source applications and stores in a dataset file.
# Data source application parameters are temporarily stored in the dataset file.
import ipaddress
import json
import os
import re
import sys
from urllib.parse import (
    urlencode,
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
    ValidatingHTTPHandler,
    ValidatingHTTPSHandler,
    ValidatingRedirectHandler,
)
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    get_charset_from_http_headers,
    stream_to_open_named_file,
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


class RedirectHandler(ValidatingRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_host_is_unambiguous(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_request(request, ip_allowlist):
    """Open ``request`` and follow its redirects, connecting only to addresses Galaxy may fetch data from.

    Local addresses are refused unless they are in ``ip_allowlist``, the parsed ``fetch_url_allowlist``.
    """
    validate_host_is_unambiguous(request.full_url)
    validate_non_local(request.full_url, ip_allowlist, schemes=URL_SCHEMES)
    opener = build_opener(
        RedirectHandler(ip_allowlist, schemes=URL_SCHEMES),
        ValidatingHTTPHandler(ip_allowlist),
        ValidatingHTTPSHandler(ip_allowlist),
        ValidatingFTPHandler(ip_allowlist),
    )
    return opener.open(request, timeout=DEFAULT_SOCKET_TIMEOUT)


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
        cur_URL = params["param_dict"].get("%s|%s|URL" % (GALAXY_PARAM_PREFIX, data_dict["out_data_name"]), URL)
        if not cur_URL or urlparse(cur_URL).scheme not in URL_SCHEMES:
            open(cur_filename, "w").write("")
            sys.exit("The remote data source application has not sent back a URL parameter in the request.")

        headers = get_default_headers()
        try:
            if URL_method == "get":
                req = Request(cur_URL, headers=headers)
            elif URL_method == "post":
                data = urlencode(params["param_dict"]["incoming_request_params"]).encode("utf-8")
                req = Request(cur_URL, data=data, headers=headers)
            else:
                raise Exception("Unknown URL_method specified: %s" % URL_method)
            page = open_request(req, ip_allowlist)
        except MessageException as e:
            sys.exit(str(e))
        except Exception as e:
            sys.exit("The remote data source application may be off line, please try again later. Error: %s" % str(e))
        if max_file_size:
            file_size = int(page.info().get("Content-Length", 0))
            if file_size > max_file_size:
                sys.exit(
                    "The size of the data (%d bytes) you have requested exceeds the maximum allowed (%d bytes) on this server."
                    % (file_size, max_file_size)
                )
        try:
            cur_filename = stream_to_open_named_file(
                page,
                os.open(cur_filename, os.O_WRONLY | os.O_TRUNC | os.O_CREAT),
                cur_filename,
                source_encoding=get_charset_from_http_headers(page.headers),
            )
        except Exception as e:
            sys.exit("Unable to fetch %s:\n%s" % (cur_URL, e))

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
