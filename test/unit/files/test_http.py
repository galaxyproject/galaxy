import io
import os
import urllib
from typing import Any
from unittest import mock

import pytest

from galaxy import exceptions
from galaxy.files.models import (
    FilesSourceOptions,
    PartialFilesSourceProperties,
)
from ._util import (
    assert_realizes_as,
    assert_realizes_contains,
    configured_file_sources,
    user_context_fixture,
)

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "http_file_sources_conf.yml")
FILE_SOURCES_CONF_WITHOUT_STOCK = os.path.join(SCRIPT_DIRECTORY, "http_without_stock_file_sources_conf.yml")


@pytest.mark.usefixtures("fake_public_dns")
def test_file_source_http_specific():
    test_url = "https://www.usegalaxy.org/myfile.txt"

    def check_specific_header(request, **kwargs):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        response: Any = io.StringIO("hello specific world")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with mock.patch.object(urllib.request, "urlopen", new=check_specific_header):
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

    with mock.patch.object(urllib.request, "urlopen", new=check_another_header):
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

    with mock.patch.object(urllib.request, "urlopen", new=check_generic_headers):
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

    with mock.patch.object(urllib.request, "urlopen", new=capture_headers):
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
        mock.patch.object(urllib.request, "urlopen", new=generic_response),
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


def test_file_source_ftp_url():
    test_url = "ftp://ftp.gnu.org/README"

    def check_generic_headers(request, **kwargs):
        assert not request.headers
        response: Any = io.StringIO("This is ftp.gnu.org, the FTP server of the the GNU project.")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with mock.patch.object(urllib.request, "urlopen", new=check_generic_headers):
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
def test_file_source_http_without_stock_specific():
    test_url = "https://www.usegalaxy.org/myfile2.txt"

    def check_specific_header(request, **kwargs):
        assert request.headers["Authorization"] == "Bearer IBearTokens"
        response: Any = io.StringIO("hello specific world 2")
        response.headers = {}
        response.geturl = lambda: test_url
        return response

    with mock.patch.object(urllib.request, "urlopen", new=check_specific_header):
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
    with mock.patch.object(urllib.request, "urlopen", new=capture_url):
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
