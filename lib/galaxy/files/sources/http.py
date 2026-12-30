import logging
import re
import urllib.request
from contextlib import ExitStack
from urllib.parse import urlparse

from galaxy.files.models import (
    BaseFileSourceConfiguration,
    BaseFileSourceTemplateConfiguration,
    FilesSourceRuntimeContext,
)
from galaxy.files.uris import (
    CheckedAddressSession,
    get_reusable_http_session,
    get_validating_redirects,
    validate_non_local,
    ValidatingFTPHandler,
    ValidatingRedirectHandler,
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

# Error bodies up to this size (as sent, before decompression) are read, so a reused connection goes back to
# the pool; a larger body, or one of unknown length, closes the connection instead of being read.
_MAX_DRAINED_ERROR_BODY = 64 * 1024


class HTTPFileSourceTemplateConfiguration(BaseFileSourceTemplateConfiguration):
    # `url_regex` is not templated because it needs to be set at initialization with no RuntimeContext available.
    url_regex: str = r"^https?://|^ftp://"
    http_headers: dict[str, str] | TemplateExpansion = {}
    fetch_url_allowlist: list[IpAllowedListEntryT] | TemplateExpansion = []


class HTTPFileSourceConfiguration(BaseFileSourceConfiguration):
    url_regex: str = r"^https?://|^ftp://"
    http_headers: dict[str, str] = {}
    fetch_url_allowlist: list[IpAllowedListEntryT] = []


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
                opener = urllib.request.build_opener(
                    ValidatingRedirectHandler(allowlist, schemes=FETCH_SCHEMES), ValidatingFTPHandler(allowlist)
                )
                page = stack.enter_context(opener.open(req, timeout=DEFAULT_SOCKET_TIMEOUT))
            else:
                session = get_reusable_http_session(allowlist) or stack.enter_context(CheckedAddressSession(allowlist))
                page = stack.enter_context(
                    get_validating_redirects(
                        session,
                        source_path,
                        allowlist,
                        headers=config.http_headers,
                        stream=True,
                        timeout=DEFAULT_SOCKET_TIMEOUT,
                    )
                )
                if not page.ok:
                    _release_connection(page)
                page.raise_for_status()
                page.raw.decode_content = True
            # Verify url post-redirects is still allowlisted
            final_url = page.geturl() if scheme == "ftp" else page.url
            validate_non_local(final_url, allowlist, schemes=FETCH_SCHEMES)
            return stream_to_path(
                page if scheme == "ftp" else page.raw,
                native_path,
                source_encoding=get_charset_from_http_headers(page.headers),
            )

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


__all__ = ("HTTPFilesSource",)
