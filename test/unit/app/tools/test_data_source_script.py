"""Tests of the addresses the data source download script (tools/data_source/data_source.py) requests."""

import importlib.util
import json
import os
import socket
import sys
from typing import (
    Any,
)

import pytest
from pytest_httpserver import HTTPServer
from werkzeug import Response

from galaxy.files.unittest_utils.ftp_server import serve_ftp_directory
from galaxy.util import galaxy_directory
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
)

SCRIPT_PATH = os.path.join(galaxy_directory(), "tools", "data_source", "data_source.py")
DATATYPES_CONF = os.path.join(galaxy_directory(), "lib", "galaxy", "config", "sample", "datatypes_conf.xml.sample")
# The servers of these tests listen on 127.0.0.1. 0.0.0.0 reaches the same servers and is not on the allowlist.
ALLOWED_HOST = "127.0.0.1"
REFUSED_HOST = "0.0.0.0"
PRIVATE_ADDRESS = "10.0.0.1"
ALLOWLIST = [ALLOWED_HOST]
REFUSED = "not permitted by server configuration"
UNVERIFIED = "Could not verify url"
# http(s) URLs are fetched with requests, which does not follow a redirect to a URL of another scheme
REDIRECT_NOT_ALLOWED = "A redirect to a URL that is not an http or https URL is not allowed"
DATA = "data from the data source\n"


def _load_script():
    spec = importlib.util.spec_from_file_location("data_source_script", SCRIPT_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


data_source = _load_script()


def _serve(port: int):
    server = HTTPServer(host=ALLOWED_HOST, port=port)
    server.start()
    try:
        yield server
    finally:
        server.clear()
        server.stop()


@pytest.fixture
def server():
    yield from _serve(0)


@pytest.fixture
def other_server():
    yield from _serve(0)


def _free_port_of_four_digits() -> int:
    for port in range(8100, 9999):
        with socket.socket() as sock:
            try:
                sock.bind((ALLOWED_HOST, port))
            except OSError:
                continue
            return port
    raise AssertionError("No free port")


@pytest.fixture
def four_digit_port_server():
    # a port that also reads as the last group of an IPv6 address
    yield from _serve(_free_port_of_four_digits())


@pytest.fixture
def closed_port():
    with socket.socket() as sock:
        sock.bind((ALLOWED_HOST, 0))
        return sock.getsockname()[1]


class Redirect(Response):
    """A redirect with the Location header as given. The server would quote some characters of it otherwise."""

    def __init__(self, location: str):
        super().__init__("", status=302)
        self.location_as_given = location

    def get_wsgi_headers(self, environ):
        headers = super().get_wsgi_headers(environ)
        headers["Location"] = self.location_as_given
        return headers


def refused_url(server: HTTPServer, path: str) -> str:
    return f"http://{REFUSED_HOST}:{server.port}{path}"


class Script:
    """Runs the script the way a job does: the first output file holds the job's parameters."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.output = tmp_path / "output.dat"

    def run(self, param_dict: dict, allowlist: list[str] | None = None, with_allowlist: bool = True) -> None:
        job_config: dict[str, Any] = {
            "GALAXY_ROOT_DIR": galaxy_directory(),
            "GALAXY_DATATYPES_CONF_FILE": DATATYPES_CONF,
            "TOOL_PROVIDED_JOB_METADATA_FILE": str(self.tmp_path / "galaxy.json"),
        }
        if with_allowlist:
            job_config["FETCH_URL_ALLOWLIST"] = ALLOWLIST if allowlist is None else allowlist
        params = {
            "param_dict": param_dict,
            "output_data": [{"out_data_name": "output", "ext": "txt", "file_name": str(self.output)}],
            "job_config": job_config,
        }
        self.output.write_text(json.dumps(params))
        self.monkeypatch.setattr(sys, "argv", [SCRIPT_PATH, str(self.output), "0"])
        data_source.__main__()

    def use_proxy(self, proxy: LocalServer) -> None:
        """Send http and ftp requests through ``proxy``, a local server that stands in for an outbound proxy."""
        self.monkeypatch.delenv("no_proxy")
        self.monkeypatch.setenv("http_proxy", proxy.url(path=""))
        self.monkeypatch.setenv("ftp_proxy", proxy.url(path=""))

    def run_refused(self, param_dict: dict, **kwd) -> str:
        with pytest.raises(SystemExit) as exc_info:
            self.run(param_dict, **kwd)
        return str(exc_info.value.code)


@pytest.fixture
def script(tmp_path, monkeypatch):
    # request the local servers directly, whatever proxy the environment names
    monkeypatch.setenv("no_proxy", "*")
    return Script(tmp_path, monkeypatch)


def url_params(url: str, per_output: bool, method: str) -> dict:
    """The parameters of a job that fetches ``url``, in one of the two forms the script reads a URL from."""
    param_dict = {"URL_method": method, "incoming_request_params": {"query": "1"}}
    if per_output:
        param_dict["GALAXY|output|URL"] = url
    else:
        param_dict["URL"] = url
    return param_dict


url_forms = pytest.mark.parametrize("per_output", [False, True], ids=["URL", "per_output_URL"])
methods = pytest.mark.parametrize("method", ["get", "post"])


@url_forms
@methods
def test_allowed_address_is_downloaded(script, server, per_output, method):
    server.expect_request("/data", method=method.upper()).respond_with_data(DATA)
    script.run(url_params(server.url_for("/data"), per_output, method))
    assert script.output.read_text() == DATA
    (request, _), *_ = server.log
    if method == "post":
        assert request.form["query"] == "1"


@url_forms
@methods
def test_refused_address_is_not_requested(script, server, per_output, method):
    server.expect_request("/data").respond_with_data(DATA)
    message = script.run_refused(url_params(refused_url(server, "/data"), per_output, method))
    assert REFUSED in message
    assert server.log == []
    assert script.output.read_text() == ""


def test_per_output_url_is_checked_when_url_is_allowed(script, server):
    server.expect_request("/data").respond_with_data(DATA)
    param_dict = url_params(refused_url(server, "/data"), per_output=True, method="get")
    param_dict["URL"] = server.url_for("/data")
    assert REFUSED in script.run_refused(param_dict)
    assert server.log == []


def test_local_address_is_refused_without_an_allowlist(script, server):
    server.expect_request("/data").respond_with_data(DATA)
    param_dict = url_params(server.url_for("/data"), per_output=False, method="get")
    assert REFUSED in script.run_refused(param_dict, allowlist=[])
    assert server.log == []


def test_local_address_is_refused_when_the_job_has_no_allowlist(script, server):
    # a job that was prepared before the allowlist was passed to the script
    server.expect_request("/data").respond_with_data(DATA)
    param_dict = url_params(server.url_for("/data"), per_output=False, method="get")
    assert REFUSED in script.run_refused(param_dict, with_allowlist=False)
    assert server.log == []
    assert script.output.read_text() == ""


def test_allowlist_takes_networks(script, server):
    server.expect_request("/data").respond_with_data(DATA)
    script.run(url_params(server.url_for("/data"), per_output=False, method="get"), allowlist=["127.0.0.0/24"])
    assert script.output.read_text() == DATA


@methods
def test_redirect_to_allowed_address_is_followed(script, server, other_server, method):
    server.expect_request("/moved").respond_with_data(
        "", status=302, headers={"Location": other_server.url_for("/data")}
    )
    other_server.expect_request("/data", method="GET").respond_with_data(DATA)
    script.run(url_params(server.url_for("/moved"), per_output=False, method=method))
    assert script.output.read_text() == DATA


@url_forms
@methods
def test_redirect_to_refused_address_is_not_followed(script, server, other_server, per_output, method):
    server.expect_request("/moved").respond_with_data(
        "", status=302, headers={"Location": refused_url(other_server, "/data")}
    )
    other_server.expect_request("/data").respond_with_data(DATA)
    message = script.run_refused(url_params(server.url_for("/moved"), per_output, method))
    assert REFUSED in message
    assert len(server.log) == 1
    assert other_server.log == []
    assert script.output.read_text() == ""


def test_second_redirect_to_refused_address_is_not_followed(script, server, other_server):
    server.expect_request("/moved").respond_with_data("", status=302, headers={"Location": server.url_for("/again")})
    server.expect_request("/again").respond_with_data(
        "", status=307, headers={"Location": refused_url(other_server, "/data")}
    )
    other_server.expect_request("/data").respond_with_data(DATA)
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert REFUSED in message
    assert len(server.log) == 2
    assert other_server.log == []


def test_redirect_to_other_scheme_is_not_followed(script, server, tmp_path):
    marker = tmp_path / "marker.txt"
    marker.write_text("MARKER")
    server.expect_request("/moved").respond_with_data("", status=302, headers={"Location": marker.as_uri()})
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert "not allowed" in message
    assert script.output.read_text() == ""


def test_other_scheme_is_not_requested(script, tmp_path):
    marker = tmp_path / "marker.txt"
    marker.write_text("MARKER")
    message = script.run_refused(url_params(marker.as_uri(), per_output=False, method="get"))
    assert "has not sent back a URL parameter" in message
    assert script.output.read_text() == ""


def test_ftp_url_of_refused_address_is_not_requested(script, closed_port):
    url = f"ftp://{REFUSED_HOST}:{closed_port}/data.txt"
    message = script.run_refused(url_params(url, per_output=False, method="get"))
    assert REFUSED in message
    assert script.output.read_text() == ""


def test_redirect_to_ftp_url_of_refused_address_is_not_followed(script, server, closed_port):
    url = f"ftp://{REFUSED_HOST}:{closed_port}/data.txt"
    server.expect_request("/moved").respond_with_data("", status=302, headers={"Location": url})
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert REDIRECT_NOT_ALLOWED in message
    assert script.output.read_text() == ""


def test_http_url_with_user_name_is_checked_and_requested_at_its_host(script, server, other_server):
    # requests takes what precedes the @ as credentials: the host that follows is checked and connected to.
    server.expect_request("/data").respond_with_data(DATA)
    script.run(url_params(f"http://user@{ALLOWED_HOST}:{server.port}/data", per_output=False, method="get"))
    assert script.output.read_text() == DATA

    other_server.expect_request("/data").respond_with_data(DATA)
    url = f"http://user@{REFUSED_HOST}:{other_server.port}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"))
    assert REFUSED in message
    assert other_server.log == []
    assert script.output.read_text() == ""


def test_connection_goes_to_the_address_that_was_checked(script, server, fake_dns: FakeDns):
    # the lookups are those of the check of the URL and of the connection
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    server.expect_request("/data").respond_with_data(DATA)
    url = f"http://changing.example:{server.port}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"), allowlist=[])
    assert REFUSED in message
    assert server.log == []
    assert script.output.read_text() == ""


def test_redirect_connection_goes_to_the_address_that_was_checked(script, server, other_server, fake_dns: FakeDns):
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [REFUSED_HOST])
    url = f"http://changing.example:{other_server.port}/data"
    server.expect_request("/moved").respond_with_data("", status=302, headers={"Location": url})
    other_server.expect_request("/data").respond_with_data(DATA)
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert REFUSED in message
    assert other_server.log == []
    assert script.output.read_text() == ""


def test_host_name_of_allowed_address_is_downloaded(script, server, fake_dns: FakeDns):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    server.expect_request("/data").respond_with_data(DATA)
    script.run(url_params(f"http://internal.example:{server.port}/data", per_output=False, method="get"))
    assert script.output.read_text() == DATA


@pytest.fixture
def ftp_server(tmp_path):
    root = tmp_path / "ftp_root"
    root.mkdir()
    (root / "data.txt").write_text(DATA)
    with serve_ftp_directory(str(root)) as (host, port):
        assert host == ALLOWED_HOST
        yield port


def test_ftp_url_of_allowed_address_is_downloaded(script, ftp_server):
    url = f"ftp://{ALLOWED_HOST}:{ftp_server}/data.txt"
    script.run(url_params(url, per_output=False, method="get"))
    assert script.output.read_text() == DATA


def test_redirect_to_ftp_url_of_allowed_address_is_not_followed(script, server, ftp_server):
    url = f"ftp://{ALLOWED_HOST}:{ftp_server}/data.txt"
    server.expect_request("/moved").respond_with_data("", status=302, headers={"Location": url})
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert REDIRECT_NOT_ALLOWED in message
    assert script.output.read_text() == ""


def test_ftp_connection_goes_to_the_address_that_was_checked(script, ftp_server, fake_dns: FakeDns):
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    url = f"ftp://changing.example:{ftp_server}/data.txt"
    message = script.run_refused(url_params(url, per_output=False, method="get"), allowlist=[])
    assert REFUSED in message
    assert script.output.read_text() == ""


NOT_A_HOST = "not a host name"
AMBIGUOUS = "ambiguous"
# Hosts that urllib and the check of the URL could read differently, with what the script answers to an http
# and to an ftp URL of them. {port} is the port of a server on 127.0.0.1.
HOST_FORMS = [
    # http.client splits the port off at the last colon and would connect to 127.0.0.1
    ("::ffff:7f00:1:{port}", UNVERIFIED, REFUSED),
    ("::1:{port}", UNVERIFIED, REFUSED),
    ("[::1]:{port}", UNVERIFIED, UNVERIFIED),
    ("[::ffff:127.0.0.1]:{port}", UNVERIFIED, UNVERIFIED),
    ("0.0.0.0:", UNVERIFIED, UNVERIFIED),
    # urllib unquotes the host, once for http and twice for ftp
    ("0.0.0.0%2F.name.invalid:{port}", UNVERIFIED, UNVERIFIED),
    ("0.0.0.0%252F.name.invalid:{port}", UNVERIFIED, UNVERIFIED),
    ("127.0.0.1%09.name.invalid:{port}", UNVERIFIED, UNVERIFIED),
    # numbers that are not an IP address are read as one in more than one way
    ("0127.0.0.1:{port}", NOT_A_HOST, NOT_A_HOST),
    ("127.1:{port}", NOT_A_HOST, NOT_A_HOST),
    ("2130706433:{port}", NOT_A_HOST, NOT_A_HOST),
    ("0x7f.0.0.1:{port}", NOT_A_HOST, NOT_A_HOST),
    ("0127.0.0.1.:{port}", NOT_A_HOST, NOT_A_HOST),
    # a backslash before the user name separator ends the host for some URL readers
    ("127.0.0.1\\@0.0.0.0:{port}", AMBIGUOUS, AMBIGUOUS),
    # an IPv6 zone id
    ("[::1%25lo0]:{port}", UNVERIFIED, UNVERIFIED),
    ("::1%25%25400.0.0.0", NOT_A_HOST, NOT_A_HOST),
]
# 127.0.0.1 is allowed where a redirect is followed from it, so leave out the forms that name it
REDIRECT_HOST_FORMS = [form for form in HOST_FORMS if not form[0].startswith(("::ffff:", "[::ffff:127.0.0.1]"))]


@pytest.fixture
def ipv4_only_lookups(fake_dns: FakeDns) -> None:
    """Answer the lookups urllib makes for ftp hosts without brackets with an address that is never allowed."""
    fake_dns.set("::ffff:7f00:1", [PRIVATE_ADDRESS])
    fake_dns.set("::1", [PRIVATE_ADDRESS])


@pytest.mark.usefixtures("ipv4_only_lookups")
@pytest.mark.parametrize("host,http_message,ftp_message", HOST_FORMS)
@pytest.mark.parametrize("scheme", ["http", "ftp"])
def test_host_is_checked_as_it_is_requested(script, four_digit_port_server, scheme, host, http_message, ftp_message):
    server = four_digit_port_server
    server.expect_request("/data").respond_with_data(DATA)
    url = f"{scheme}://{host.format(port=server.port)}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"), allowlist=[])
    assert (http_message if scheme == "http" else ftp_message) in message
    assert server.log == []
    assert script.output.read_text() == ""


@pytest.mark.usefixtures("ipv4_only_lookups")
@pytest.mark.parametrize("host,http_message,ftp_message", REDIRECT_HOST_FORMS)
@pytest.mark.parametrize("scheme", ["http", "ftp"])
def test_redirect_host_is_checked_as_it_is_requested(
    script, server, four_digit_port_server, scheme, host, http_message, ftp_message
):
    other_server = four_digit_port_server
    url = f"{scheme}://{host.format(port=other_server.port)}/data"
    server.expect_request("/moved").respond_with_response(Redirect(url))
    other_server.expect_request("/data").respond_with_data(DATA)
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    if scheme == "ftp" and ftp_message in (REFUSED, UNVERIFIED):
        # The host is read in one way only, so the redirect is refused for its scheme before the host is looked up.
        ftp_message = REDIRECT_NOT_ALLOWED
    assert (http_message if scheme == "http" else ftp_message) in message
    assert other_server.log == []
    assert script.output.read_text() == ""


def test_redirect_to_ftp_host_with_zone_id_is_not_followed(script, server):
    server.expect_request("/moved").respond_with_response(Redirect("ftp://::1%25%25400.0.0.0/data"))
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert NOT_A_HOST in message
    assert script.output.read_text() == ""


# A proxy is sent the whole URL. One that ends the host only at a slash would request 0.0.0.0 for these.
@pytest.mark.parametrize("delimiter", ["#", "?"])
def test_http_url_with_user_name_separator_before_the_path_is_not_requested(script, server, delimiter):
    server.expect_request("/").respond_with_data(DATA)
    url = f"http://{ALLOWED_HOST}:{server.port}{delimiter}@{REFUSED_HOST}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"))
    assert AMBIGUOUS in message
    assert server.log == []
    assert script.output.read_text() == ""


def test_ftp_url_with_backslash_in_host_is_not_requested(script, closed_port):
    url = f"ftp://{REFUSED_HOST}\\@{ALLOWED_HOST}:{closed_port}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"))
    assert AMBIGUOUS in message
    assert script.output.read_text() == ""


def test_redirect_to_ftp_url_with_backslash_in_host_is_not_followed(script, server, closed_port):
    url = f"ftp://{REFUSED_HOST}\\@{ALLOWED_HOST}:{closed_port}/data"
    server.expect_request("/moved").respond_with_response(Redirect(url))
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert AMBIGUOUS in message
    assert script.output.read_text() == ""


@pytest.mark.parametrize("delimiter", ["#", "?"])
def test_redirect_without_path_is_not_followed(script, server, other_server, delimiter):
    # requests sends the URL of a redirect on as it is, without a slash after the host that would end the host
    # for every reader of the URL
    url = f"http://{ALLOWED_HOST}:{other_server.port}{delimiter}@{REFUSED_HOST}/data"
    server.expect_request("/moved").respond_with_response(Redirect(url))
    other_server.expect_request("/").respond_with_data(DATA)
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert AMBIGUOUS in message
    assert other_server.log == []
    assert script.output.read_text() == ""


def test_query_and_fragment_after_the_path_may_hold_any_character(script, server):
    server.expect_request("/data").respond_with_data(DATA)
    url = server.url_for("/data") + "?a=b@c\\d#e@f\\g"
    script.run(url_params(url, per_output=False, method="get"))
    assert script.output.read_text() == DATA
    (request, _), *_ = server.log
    assert request.args["a"] == "b@c\\d"


def test_output_is_empty_when_the_data_source_does_not_answer(script, closed_port):
    url = f"http://{ALLOWED_HOST}:{closed_port}/data"
    message = script.run_refused(url_params(url, per_output=False, method="get"))
    assert "may be off line" in message
    assert script.output.read_text() == ""


def test_public_host_is_requested_through_a_proxy(script, local_http_server: LocalServer, fake_dns: FakeDns):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    script.use_proxy(local_http_server)
    script.run(url_params("http://public.example/data", per_output=False, method="get"), allowlist=[])
    assert script.output.read_bytes() == LocalServer.BODY
    assert [request.path for request in local_http_server.requests] == ["http://public.example/data"]


def test_public_ftp_host_is_requested_through_a_proxy(script, local_http_server: LocalServer, fake_dns: FakeDns):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    script.use_proxy(local_http_server)
    script.run(url_params("ftp://public.example/data", per_output=False, method="get"), allowlist=[])
    assert script.output.read_bytes() == LocalServer.BODY
    assert [request.path for request in local_http_server.requests] == ["ftp://public.example/data"]


@pytest.mark.parametrize("scheme", ["http", "ftp"])
def test_local_address_is_not_requested_through_a_proxy(script, local_http_server: LocalServer, scheme):
    script.use_proxy(local_http_server)
    message = script.run_refused(url_params(f"{scheme}://{PRIVATE_ADDRESS}/data", per_output=False, method="get"))
    assert REFUSED in message
    assert local_http_server.requests == []


# A proxy that ends the host only at a slash, or takes a backslash for a slash, would request 10.0.0.1 for these.
@pytest.mark.parametrize(
    "url",
    [
        "http://public.example#@10.0.0.1/data",
        "http://public.example?@10.0.0.1/data",
        "ftp://public.example#@10.0.0.1/data",
        "ftp://public.example?@10.0.0.1/data",
        "ftp://10.0.0.1\\@public.example/data",
    ],
)
def test_url_a_proxy_could_read_differently_is_not_sent_to_it(
    script, local_http_server: LocalServer, fake_dns: FakeDns, url
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    script.use_proxy(local_http_server)
    message = script.run_refused(url_params(url, per_output=False, method="get"), allowlist=[])
    assert AMBIGUOUS in message
    assert local_http_server.requests == []
    assert script.output.read_text() == ""


def test_redirect_a_proxy_could_read_differently_is_not_sent_to_it(
    script, server, local_http_server: LocalServer, fake_dns: FakeDns
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    script.use_proxy(local_http_server)
    # the first request goes to the local server directly
    script.monkeypatch.setenv("no_proxy", ALLOWED_HOST)
    server.expect_request("/moved").respond_with_response(Redirect("ftp://10.0.0.1\\@public.example/data"))
    message = script.run_refused(url_params(server.url_for("/moved"), per_output=False, method="get"))
    assert AMBIGUOUS in message
    assert local_http_server.requests == []


def test_number_a_proxy_could_read_differently_is_not_sent_to_it(
    script, local_http_server: LocalServer, fake_dns: FakeDns
):
    # a lookup that reads a part with a leading zero as octal takes this for a public address, 87.0.0.1
    fake_dns.set("0127.0.0.1", ["87.0.0.1"])
    script.use_proxy(local_http_server)
    message = script.run_refused(url_params("http://0127.0.0.1/data", per_output=False, method="get"), allowlist=[])
    assert NOT_A_HOST in message
    assert local_http_server.requests == []
