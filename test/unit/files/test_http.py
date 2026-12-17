import gzip
import io
import os
import time
import urllib
from dataclasses import (
    dataclass,
    field,
)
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
from ._util import (
    assert_realizes_as,
    assert_realizes_contains,
    configured_file_sources,
    realize_to_temp_file,
    serialize_and_recover,
    user_context_fixture,
)

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "http_file_sources_conf.yml")
FILE_SOURCES_CONF_WITHOUT_STOCK = os.path.join(SCRIPT_DIRECTORY, "http_without_stock_file_sources_conf.yml")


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


RATE_LIMITED_URL = "https://www.elsewhere.org/rate-limited.txt"
# Thu, 01 Jan 2099 00:00:00 GMT
NOW = 4070908800


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits between retries instead of sleeping."""
    recorded: list[float] = []
    monkeypatch.setattr(time, "sleep", recorded.append)
    return recorded


def _realize_retrying(url: str, **retry_options) -> str:
    """Download ``url`` as a job or Celery task would, which retry rate-limited requests."""
    plugins_config = FileSourcePluginsConfig(retry_http_downloads=True, **retry_options)
    file_sources = configured_file_sources(FILE_SOURCES_CONF, plugins_config)
    return realize_to_temp_file(file_sources, url, user_context=user_context_fixture())


@pytest.mark.parametrize(
    ("retry_after", "expected_sleeps"),
    (
        pytest.param("60", [60], id="seconds"),
        pytest.param("0", [1], id="zero"),
        pytest.param("Wed, 21 Oct 2015 07:28:00 GMT", [1], id="past-date"),
        pytest.param("soon", [1], id="invalid"),
        pytest.param("Wed, 31 Dec 10000 00:00:00 GMT", [1], id="date-out-of-range"),
        pytest.param("Wed, 21 Oct 99999999999 07:28:00 GMT", [1], id="date-overflowing"),
    ),
)
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_waits_retry_after_then_retries(retry_after, expected_sleeps, sleeps):
    responses.add(responses.GET, RATE_LIMITED_URL, status=429, headers={"Retry-After": retry_after})
    responses.add(responses.GET, RATE_LIMITED_URL, body="finally")

    assert _realize_retrying(RATE_LIMITED_URL) == "finally"
    assert sleeps == expected_sleeps


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_backoff_doubles_up_to_max_retry_after_when_header_missing(sleeps):
    for _ in range(3):
        responses.add(responses.GET, RATE_LIMITED_URL, status=503)
    responses.add(responses.GET, RATE_LIMITED_URL, body="finally")

    assert (
        _realize_retrying(RATE_LIMITED_URL, http_download_max_attempts=4, http_download_max_retry_after=3) == "finally"
    )
    assert sleeps == [1, 2, 3]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_gives_up_after_max_attempts(sleeps):
    responses.add(responses.GET, RATE_LIMITED_URL, status=429, headers={"Retry-After": "5"})

    with pytest.raises(requests.HTTPError) as error:
        _realize_retrying(RATE_LIMITED_URL, http_download_max_attempts=4)

    assert str(error.value) == "429 Too Many Requests: the server still refused after 4 attempts"
    assert len(responses.calls) == 4
    assert sleeps == [5, 5, 5]


# A day, reported as the server asked rather than capped.
@pytest.mark.parametrize(
    "retry_after",
    (pytest.param("86400", id="seconds"), pytest.param("Fri, 02 Jan 2099 00:00:00 GMT", id="date")),
)
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_fails_right_away_when_retry_after_is_too_long(retry_after, sleeps, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    responses.add(responses.GET, RATE_LIMITED_URL, status=429, headers={"Retry-After": retry_after})

    with pytest.raises(requests.HTTPError) as error:
        _realize_retrying(RATE_LIMITED_URL, http_download_max_retry_after=30)

    assert str(error.value) == (
        "429 Too Many Requests: the server asked to wait 86400 seconds before trying again, "
        "longer than Galaxy waits (30 seconds)"
    )
    assert len(responses.calls) == 1
    assert sleeps == []


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
@pytest.mark.parametrize(
    "plugins_config",
    (
        pytest.param(FileSourcePluginsConfig(retry_http_downloads=False), id="web-process"),
        pytest.param(FileSourcePluginsConfig(retry_http_downloads=True, http_download_max_attempts=1), id="disabled"),
    ),
)
def test_file_source_http_does_not_retry_in_web_process_or_when_disabled(plugins_config, sleeps):
    responses.add(responses.GET, RATE_LIMITED_URL, status=429, headers={"Retry-After": "1"})
    file_sources = configured_file_sources(FILE_SOURCES_CONF, plugins_config)

    with pytest.raises(requests.HTTPError, match="429 Client Error"):
        realize_to_temp_file(file_sources, RATE_LIMITED_URL, user_context=user_context_fixture())

    assert len(responses.calls) == 1
    assert sleeps == []


@dataclass
class AppConfig:
    """The Galaxy config options ``FileSourcePluginsConfig.from_app_config`` reads."""

    http_download_max_attempts: int
    http_download_max_retry_after: int
    user_library_import_symlink_allowlist: list[str] = field(default_factory=list)
    fetch_url_allowlist_ips: list[str] = field(default_factory=list)
    library_import_dir: str | None = None
    user_library_import_dir: str | None = None
    ftp_upload_dir: str | None = None
    ftp_upload_purge: bool = True
    file_source_temp_dir: str | None = None
    file_source_listings_expiry_time: int | None = None


@pytest.mark.parametrize(
    ("is_webapp", "retries"),
    (pytest.param(True, False, id="web-process"), pytest.param(False, True, id="other-process")),
)
def test_file_sources_config_reads_retry_options_and_retries_only_outside_web_processes(is_webapp, retries):
    app_config = AppConfig(http_download_max_attempts=5, http_download_max_retry_after=30)

    plugins_config = FileSourcePluginsConfig.from_app_config(app_config, is_webapp=is_webapp)

    assert (
        plugins_config.retry_http_downloads,
        plugins_config.http_download_max_attempts,
        plugins_config.http_download_max_retry_after,
    ) == (retries, 5, 30)


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_file_source_http_retries_in_jobs_queued_by_a_web_process(sleeps):
    responses.add(responses.GET, RATE_LIMITED_URL, status=429, headers={"Retry-After": "1"})
    responses.add(responses.GET, RATE_LIMITED_URL, body="finally")
    web_process_sources = configured_file_sources(
        FILE_SOURCES_CONF, FileSourcePluginsConfig(retry_http_downloads=False)
    )
    user_context = user_context_fixture()
    job_sources = serialize_and_recover(web_process_sources, user_context)

    assert realize_to_temp_file(job_sources, RATE_LIMITED_URL, user_context=user_context) == "finally"
    assert sleeps == [1]


@responses.activate
def test_file_source_http_does_not_retry_redirect_target_outside_allowlist(sleeps):
    private_url = "http://127.0.0.1/private"
    responses.add(responses.GET, RATE_LIMITED_URL, status=302, headers={"Location": private_url})
    responses.add(responses.GET, private_url, status=429, headers={"Retry-After": "1"})

    with pytest.raises(exceptions.ConfigDoesNotAllowException):
        _realize_retrying(RATE_LIMITED_URL)

    assert sleeps == []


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
