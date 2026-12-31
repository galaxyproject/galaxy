import email.utils
import logging
import re
import time
import urllib.request
from contextlib import ExitStack
from urllib.parse import urlparse

from requests import Session as RequestsSession

from galaxy.files.models import (
    BaseFileSourceConfiguration,
    BaseFileSourceTemplateConfiguration,
    FilesSourceRuntimeContext,
)
from galaxy.files.uris import (
    get_reusable_http_session,
    validate_non_local,
    ValidatingFTPHandler,
    ValidatingSession,
)
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    get_charset_from_http_headers,
    requests,
    stream_to_path,
)
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.config_templates import TemplateExpansion
from . import (
    BaseFilesSource,
    PluginKind,
)

log = logging.getLogger(__name__)

FETCH_SCHEMES = ("http", "https", "ftp")

# ASCII control characters, space, and DEL must be percent-encoded in a URL;
# same character set http.client refuses in a request line.
_DISALLOWED_URL_CHARACTERS = re.compile(r"[\x00-\x20\x7f]")

# Statuses servers use to ask clients to come back later, usually with a ``Retry-After`` header.
_RETRY_STATUSES = frozenset((429, 503))
# Seconds before the first retry when the server does not say how long to wait, and the least Galaxy waits when
# it does; doubles for each retry, up to http_download_max_retry_after.
_RETRY_BACKOFF = 1
# Error bodies up to this size (as sent, before decompression) are read, so a reused connection goes back to
# the pool; a larger body, or one of unknown length, closes the connection instead of being read.
_MAX_DRAINED_ERROR_BODY = 64 * 1024
# A Retry-After in seconds rather than an HTTP date.
_RETRY_AFTER_SECONDS = re.compile(r"\s*[0-9]+\s*")


class HTTPFileSourceTemplateConfiguration(BaseFileSourceTemplateConfiguration):
    # `url_regex` is not templated because it needs to be set at initialization with no RuntimeContext available.
    url_regex: str = r"^https?://|^ftp://"
    http_headers: dict[str, str] | TemplateExpansion = {}
    fetch_url_allowlist: list[IpAllowedListEntryT] | TemplateExpansion = []


class HTTPFileSourceConfiguration(BaseFileSourceConfiguration):
    url_regex: str = r"^https?://|^ftp://"
    http_headers: dict[str, str] = {}
    fetch_url_allowlist: list[IpAllowedListEntryT] = []
    # Set per request only: the fetch job makes a single attempt at the URLs of a server that already refused it.
    retry_rate_limited: bool = True


class RateLimitedError(requests.exceptions.HTTPError):
    """The server kept asking to come back later, or asked for a longer wait than Galaxy allows."""


class HTTPFilesSource(BaseFilesSource[HTTPFileSourceTemplateConfiguration, HTTPFileSourceConfiguration]):
    plugin_type = "http"
    plugin_kind = PluginKind.stock

    template_config_class = HTTPFileSourceTemplateConfiguration
    resolved_config_class = HTTPFileSourceConfiguration

    def __init__(self, template_config: HTTPFileSourceTemplateConfiguration):
        defaults = dict(
            id="_http",
            label="HTTP File",
            doc="Default HTTP file handler",
            writable=False,
        )
        template_config = self._apply_defaults_to_template(defaults, template_config)
        super().__init__(template_config)
        assert self.template_config.url_regex, "HTTPFilesSource requires a url_regex to be set in the configuration"
        self._compiled_url_regex = re.compile(self.template_config.url_regex)

    @property
    def _allowlist(self):
        return self._file_sources_config.fetch_url_allowlist

    def _realize_to(
        self, source_path: str, native_path: str, context: FilesSourceRuntimeContext[HTTPFileSourceConfiguration]
    ):
        config = context.config
        allowlist = self._allowlist or config.fetch_url_allowlist
        scheme = urlparse(source_path).scheme.lower()
        if scheme in ("http", "https") and _DISALLOWED_URL_CHARACTERS.search(source_path):
            raise ValueError(
                f"URL contains unencoded characters (e.g. spaces): {source_path}. "
                "The URL source should properly percent-encode the path."
            )
        validate_non_local(source_path, allowlist, schemes=FETCH_SCHEMES)

        with ExitStack() as stack:
            if scheme == "ftp":
                req = urllib.request.Request(source_path, headers=config.http_headers)
                opener = urllib.request.build_opener(ValidatingFTPHandler(allowlist))
                page = stack.enter_context(opener.open(req, timeout=DEFAULT_SOCKET_TIMEOUT))
            else:
                # The session checks each URL it requests, redirect hops included, and connects only to
                # addresses that were checked.
                session = get_reusable_http_session(allowlist) or stack.enter_context(ValidatingSession(allowlist))
                page = stack.enter_context(self._get(session, source_path, config))
                page.raw.decode_content = True
            # Verify url post-redirects is still allowlisted
            final_url = page.geturl() if scheme == "ftp" else page.url
            validate_non_local(final_url, allowlist, schemes=FETCH_SCHEMES)
            return stream_to_path(
                page if scheme == "ftp" else page.raw,
                native_path,
                source_encoding=get_charset_from_http_headers(page.headers),
            )

    def _get(self, session: RequestsSession, url: str, config: HTTPFileSourceConfiguration) -> requests.Response:
        """Request ``url``, retrying when the server asks to come back later and this process may wait."""
        attempt = 1
        while True:
            page = session.get(url, headers=config.http_headers, stream=True, timeout=DEFAULT_SOCKET_TIMEOUT)
            if page.ok:
                return page
            _release_connection(page)
            if not (config.retry_rate_limited and self._may_retry(page)):
                page.raise_for_status()
            # Never wait for, or retry, a URL the allowlist refuses.
            validate_non_local(page.url, self._allowlist or config.fetch_url_allowlist)
            time.sleep(self._wait_before_retry(page, attempt))
            attempt += 1

    def _may_retry(self, page: requests.Response) -> bool:
        """Whether ``page`` asks to come back later and this process retries: never in a web process."""
        return (
            self._file_sources_config.retry_http_downloads
            and page.status_code in _RETRY_STATUSES
            and self._file_sources_config.http_download_max_attempts > 1
        )

    def _wait_before_retry(self, page: requests.Response, attempt: int) -> float:
        """Seconds to wait before retrying ``page``'s request, or raise if Galaxy should not retry."""
        max_attempts = self._file_sources_config.http_download_max_attempts
        max_retry_after = self._file_sources_config.http_download_max_retry_after
        status = f"{page.status_code} {page.reason}" if page.reason else str(page.status_code)
        if attempt >= max_attempts:
            raise RateLimitedError(f"{status}: the server still refused after {max_attempts} attempts", response=page)
        retry_after = _retry_after_seconds(page)
        if retry_after is not None and retry_after > max_retry_after:
            raise RateLimitedError(
                f"{status}: the server asked to wait {round(retry_after)} seconds before trying again, "
                f"longer than Galaxy waits ({max_retry_after} seconds)",
                response=page,
            )
        backoff: float = min(_RETRY_BACKOFF * 2 ** (attempt - 1), max(max_retry_after, 0))
        # Back off even when the server asks for no wait, or its clock is behind ours.
        wait = backoff if retry_after is None else max(retry_after, backoff)
        log.info(
            "%s answered %s, retrying in %.0f seconds (attempt %d of %d)",
            urlparse(page.url).hostname,
            status,
            wait,
            attempt + 1,
            max_attempts,
        )
        return wait

    def _write_from(
        self, target_path: str, native_path: str, context: FilesSourceRuntimeContext[HTTPFileSourceConfiguration]
    ):
        raise NotImplementedError()

    def score_url_match(self, url: str):
        if match := self._compiled_url_regex.match(url):
            return match.span()[1]
        else:
            return 0


def _release_connection(page: requests.Response) -> None:
    """Give an error response's connection back to the pool if its body is small, otherwise close it."""
    # None when the length is unknown: no valid Content-Length, or a chunked body that ignores it.
    body_length = page.raw.length_remaining
    if body_length is not None and body_length <= _MAX_DRAINED_ERROR_BODY:
        # Reads the raw body, without decompressing it, up to that length.
        page.raw.drain_conn()
        page.raw.release_conn()
    else:
        page.close()


def _retry_after_seconds(response: requests.Response) -> float | None:
    """Seconds the ``Retry-After`` header (seconds or an HTTP date) asks to wait, ``None`` if missing or invalid."""
    value = response.headers.get("Retry-After")
    if value is None:
        return None
    # Parsed as urllib3 does, without its cap (6 hours), which the error would otherwise report as the server's wait.
    try:
        if _RETRY_AFTER_SECONDS.fullmatch(value):
            return int(value)
        if (date := email.utils.parsedate_tz(value)) is None:
            return None
        return max(email.utils.mktime_tz(date) - time.time(), 0)
    except (ValueError, OverflowError):
        return None


__all__ = (
    "HTTPFilesSource",
    "RateLimitedError",
)
