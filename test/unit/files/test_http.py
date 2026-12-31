import email
import email.message
import io
import ipaddress
import os
import urllib.request
import urllib.response
from typing import (
    Any,
    Optional,
)
from unittest import mock

import pytest

from galaxy import exceptions
from galaxy.files.models import (
    FileSourcePluginsConfig,
    FilesSourceOptions,
    PartialFilesSourceProperties,
)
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


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_specific():
    test_url = "https://www.usegalaxy.org/myfile.txt"

    def check_specific_header(request, **kwargs):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        response: Any = io.StringIO("hello specific world")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with patch_http_open(check_specific_header):
        user_context = user_context_fixture()
        file_sources = configured_file_sources(FILE_SOURCES_CONF)
        file_source_pair = file_sources.get_file_source_path(test_url)

        assert file_source_pair.path == test_url
        assert file_source_pair.file_source.id == "test1"

        assert_realizes_as(file_sources, test_url, "hello specific world", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_another_http_specific():
    test_url = "http://www.galaxyproject.org/anotherfile.txt"

    def check_another_header(request, **kwargs):
        assert request.headers["Another_header"] == "found"
        response: Any = io.StringIO("hello another world")
        response.geturl = lambda: test_url
        response.headers = {}
        return response

    with patch_http_open(check_another_header):
        user_context = user_context_fixture()
        file_sources = configured_file_sources(FILE_SOURCES_CONF)
        file_source_pair = file_sources.get_file_source_path(test_url)

        assert file_source_pair.path == test_url
        assert file_source_pair.file_source.id == "test2"

        assert_realizes_as(file_sources, test_url, "hello another world", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_generic():
    test_url = "https://www.elsewhere.org/myfile.txt"

    def check_generic_headers(request, **kwargs):
        assert not request.headers
        response: Any = io.StringIO("hello generic world")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with patch_http_open(check_generic_headers):
        user_context = user_context_fixture()
        file_sources = configured_file_sources(FILE_SOURCES_CONF)
        file_source_pair = file_sources.get_file_source_path(test_url)

        assert file_source_pair.path == test_url
        assert file_source_pair.file_source.id == "test3"

        assert_realizes_as(file_sources, test_url, "hello generic world", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_extra_headers_are_not_templated_or_persisted(tmp_path):
    test_url = "https://www.elsewhere.org/extra.txt"
    header_value = "${7 * 7}"
    seen_headers = []

    def capture_headers(request, **kwargs):
        seen_headers.append(dict(request.header_items()))
        response: Any = io.StringIO("hello")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with patch_http_open(capture_headers):
        file_sources = configured_file_sources(FILE_SOURCES_CONF)
        file_source = file_sources.get_file_source_path(test_url).file_source
        opts = FilesSourceOptions(
            extra_props=PartialFilesSourceProperties.model_validate({"http_headers": {"X-Test": header_value}})
        )

        dest = tmp_path / "out"
        file_source.realize_to(test_url, str(dest), opts=opts)
        assert seen_headers[0]["X-test"] == header_value

        # A later request without extra headers must not inherit the earlier caller's headers.
        file_source.realize_to(test_url, str(dest))
        assert "X-test" not in seen_headers[1]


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

    def generic_response(request, **kwargs):
        response: Any = io.StringIO("hello generic world")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)
    with (
        patch_http_open(generic_response),
        mock.patch.object(os, "close", new=close_and_reuse_fd),
    ):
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


def test_file_source_http_follows_allowlisted_redirect(httpserver):
    httpserver.expect_request("/start").respond_with_data(
        status=302, headers={"Location": httpserver.url_for("/final")}
    )
    httpserver.expect_request("/final").respond_with_data("redirected")
    file_sources = configured_file_sources(
        FILE_SOURCES_CONF, FileSourcePluginsConfig(fetch_url_allowlist=LOOPBACK_ALLOWLIST)
    )
    assert_realizes_as(file_sources, httpserver.url_for("/start"), "redirected")


def test_file_source_http_follows_allowlisted_ftp_redirect(httpserver, ftp_server: FtpServerFixture):
    (ftp_server.root / "README").write_text("served over ftp")
    ftp_url = f"ftp://anonymous@{ftp_server.host}:{ftp_server.port}/README"
    httpserver.expect_request("/start").respond_with_data(status=302, headers={"Location": ftp_url})
    file_sources = configured_file_sources(
        FILE_SOURCES_CONF, FileSourcePluginsConfig(fetch_url_allowlist=LOOPBACK_ALLOWLIST)
    )
    assert_realizes_as(file_sources, httpserver.url_for("/start"), "served over ftp")


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_realizes_idn_ftp_url():
    def ftp_open(handler, req):
        return urllib.response.addinfourl(io.BytesIO(b"from ftp"), email.message.Message(), req.full_url, 200)

    with mock.patch.object(urllib.request.FTPHandler, "ftp_open", new=ftp_open):
        assert_realizes_as(configured_file_sources(FILE_SOURCES_CONF), "ftp://bücher.example/README", "from ftp")


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_validates_redirect_target(tmp_path):
    test_url = "https://www.elsewhere.org/myfile.txt"
    requested = _realize_with_redirect(
        tmp_path, test_url, "http://127.0.0.1/myfile.txt", exceptions.ConfigDoesNotAllowException
    )
    assert requested == [test_url]


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize("redirect_url", ["ftp://127.0.0.1/myfile.txt", "FTP://127.0.0.1/myfile.txt"])
def test_file_source_http_validates_ftp_redirect_target(tmp_path, redirect_url):
    test_url = "https://www.elsewhere.org/myfile.txt"
    requested = _realize_with_redirect(tmp_path, test_url, redirect_url, exceptions.ConfigDoesNotAllowException)
    assert requested == [test_url]


def test_file_source_http_validates_initial_url(tmp_path):
    requested = _realize_with_redirect(
        tmp_path, "http://127.0.0.1/myfile.txt", None, exceptions.ConfigDoesNotAllowException
    )
    assert requested == []


@pytest.mark.parametrize(
    "url, expected_exception",
    [
        ("ftp://127.0.0.1/README", exceptions.ConfigDoesNotAllowException),
        ("ftp://user:pw@127.0.0.1:21/README", exceptions.ConfigDoesNotAllowException),
        # urllib percent-decodes hosts before resolving them, DNS lookup here does not.
        ("ftp://127.0.0.%31/README", exceptions.RequestParameterInvalidException),
        ("ftp://user@127.0.0.1%40example.org/README", exceptions.RequestParameterInvalidException),
    ],
)
def test_file_source_http_validates_initial_ftp_url(tmp_path, url, expected_exception):
    requested = _realize_with_redirect(tmp_path, url, None, expected_exception)
    assert requested == []


def _realize_with_redirect(tmp_path, test_url, redirect_url, expected_exception):
    """Realize ``test_url``, which redirects to ``redirect_url``, expecting a refusal; return the URLs requested."""
    requested = []

    def fake_open(handler, req):
        requested.append(req.full_url)
        if req.full_url == test_url and redirect_url:
            response: Any = urllib.response.addinfourl(
                io.BytesIO(b""), email.message_from_string(f"Location: {redirect_url}\n\n"), req.full_url, 302
            )
        else:
            response = urllib.response.addinfourl(io.BytesIO(b"redirected"), email.message.Message(), req.full_url, 200)
        response.msg = "Found" if response.code == 302 else "OK"
        return response

    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)
    with (
        mock.patch.object(urllib.request.HTTPSHandler, "https_open", new=fake_open),
        mock.patch.object(urllib.request.HTTPHandler, "http_open", new=fake_open),
        mock.patch.object(urllib.request.FTPHandler, "ftp_open", new=fake_open),
    ):
        with pytest.raises(expected_exception):
            file_source_pair.file_source.realize_to(
                file_source_pair.path, str(tmp_path / "realized"), user_context=user_context_fixture()
            )
    return requested


def _realize(test_url: str, tmp_path, user_context=None, file_sources_config: Optional[FileSourcePluginsConfig] = None):
    file_sources = configured_file_sources(FILE_SOURCES_CONF, file_sources_config=file_sources_config)
    file_source_pair = file_sources.get_file_source_path(test_url)
    target = tmp_path / "realized"
    file_source_pair.file_source.realize_to(
        file_source_pair.path, str(target), user_context=user_context or user_context_fixture()
    )
    return target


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
    assert received == CREDENTIAL_HEADERS


def test_file_source_http_keeps_credential_headers_on_relative_redirect(tmp_path, fake_dns: FakeDns, httpserver):
    fake_dns.set("data.example", [LOCAL_ADDRESS])
    received = _realize_with_headers_through_redirect(tmp_path, httpserver, "data.example", "/final")
    assert received == CREDENTIAL_HEADERS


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


def test_file_source_http_without_stock_generic():
    test_url = "https://www.elsewhere.org/myfile.txt"
    file_sources = configured_file_sources(FILE_SOURCES_CONF_WITHOUT_STOCK)
    with pytest.raises(exceptions.RequestParameterInvalidException, match="Could not find handler for URI"):
        file_sources.get_file_source_path(test_url)


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_without_stock_specific():
    test_url = "https://www.usegalaxy.org/myfile2.txt"

    def check_specific_header(request, **kwargs):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        response: Any = io.StringIO("hello specific world 2")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with patch_http_open(check_specific_header):
        user_context = user_context_fixture()
        file_sources = configured_file_sources(FILE_SOURCES_CONF_WITHOUT_STOCK)
        file_source_pair = file_sources.get_file_source_path(test_url)

        assert file_source_pair.path == test_url
        assert file_source_pair.file_source.id == "test1"

        assert_realizes_as(file_sources, test_url, "hello specific world 2", user_context=user_context)


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_with_spaces_in_url_error():
    """Test that URLs with unencoded spaces give a helpful error (issue #21221)."""
    test_url = "https://example.com/Markers File.csv"
    user_context = user_context_fixture()
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(ValueError, match="URL contains unencoded characters"):
        file_source_pair = file_sources.get_file_source_path(test_url)
        file_source_pair.file_source.realize_to(file_source_pair.path, "/tmp/test", user_context=user_context)


def _realize_capturing_request_url(test_url: str, tmp_path) -> str:
    requested = []

    def capture_url(request, **kwargs):
        requested.append(request.full_url)
        response: Any = io.StringIO("ok")
        response.headers = {}
        response.geturl = lambda: request.full_url
        return response

    file_sources = configured_file_sources(FILE_SOURCES_CONF)
    file_source_pair = file_sources.get_file_source_path(test_url)
    with patch_http_open(capture_url):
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
    assert urllib.parse.urlsplit(requested_url).netloc == urllib.parse.urlsplit(test_url).netloc


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_keeps_encoded_url_unchanged(tmp_path):
    test_url = "https://www.elsewhere.org/a%20b%2Fc.txt?q=%22x%22&t=00%3A00"
    assert _realize_capturing_request_url(test_url, tmp_path) == test_url


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_keeps_non_ascii_host_unchanged(tmp_path):
    test_url = "https://bücher.example/x<y"
    requested_url = _realize_capturing_request_url(test_url, tmp_path)
    assert requested_url == "https://bücher.example/x%3Cy"


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_keeps_url_with_invalid_escape_unchanged(tmp_path):
    test_url = "https://www.elsewhere.org/a%20b?x=%zz&d=50%off"
    assert _realize_capturing_request_url(test_url, tmp_path) == test_url


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_encodes_unsafe_characters_next_to_invalid_escape(tmp_path):
    test_url = "https://www.elsewhere.org/a%20b?x<=1&d=50%off"
    requested_url = _realize_capturing_request_url(test_url, tmp_path)
    assert requested_url == "https://www.elsewhere.org/a%20b?x%3C=1&d=50%off"


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_keeps_escaped_unreserved_characters(tmp_path):
    test_url = "https://www.elsewhere.org/a%7Eb%41.txt?sig=x%2Dy<z"
    requested_url = _realize_capturing_request_url(test_url, tmp_path)
    assert requested_url == "https://www.elsewhere.org/a%7Eb%41.txt?sig=x%2Dy%3Cz"


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_allows_spaces_in_fragment(tmp_path):
    test_url = "https://www.elsewhere.org/file.txt#human label"
    requested_url = _realize_capturing_request_url(test_url, tmp_path)
    assert urllib.parse.urlsplit(requested_url).path == "/file.txt"
