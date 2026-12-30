import ipaddress
import threading
from http.server import (
    BaseHTTPRequestHandler,
    HTTPServer,
)

import pytest

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.uris import refuse_private_addresses
from ._util import configured_file_sources

INTERNAL = "169.254.169.254"
# optional packages some plugins need before they can be built
REQUIRED_MODULES = {"webdav": "webdav4", "rspace": "rspace_client", "huggingface": "huggingface_hub"}


@pytest.mark.parametrize(
    "conf",
    [
        {"type": "ftp", "host": INTERNAL},
        {"type": "s3fs", "endpoint_url": f"http://{INTERNAL}", "anon": True, "bucket": "b"},
        {"type": "webdav", "base_url": f"http://{INTERNAL}", "root": "/"},
        {"type": "dataverse", "url": f"http://{INTERNAL}"},
        {"type": "inveniordm", "url": f"http://{INTERNAL}"},
        {"type": "elabftw", "endpoint": f"http://{INTERNAL}", "api_key": "key"},
        {"type": "rspace", "endpoint": f"http://{INTERNAL}", "api_key": "key"},
        {"type": "huggingface", "endpoint": f"http://{INTERNAL}"},
    ],
    ids=lambda conf: conf["type"],
)
def test_user_template_source_refuses_this_servers_network(conf):
    if module := REQUIRED_MODULES.get(conf["type"]):
        pytest.importorskip(module)
    file_sources = configured_file_sources([{"id": "mine", "doc": "user source", "scheme": "gxuserfiles", **conf}])
    file_source = file_sources.get_file_source_path("gxuserfiles://mine/").file_source
    with pytest.raises(ConfigDoesNotAllowException, match="fetch_url_allowlist"):
        file_source.list("/")


def test_allowlisted_user_source_and_admin_source_connect(ftp_server, tmp_path):
    (ftp_server.root / "a.txt").write_text("a")
    conf = {"type": "ftp", "host": ftp_server.host, "port": ftp_server.port, "doc": "ftp"}
    allowlisted = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(ftp_server.host)])

    user_source = {"id": "mine", "scheme": "gxuserfiles", **conf}
    refused = configured_file_sources([user_source]).get_file_source_path("gxuserfiles://mine/").file_source
    with pytest.raises(ConfigDoesNotAllowException):
        refused.list("/")
    with pytest.raises(ConfigDoesNotAllowException):
        refused.realize_to("/a.txt", str(tmp_path / "a.txt"))
    entries, _ = (
        configured_file_sources([user_source], allowlisted)
        .get_file_source_path("gxuserfiles://mine/")
        .file_source.list("/")
    )
    assert [entry.name for entry in entries] == ["a.txt"]

    admin_source = {"id": "shared", **conf}
    entries, _ = configured_file_sources([admin_source]).get_file_source_path("gxfiles://shared/").file_source.list("/")
    assert [entry.name for entry in entries] == ["a.txt"]


@pytest.mark.parametrize("address", [f"http://{INTERNAL}\\@1.1.1.1/", "::1", "[::1]:21"])
def test_disguised_and_ipv6_addresses_refused(address):
    with pytest.raises(ConfigDoesNotAllowException):
        refuse_private_addresses([address], [], "test source")


@pytest.mark.parametrize("address", ["http:///latest", "/latest", "http://"])
def test_address_without_a_host_refused(address):
    with pytest.raises(RequestParameterInvalidException):
        refuse_private_addresses([address], [], "test source")


def _user_source(conf):
    file_sources = configured_file_sources([{"id": "mine", "doc": "user source", "scheme": "gxuserfiles", **conf}])
    return file_sources.get_file_source_path("gxuserfiles://mine/").file_source


@pytest.mark.parametrize("host", ["", " "])
def test_user_template_ftp_source_needs_a_host(host, ftp_server):
    # the server listens on localhost, where an FTP client given an empty host connects
    file_source = _user_source({"type": "ftp", "host": host, "port": ftp_server.port})
    with pytest.raises(RequestParameterInvalidException, match="host name"):
        file_source.list("/")


@pytest.mark.parametrize("account_name", ["169.254.169.254/x?", "internal.example.org#", "Account", "ab"])
def test_user_template_azure_source_refuses_account_name_that_is_not_one(account_name):
    pytest.importorskip("fs.azblob")
    file_source = _user_source(
        {"type": "azure", "account_name": account_name, "container_name": "container", "account_key": "key"}
    )
    with pytest.raises(RequestParameterInvalidException, match="storage account name"):
        file_source.list("/")


class RedirectsDownloadsToThisServersNetwork(BaseHTTPRequestHandler):
    """Answers like a repository until a file is asked for, then redirects to an internal address."""

    redirect_header = "Location"

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path == "/api/records/1":
            body = b'{"access": {"files": "public"}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        else:
            body = b""
            self.send_response(302)
            self.send_header(self.redirect_header, f"http://{INTERNAL}/latest/meta-data")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


@pytest.fixture
def redirecting_server():
    server = HTTPServer(("127.0.0.1", 0), RedirectsDownloadsToThisServersNetwork)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    "conf, address_field, path",
    [
        ({"type": "inveniordm"}, "url", "/1/secret.txt"),
        ({"type": "dataverse"}, "url", "/doi:10.5072/FK2/ABCDEF/1"),
        ({"type": "elabftw", "api_key": "key"}, "endpoint", "/experiments/1/2"),
    ],
    ids=["inveniordm", "dataverse", "elabftw"],
)
def test_user_template_source_refuses_redirect_to_this_servers_network(
    conf, address_field, path, redirecting_server, tmp_path
):
    # the test server stands in for a public one, so its own address is allowed
    allowlisted = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address("127.0.0.1")])
    user_source = {"id": "mine", "doc": "user source", "scheme": "gxuserfiles", address_field: redirecting_server}
    file_source = (
        configured_file_sources([{**user_source, **conf}], allowlisted)
        .get_file_source_path("gxuserfiles://mine/")
        .file_source
    )
    # galaxy.files.checked_http refuses the redirect, for every source of these types
    with pytest.raises(ConfigDoesNotAllowException, match="not permitted"):
        file_source.realize_to(path, str(tmp_path / "download"))


@pytest.mark.parametrize("redirect_header", ["Location", "URI"])
def test_user_template_elabftw_listing_refuses_redirect_to_this_servers_network(
    redirect_header, redirecting_server, monkeypatch
):
    monkeypatch.setattr(RedirectsDownloadsToThisServersNetwork, "redirect_header", redirect_header)
    allowlisted = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address("127.0.0.1")])
    conf = {"id": "mine", "doc": "d", "scheme": "gxuserfiles", "type": "elabftw", "api_key": "key"}
    file_source = (
        configured_file_sources([{**conf, "endpoint": redirecting_server}], allowlisted)
        .get_file_source_path("gxuserfiles://mine/")
        .file_source
    )
    with pytest.raises(ConfigDoesNotAllowException, match="not permitted"):
        file_source.list("/")
