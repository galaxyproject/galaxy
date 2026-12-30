import email
import email.message
import gzip
import io
import ipaddress
import os
import urllib.parse
import urllib.request
import urllib.response
from typing import Any
from unittest import mock

import pytest
import requests
import responses

from galaxy import exceptions
from galaxy.files.models import (
    FileSourcePluginsConfig,
    FilesSourceOptions,
    PartialFilesSourceProperties,
)
from galaxy.files.uris import reuse_http_connections
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
)
from ._util import (
    assert_realizes_as,
    assert_realizes_contains,
    configured_file_sources,
    patch_http_open,
    realize_to_temp_file,
    user_context_fixture,
)
from .conftest import FtpServerFixture

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "http_file_sources_conf.yml")
FILE_SOURCES_CONF_WITHOUT_STOCK = os.path.join(SCRIPT_DIRECTORY, "http_without_stock_file_sources_conf.yml")
# localhost may resolve to either loopback address.
LOOPBACK_ALLOWLIST = [ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_address("::1")]
LOCALHOST_ALLOWLIST = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_network("127.0.0.0/24")])
CREDENTIAL_HEADERS = {
    "Authorization": "Bearer IBearTokens",
    "Cookie": "session=1",
    "Proxy-Authorization": "Basic cHJveHk=",
}
# requests follows the redirects of http(s) downloads. It sends Cookie and Proxy-Authorization headers given
# for a request to its first URL only, and Authorization to redirect targets on the same host.
SAME_HOST_REDIRECT_HEADERS = {"Authorization": CREDENTIAL_HEADERS["Authorization"]}


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_specific():
    test_url = "https://www.usegalaxy.org/myfile.txt"

    def check_specific_header(request):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        return 200, {}, "hello specific world"

    responses.add_callback(responses.GET, test_url, callback=check_specific_header)
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)

    assert file_source_pair.path == test_url
    assert file_source_pair.file_source.id == "test1"

    assert_realizes_as(file_sources, test_url, "hello specific world", user_context=user_context)


def test_plugins_to_dict_serializes_only_best_matching_http_source():
    test_url = "https://www.usegalaxy.org/myfile.txt"
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    plugins = file_sources.plugins_to_dict(
        for_serialization=True,
        user_context=user_context,
        referenced_uris={test_url},
    )
    assert [plugin["id"] for plugin in plugins] == ["test1"]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_another_http_specific():
    test_url = "http://www.galaxyproject.org/anotherfile.txt"

    def check_another_header(request):
        assert request.headers["Another_header"] == "found"
        return 200, {}, "hello another world"

    responses.add_callback(responses.GET, test_url, callback=check_another_header)
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)

    assert file_source_pair.path == test_url
    assert file_source_pair.file_source.id == "test2"

    assert_realizes_as(file_sources, test_url, "hello another world", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_generic():
    test_url = "https://www.elsewhere.org/myfile.txt"

    def check_generic_headers(request):
        assert "Authorization" not in request.headers
        assert "Another_header" not in request.headers
        return 200, {}, "hello generic world"

    responses.add_callback(responses.GET, test_url, callback=check_generic_headers)
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)

    assert file_source_pair.path == test_url
    assert file_source_pair.file_source.id == "test3"

    assert_realizes_as(file_sources, test_url, "hello generic world", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_decodes_content_encoding():
    test_url = "https://www.elsewhere.org/compressed.txt"
    content = b"content compressed for transfer"
    responses.add(
        responses.GET,
        test_url,
        body=gzip.compress(content, mtime=0),
        headers={"Content-Encoding": "gzip"},
    )
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    assert_realizes_as(file_sources, test_url, content.decode(), user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_extra_headers_are_not_templated_or_persisted(tmp_path):
    test_url = "https://www.elsewhere.org/extra.txt"
    header_value = "${7 * 7}"
    seen_headers = []

    def capture_headers(request):
        seen_headers.append(request.headers)
        return 200, {}, "hello"

    responses.add_callback(responses.GET, test_url, callback=capture_headers)
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source = file_sources.get_file_source_path(test_url).file_source
    opts = FilesSourceOptions(
        extra_props=PartialFilesSourceProperties.model_validate({"http_headers": {"X-Test": header_value}})
    )

    dest = tmp_path / "out"
    file_source.realize_to(test_url, str(dest), opts=opts)
    assert seen_headers[0]["X-Test"] == header_value

    # A later request without extra headers must not inherit the earlier caller's headers.
    file_source.realize_to(test_url, str(dest))
    assert "X-Test" not in seen_headers[1]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_leaves_reused_fd_open(tmp_path):
    test_url = "https://www.elsewhere.org/myfile.txt"
    target = tmp_path / "realized"
    sentinel_path = tmp_path / "sentinel"
    sentinel_fds = []
    real_close = os.close

    def close_and_reuse_fd(fd):
        real_close(fd)
        # Another thread opening a file now receives the freed descriptor number.
        sentinel_fds.append(os.open(sentinel_path, os.O_WRONLY | os.O_CREAT))

    responses.add(responses.GET, test_url, body="hello generic world")
    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)
    with mock.patch.object(os, "close", new=close_and_reuse_fd):
        file_source_pair.file_source.realize_to(file_source_pair.path, str(target), user_context=user_context_fixture())

    try:
        for fd in sentinel_fds:
            os.fstat(fd)
    finally:
        for fd in sentinel_fds:
            try:
                real_close(fd)
            except OSError:
                pass
    assert target.read_text() == "hello generic world"


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_ftp_url():
    test_url = "ftp://ftp.gnu.org/README"

    def check_generic_headers(request, **kwargs):
        assert not request.headers
        response: Any = io.StringIO("This is ftp.gnu.org, the FTP server of the the GNU project.")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with patch_http_open(check_generic_headers):
        user_context = user_context_fixture()
        file_sources = configured_file_sources(FILE_SOURCES_CONF)
        file_source_pair = file_sources.get_file_source_path(test_url)

        assert file_source_pair.path == test_url
        assert file_source_pair.file_source.id == "test3"

        assert_realizes_contains(
            file_sources,
            test_url,
            "This is ftp.gnu.org, the FTP server of the the GNU project.",
            user_context=user_context,
        )


def test_file_source_http_without_stock_generic():
    test_url = "https://www.elsewhere.org/myfile.txt"
    file_sources = configured_file_sources(FILE_SOURCES_CONF_WITHOUT_STOCK)
    with pytest.raises(exceptions.RequestParameterInvalidException, match="Could not find handler for URI"):
        file_sources.get_file_source_path(test_url)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_without_stock_specific():
    test_url = "https://www.usegalaxy.org/myfile2.txt"

    def check_specific_header(request):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        return 200, {}, "hello specific world 2"

    responses.add_callback(responses.GET, test_url, callback=check_specific_header)
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF_WITHOUT_STOCK)
    file_source_pair = file_sources.get_file_source_path(test_url)

    assert file_source_pair.path == test_url
    assert file_source_pair.file_source.id == "test1"

    assert_realizes_as(file_sources, test_url, "hello specific world 2", user_context=user_context)


def test_file_source_http_with_spaces_in_url_error():
    """Test that URLs with unencoded spaces give a helpful error (issue #21221)."""
    test_url = "https://example.com/Markers File.csv"
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(ValueError, match="URL contains unencoded characters"):
        file_source_pair = file_sources.get_file_source_path(test_url)
        file_source_pair.file_source.realize_to(file_source_pair.path, "/tmp/test", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_validates_redirect_target():
    test_url = "https://example.com/start"
    private_url = "http://127.0.0.1/private"
    responses.add(responses.GET, test_url, status=302, headers={"Location": private_url})
    responses.add(responses.GET, private_url, body="private data")
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        file_source_pair = file_sources.get_file_source_path(test_url)
        file_source_pair.file_source.realize_to(file_source_pair.path, "/tmp/test", user_context=user_context)
    # The redirect target is refused before it is requested, not only after it was fetched.
    assert [call.request.url for call in responses.calls] == [test_url]


def _realize(test_url: str, tmp_path, user_context=None, file_sources_config: FileSourcePluginsConfig | None = None):
    file_sources = configured_file_sources(FILE_SOURCES_CONF, file_sources_config=file_sources_config)
    file_source_pair = file_sources.get_file_source_path(test_url)
    target = tmp_path / "realized"
    file_source_pair.file_source.realize_to(
        file_source_pair.path, str(target), user_context=user_context or user_context_fixture()
    )
    return target


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_refuses_private_hop_in_redirect_chain(tmp_path):
    test_url = "https://example.com/start"
    responses.add(responses.GET, test_url, status=302, headers={"Location": "http://127.0.0.1/private"})
    responses.add(responses.GET, "http://127.0.0.1/private", status=302, headers={"Location": "https://example.org/x"})
    responses.add(responses.GET, "https://example.org/x", body="public data")

    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        _realize(test_url, tmp_path)
    assert [call.request.url for call in responses.calls] == [test_url]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_follows_public_redirects(tmp_path):
    test_url = "https://example.com/start"
    responses.add(responses.GET, test_url, status=301, headers={"Location": "https://example.org/middle"})
    responses.add(responses.GET, "https://example.org/middle", status=302, headers={"Location": "/final"})
    responses.add(responses.GET, "https://example.org/final", body="public data")

    assert _realize(test_url, tmp_path).read_text() == "public data"
    assert [call.request.url for call in responses.calls] == [
        test_url,
        "https://example.org/middle",
        "https://example.org/final",
    ]


@responses.activate
def test_file_source_http_refuses_private_initial_url(tmp_path):
    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        _realize("http://127.0.0.1/private", tmp_path)
    assert not responses.calls


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_refuses_redirect_to_other_scheme(tmp_path):
    test_url = "https://example.com/start"
    responses.add(responses.GET, test_url, status=302, headers={"Location": "file:///etc/passwd"})

    with pytest.raises(exceptions.RequestParameterInvalidException, match="unchecked URL scheme"):
        _realize(test_url, tmp_path)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_reused_session_checks_redirect_hops(tmp_path):
    """Directory downloads share one session through reuse_http_connections; its hops are checked too."""
    test_url = "https://example.com/start"
    responses.add(responses.GET, test_url, status=302, headers={"Location": "http://127.0.0.1/private"})
    responses.add(responses.GET, "http://127.0.0.1/private", body="private data")

    with reuse_http_connections():
        with pytest.raises(exceptions.ConfigDoesNotAllowException):
            _realize(test_url, tmp_path)
    assert [call.request.url for call in responses.calls] == [test_url]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_stops_after_too_many_redirects(tmp_path):
    test_url = "https://example.com/loop"
    responses.add(responses.GET, test_url, status=302, headers={"Location": test_url})

    with pytest.raises(requests.TooManyRedirects):
        _realize(test_url, tmp_path)


def test_file_source_ftp_refuses_private_initial_url(tmp_path):
    opened = []
    with patch_http_open(lambda request, **kwargs: opened.append(request)):
        with pytest.raises(exceptions.ConfigDoesNotAllowException):
            _realize("ftp://127.0.0.1/secret", tmp_path)
    assert not opened


@pytest.mark.parametrize(
    "url, expected_exception",
    [
        ("ftp://user:pw@127.0.0.1:21/README", exceptions.ConfigDoesNotAllowException),
        # urllib percent-decodes hosts before resolving them, DNS lookup here does not.
        ("ftp://127.0.0.%31/README", exceptions.RequestParameterInvalidException),
        ("ftp://user@127.0.0.1%40example.org/README", exceptions.RequestParameterInvalidException),
    ],
)
def test_file_source_http_validates_initial_ftp_url(tmp_path, url, expected_exception):
    opened = []
    with patch_http_open(lambda request, **kwargs: opened.append(request)):
        with pytest.raises(expected_exception):
            _realize(url, tmp_path)
    assert not opened


def test_file_source_http_follows_allowlisted_redirect(httpserver):
    httpserver.expect_request("/start").respond_with_data(
        status=302, headers={"Location": httpserver.url_for("/final")}
    )
    httpserver.expect_request("/final").respond_with_data("redirected")
    file_sources = configured_file_sources(
        FILE_SOURCES_CONF, FileSourcePluginsConfig(fetch_url_allowlist=LOOPBACK_ALLOWLIST)
    )
    assert_realizes_as(file_sources, httpserver.url_for("/start"), "redirected")


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_realizes_idn_ftp_url():
    def ftp_open(handler, req):
        return urllib.response.addinfourl(io.BytesIO(b"from ftp"), email.message.Message(), req.full_url, 200)

    with mock.patch.object(urllib.request.FTPHandler, "ftp_open", new=ftp_open):
        assert_realizes_as(configured_file_sources(FILE_SOURCES_CONF), "ftp://bücher.example/README", "from ftp")


def test_file_source_http_connects_only_to_checked_address(tmp_path, fake_dns: FakeDns, local_http_server: LocalServer):
    # The lookups are those of the check of the URL, of the connection and of the check of the final URL.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        _realize(local_http_server.url("changing.example"), tmp_path)
    assert not local_http_server.requests


def test_file_source_http_downloads_from_allowlisted_address(
    tmp_path, fake_dns: FakeDns, local_http_server: LocalServer
):
    # A third lookup would name an address without a server: the connection uses the checked one.
    fake_dns.set("internal.example", [LOCAL_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    target = _realize(local_http_server.url("internal.example"), tmp_path, file_sources_config=LOCALHOST_ALLOWLIST)
    assert target.read_bytes() == LocalServer.BODY
    assert [request.host for request in local_http_server.requests] == [f"internal.example:{local_http_server.port}"]


def _realize_with_headers_through_redirect(tmp_path, httpserver, start_host: str, redirect_url: str) -> dict[str, str]:
    """Realize a URL on ``start_host`` that redirects to ``redirect_url``; return the headers the target received."""
    httpserver.expect_request("/start").respond_with_data(status=302, headers={"Location": redirect_url})
    httpserver.expect_request("/final").respond_with_data("redirected")
    start_url = f"http://{start_host}:{httpserver.port}/start"
    file_sources = configured_file_sources(FILE_SOURCES_CONF, LOCALHOST_ALLOWLIST)
    file_source_pair = file_sources.get_file_source_path(start_url)
    opts = FilesSourceOptions(
        extra_props=PartialFilesSourceProperties.model_validate({"http_headers": CREDENTIAL_HEADERS})
    )
    target = tmp_path / "realized"
    file_source_pair.file_source.realize_to(file_source_pair.path, str(target), opts=opts)
    assert target.read_text() == "redirected"
    start_request, final_request = (request for request, _ in httpserver.log)
    assert {name: start_request.headers.get(name) for name in CREDENTIAL_HEADERS} == CREDENTIAL_HEADERS
    return {name: final_request.headers[name] for name in CREDENTIAL_HEADERS if name in final_request.headers}


def test_file_source_http_keeps_credential_headers_on_redirect_to_same_host(tmp_path, fake_dns: FakeDns, httpserver):
    fake_dns.set("data.example", [LOCAL_ADDRESS])
    received = _realize_with_headers_through_redirect(
        tmp_path, httpserver, "data.example", f"http://data.example:{httpserver.port}/final"
    )
    assert received == SAME_HOST_REDIRECT_HEADERS


def test_file_source_http_keeps_credential_headers_on_relative_redirect(tmp_path, fake_dns: FakeDns, httpserver):
    fake_dns.set("data.example", [LOCAL_ADDRESS])
    received = _realize_with_headers_through_redirect(tmp_path, httpserver, "data.example", "/final")
    assert received == SAME_HOST_REDIRECT_HEADERS


def test_file_source_http_drops_credential_headers_on_redirect_to_other_host(tmp_path, fake_dns: FakeDns, httpserver):
    fake_dns.set("data.example", [LOCAL_ADDRESS])
    fake_dns.set("storage.example", [LOCAL_ADDRESS])
    received = _realize_with_headers_through_redirect(
        tmp_path, httpserver, "data.example", f"http://storage.example:{httpserver.port}/final"
    )
    assert received == {}


def test_file_source_ftp_connects_only_to_checked_address(tmp_path, fake_dns: FakeDns, ftp_server: FtpServerFixture):
    (ftp_server.root / "data").write_text("local data")
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        _realize(f"ftp://changing.example:{ftp_server.port}/data", tmp_path)


def test_file_source_ftp_downloads_from_allowlisted_address(tmp_path, fake_dns: FakeDns, ftp_server: FtpServerFixture):
    (ftp_server.root / "data").write_text("local data")
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    target = _realize(
        f"ftp://internal.example:{ftp_server.port}/data", tmp_path, file_sources_config=LOCALHOST_ALLOWLIST
    )
    assert target.read_text() == "local data"


@pytest.mark.parametrize("character", ("\n", "\t", "\x7f"))
def test_file_source_http_with_control_character_error(character):
    test_url = f"https://example.com/file{character}name.txt"
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(ValueError, match="URL contains unencoded characters"):
        file_source_pair = file_sources.get_file_source_path(test_url)
        file_source_pair.file_source.realize_to(file_source_pair.path, "/tmp/test", user_context=user_context)


def _realize_capturing_request_url(test_url: str, tmp_path) -> str:
    requested = []

    def capture_url(request):
        requested.append(request.url)
        return 200, {}, "ok"

    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)
    url_without_query = urllib.parse.urlsplit(test_url)._replace(query="").geturl()
    with responses.RequestsMock() as mocked:
        mocked.add_callback(responses.GET, url_without_query, callback=capture_url)
        file_source_pair.file_source.realize_to(
            file_source_pair.path, str(tmp_path / "realized"), user_context=user_context_fixture()
        )
    assert len(requested) == 1
    return requested[0]


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_percent_encodes_unsafe_query_characters(tmp_path):
    test_url = (
        "https://erddap.example.org/erddap/tabledap/data.geoJson?pres,time"
        '&pres>=0&pres<=10&time>=2025-01-01T00%3A00%3A00Z&pres_qc="1"'
    )
    requested_url = _realize_capturing_request_url(test_url, tmp_path)
    assert requested_url == (
        "https://erddap.example.org/erddap/tabledap/data.geoJson?pres,time"
        "&pres%3E=0&pres%3C=10&time%3E=2025-01-01T00%3A00%3A00Z&pres_qc=%221%22"
    )


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_keeps_encoded_url_unchanged(tmp_path):
    test_url = "https://www.elsewhere.org/a%20b%2Fc.txt?q=%22x%22&t=00%3A00"
    assert _realize_capturing_request_url(test_url, tmp_path) == test_url


class _CountingBody(io.BytesIO):
    """A response body that counts the bytes read from it."""

    bytes_read = 0

    def readinto(self, buffer) -> int:
        count = super().readinto(buffer)
        self.bytes_read += count
        return count


@pytest.mark.parametrize(
    ("body_size", "headers", "expected_bytes_read"),
    (
        pytest.param(10, {"Content-Length": "10"}, 10, id="small"),
        pytest.param(2**20, {"Content-Length": str(2**20)}, 0, id="large"),
        pytest.param(10, {}, 0, id="unknown-length"),
        pytest.param(10, {"Content-Length": "10", "Transfer-Encoding": "chunked"}, 0, id="chunked-ignores-length"),
    ),
)
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_reads_only_small_error_bodies(body_size, headers, expected_bytes_read):
    test_url = "https://www.elsewhere.org/unavailable.txt"
    body = _CountingBody(b"x" * body_size)
    responses.add(responses.GET, test_url, status=503, body=io.BufferedReader(body), headers=headers)
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(requests.HTTPError, match="503 Server Error"):
        realize_to_temp_file(file_sources, test_url, user_context=user_context_fixture())

    assert body.bytes_read == expected_bytes_read
