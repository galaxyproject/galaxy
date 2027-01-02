import http.client
import ipaddress
import logging
import os
import posixpath
import socket
import sys
import tempfile
import threading
import urllib.request
import uuid
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)
from contextlib import (
    contextmanager,
    ExitStack,
)
from functools import partial
from typing import (
    Any,
    Optional,
)
from urllib.error import HTTPError
from urllib.parse import (
    quote,
    unquote,
    urljoin,
    urlparse,
    urlsplit,
)

import requests
from requests import HTTPError as RequestsHTTPError
from requests.adapters import HTTPAdapter
from requests.sessions import SessionRedirectMixin
from urllib3.connection import (
    HTTPConnection,
    HTTPSConnection,
)
from urllib3.connectionpool import (
    HTTPConnectionPool,
    HTTPSConnectionPool,
)
from urllib3.exceptions import (
    ConnectTimeoutError,
    HTTPError as Urllib3HTTPError,
    LocationParseError,
    NewConnectionError,
)
from urllib3.util import parse_url
from urllib3.util.connection import create_connection

from galaxy.exceptions import (
    AdminRequiredException,
    AuthenticationRequired,
    ConfigDoesNotAllowException,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.files import (
    ConfiguredFileSources,
    NoMatchingFileSource,
)
from galaxy.files.models import (
    FilesSourceOptions,
    RealizedSourceMetadata,
    RemoteFile,
)
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    requests as galaxy_requests,
    stream_to_path,
    unicodify,
    unlink,
    url_without_userinfo,
)
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.path import safe_relpath
from galaxy.util.requests import Session as GalaxySession

log = logging.getLogger(__name__)

HTTP_SCHEMES = ("http", "https")

_thread_http_session = threading.local()


@contextmanager
def reuse_http_connections() -> Iterator[None]:
    """Reuse one HTTP session, and so its connections, for the downloads made by this thread in the block.

    The session is closed when the block ends, so it is never shared between users.
    """
    with ExitStack() as stack:
        _thread_http_session.stack = stack
        _thread_http_session.session = None
        try:
            yield
        finally:
            _thread_http_session.stack = None
            _thread_http_session.session = None


def get_reusable_http_session(ip_allowlist: list[IpAllowedListEntryT]) -> Optional["ValidatingSession"]:
    """Return the session of this thread's :func:`reuse_http_connections` block, if it is in one.

    The session checks each URL against ``ip_allowlist`` and connects to checked addresses only. It is
    replaced when the allowlist differs from that of the previous call in the block.
    """
    stack: ExitStack | None = getattr(_thread_http_session, "stack", None)
    if stack is None:
        return None
    session: ValidatingSession | None = _thread_http_session.session
    if session is None or session.ip_allowlist != ip_allowlist:
        session = stack.enter_context(ValidatingSession(ip_allowlist))
        _thread_http_session.session = session
    return session


def stream_url_to_str(
    path: str, file_sources: Optional["ConfiguredFileSources"] = None, prefix: str = "gx_file_stream"
) -> str:
    tmp_file = stream_url_to_file(path, file_sources=file_sources, prefix=prefix)
    try:
        with open(tmp_file) as f:
            return f.read()
    finally:
        os.remove(tmp_file)


def stream_url_to_file(
    url: str,
    file_sources: Optional["ConfiguredFileSources"] = None,
    prefix: str = "gx_file_stream",
    dir: str | None = None,
    user_context=None,
    target_path: str | None = None,
    file_source_opts: FilesSourceOptions | None = None,
    metadata_out: RealizedSourceMetadata | None = None,
) -> str:
    """Stream ``url`` to a local path and return that path.

    ``metadata_out``, if supplied, is populated by file sources that can report metadata
    about the source they realized. Only the DRS file source does so today, setting a
    ``name`` key from the DRS object's own name.
    """
    file_sources = ensure_file_sources(file_sources)
    file_source, rel_path = file_sources.get_file_source_path(url)
    if file_source:
        if not target_path:
            with tempfile.NamedTemporaryFile(prefix=prefix, delete=False, dir=dir) as temp:
                target_path = temp.name
        file_source.realize_to(
            rel_path, target_path, user_context=user_context, opts=file_source_opts, metadata_out=metadata_out
        )
        return target_path
    else:
        raise NoMatchingFileSource(f"Could not find a matching handler for: {url}")


def _listing_may_be_truncated(file_source, entries) -> bool:
    """Whether ``entries`` may be cut short; fsspec file sources cap listings meant for browsing."""
    try:
        from galaxy.files.sources._fsspec import (
            FsspecFilesSource,
            MAX_ITEMS_LIMIT,
        )
    except ImportError:  # fsspec is an optional dependency
        return False
    return isinstance(file_source, FsspecFilesSource) and len(entries) >= MAX_ITEMS_LIMIT


def _http_status(error: HTTPError | RequestsHTTPError) -> int | None:
    if isinstance(error, HTTPError):
        return error.code
    return error.response.status_code if error.response is not None else None


class UriDirectoryReader:
    """Read the files under a directory URI through Galaxy's file sources.

    The file source is resolved once, and every file is fetched through it, so its
    access checks (e.g. the URL allowlist) apply to every request.
    """

    def __init__(
        self,
        uri: str,
        file_sources: Optional["ConfiguredFileSources"] = None,
        user_context=None,
    ):
        if "?" in uri or "#" in uri:
            raise RequestParameterInvalidException(
                f"Cannot read a directory from a URI with a query string or fragment [{uri}]"
            )
        self._uri = uri.rstrip("/")
        self._file_source, root_path = ensure_file_sources(file_sources).get_file_source_path(self._uri)
        self._root_path = root_path.rstrip("/")
        # File sources that take the whole URL as the path need each file's path percent-encoded.
        self._quote_paths = urlparse(self._root_path).scheme.lower() in ("http", "https", "ftp")
        self._user_context = user_context
        self._missing_statuses: tuple[int, ...] = (404,)

    def list_files(self) -> list[str] | None:
        """Return the paths of all files under the directory, or ``None`` if they cannot all be listed."""
        if not self._file_source.get_browsable():
            return None
        try:
            entries, _ = self._file_source.list(self._root_path, recursive=True, user_context=self._user_context)
        except Exception as e:
            # e.g. a public bucket that allows reading objects but not listing them.
            log.warning("Could not list directory [%s]: %s", self._uri, unicodify(e))
            return None
        if _listing_may_be_truncated(self._file_source, entries):
            log.warning("Listing of directory [%s] may be incomplete, it reached the file source limit", self._uri)
            return None
        # File sources differ on leading slashes, so compare both as absolute paths.
        root = f"/{self._root_path.strip('/')}"
        return [
            posixpath.relpath(f"/{entry.path.lstrip('/')}", root) for entry in entries if isinstance(entry, RemoteFile)
        ]

    def detect_missing_file_statuses(self) -> None:
        """Find out which HTTP statuses this directory's server uses for files that do not exist.

        A file that cannot exist is requested once: public S3 buckets that do not allow
        listing answer 403 instead of 404, and only then is 403 taken to mean missing.
        """
        with tempfile.TemporaryDirectory() as temp_dir:
            try:
                self.fetch(f".galaxy-missing-file-probe-{uuid.uuid4().hex}", temp_dir)
            except (HTTPError, RequestsHTTPError) as e:
                if _http_status(e) != 403:
                    raise
                self._missing_statuses = (403, 404)

    def fetch(self, rel_path: str, target_dir: str) -> bool:
        """Write the file at ``rel_path`` to the same path under ``target_dir``; return ``False`` if it does not exist."""
        if not safe_relpath(rel_path):
            raise RequestParameterInvalidException(f"Refusing to fetch unsafe path [{rel_path}]")
        target_path = os.path.join(target_dir, rel_path)
        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        try:
            source_path = quote(rel_path) if self._quote_paths else rel_path
            self._file_source.realize_to(
                f"{self._root_path}/{source_path}", target_path, user_context=self._user_context
            )
        except FileNotFoundError:
            found = False
        except (HTTPError, RequestsHTTPError) as e:
            if _http_status(e) not in self._missing_statuses:
                raise
            found = False
        else:
            return True
        unlink(target_path, ignore_errors=True)
        return found

    def fetch_all(self, rel_paths: Iterable[str], target_dir: str) -> int:
        """Fetch ``rel_paths`` under ``target_dir`` one at a time; return how many do not exist.

        ``rel_paths`` is consumed lazily, and HTTP connections are reused for all requests.
        """
        missing = 0
        with reuse_http_connections():
            for rel_path in rel_paths:
                if not self.fetch(rel_path, target_dir):
                    missing += 1
        return missing


def ensure_file_sources(file_sources: Optional["ConfiguredFileSources"]) -> "ConfiguredFileSources":
    if file_sources is None:
        file_sources = ConfiguredFileSources.from_dict(None, load_stock_plugins=True)
    return file_sources


def stream_to_file(stream, suffix="", prefix="", dir=None, text=False, **kwd):
    """Writes a stream to a temporary file, returns the temporary file's name"""
    fd, temp_name = tempfile.mkstemp(suffix=suffix, prefix=prefix, dir=dir, text=text)
    os.close(fd)
    return stream_to_path(stream, temp_name, **kwd)


def validate_uri_access(uri: str, is_admin: bool, ip_allowlist: list[IpAllowedListEntryT]) -> None:
    """Perform uniform checks on supplied URIs.

    - Prevent access to local IPs not found in ip_allowlist.
    - Don't allow non-admins to access file:// URIs.
    """
    validate_non_local(uri, ip_allowlist)
    if not is_admin and uri.lstrip().lower().startswith("file://"):
        raise AdminRequiredException()


def split_port(parsed_url: str, url: str) -> tuple[str, int]:
    try:
        idx = parsed_url.rindex(":")
        # We parse as an int and let this fail ungracefully if parsing
        # fails because we desire to fail closed rather than open.
        port = int(parsed_url[idx + 1 :])
        parsed_url = parsed_url[:idx]
        return (parsed_url, port)
    except Exception:
        raise RequestParameterInvalidException(f"Could not verify url '{url_without_userinfo(url)}'.")


def refuse_private_addresses(addresses: Iterable[str], ip_allowlist: list[IpAllowedListEntryT], label: str) -> None:
    """Refuse URLs or host names (``host``, ``host:port`` or ``host/path``) that resolve to this server's own network.

    An empty address is left to the caller, for whom it can mean the default server of a service. Any other
    address has to name a host.
    """
    for address in addresses:
        address = address.strip()
        if not address:
            continue
        try:
            hosts = {str(ipaddress.ip_address(address.strip("[]")))}
        except ValueError:
            url = address if "://" in address else f"//{address}"
            # urlsplit and urllib3 (used by requests) disagree on URLs like http://a\@b/, so check both
            hosts = {urlsplit(url).hostname or ""}
            try:
                hosts.add(parse_url(url).host or "")
            except LocationParseError:
                raise RequestParameterInvalidException(f"Could not verify the address '{address}'.")
        hosts.discard("")
        if not hosts:
            raise RequestParameterInvalidException(f"Could not find a host in '{address}', the address of {label}.")
        for host in hosts:
            host = host.strip("[]")
            try:
                resolve_allowed_addresses(host, None, ip_allowlist)
            except ConfigDoesNotAllowException as e:
                raise ConfigDoesNotAllowException(
                    f"{label} points to {host}, an address on this server's own network. An administrator can allow "
                    "it by adding its IP address to fetch_url_allowlist, which applies to every URL Galaxy fetches."
                ) from e
            except (OSError, UnicodeError) as e:
                raise MessageException(f"Could not find {host}, the address of {label}.") from e


def _host_matches_requests(host: str, url: str) -> bool:
    """Check DNS lookup of ``host`` names the host requests would connect to for ``url``."""
    try:
        prepared = requests.PreparedRequest()
        prepared.prepare_url(url.strip(), None)
        # getaddrinfo encodes str hosts with Python's idna (IDNA 2003) codec.
        return host.encode("idna").decode("ascii").lower() == urlparse(prepared.url).hostname
    except ValueError:
        return False


def validate_non_local(
    uri: str, ip_allowlist: list[IpAllowedListEntryT], schemes: tuple[str, ...] = HTTP_SCHEMES
) -> str:
    """Check the host of a URL with one of ``schemes`` against ``ip_allowlist``; return other strings unchanged."""
    # If it doesn't look like a URL, ignore it.
    scheme, sep, _ = uri.lstrip().partition("://")
    scheme = scheme.lower()
    if not sep or scheme not in schemes:
        return uri

    # Strip surrounding whitespace before passing url to urlparse()
    url = uri.strip()
    # Extract hostname component
    try:
        parsed_url = urlparse(url).netloc
    except ValueError:
        raise RequestParameterInvalidException(f"Could not verify url '{url_without_userinfo(url)}'.")
    if not parsed_url:
        raise RequestParameterInvalidException(f"Could not verify url '{url_without_userinfo(url)}'.")
    # If credentials are in this URL, we need to strip those.
    if parsed_url.count("@") > 0:
        # credentials.
        parsed_url = parsed_url[parsed_url.rindex("@") + 1 :]

    # Sometimes the netloc will contain the port which is not desired, so we
    # need to extract that.
    port = None
    # However, it could ALSO be an IPv6 address they've supplied.
    if ":" in parsed_url:
        # IPv6 addresses have colons in them already (it seems like always more than two)
        if parsed_url.count(":") >= 2:
            # Since IPv6 already use colons extensively, they wrap it in
            # brackets when there is a port, e.g. http://[2001:db8:1f70::999:de8:7648:6e8]:100/
            # However if it ends with a ']' then there is no port after it and
            # they've wrapped it in brackets just for fun.
            if "]" in parsed_url and not parsed_url.endswith("]"):
                parsed_url, port = split_port(parsed_url=parsed_url, url=url)
            else:
                # Plain ipv6 without port
                pass
        else:
            # This should finally be ipv4 with port. It cannot be IPv6 as that
            # was caught by earlier cases, and it cannot be due to credentials.
            parsed_url, port = split_port(parsed_url=parsed_url, url=url)

    # urllib percent-decodes hosts before resolving them; requests (http(s) only) may read some URLs differently.
    if unquote(parsed_url) != parsed_url or (scheme in HTTP_SCHEMES and not _host_matches_requests(parsed_url, url)):
        raise RequestParameterInvalidException(f"Could not verify url '{url_without_userinfo(url)}'.")

    # safe to log out, no credentials/request path, just an IP + port
    log.debug("parsed url %s, port:  %s", parsed_url, port)
    try:
        resolve_allowed_addresses(parsed_url, port, ip_allowlist)
    except (socket.gaierror, UnicodeError) as e:
        # UnicodeError covers idna codec failures (e.g. empty DNS labels in hosts like '...' or '..example.com')
        # which are not wrapped as socket.gaierror.
        log.debug("Could not resolve url '%s': '%s'", url_without_userinfo(url), e)
        raise RequestParameterInvalidException(f"Could not verify url '{url_without_userinfo(url)}'.")
    return url


# Addresses that providers and overlay networks hand out behind address translation (RFC 6598).
# ``is_private`` is false for them, and they are no more public than the private ranges.
SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")


def _is_local(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Tell whether ``ip`` is an address of a local network, which needs an entry in the allowlist."""
    ipv4 = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else ip
    return ip.is_private or (ipv4 is not None and ipv4 in SHARED_ADDRESS_SPACE)


def resolve_allowed_addresses(host: str, port: int | None, ip_allowlist: list[IpAllowedListEntryT]) -> list[str]:
    """Resolve ``host`` and return its addresses, or refuse if one of them is local and not in ``ip_allowlist``.

    Connecting to a returned address, instead of to ``host``, rules out that a second lookup names another one.
    """
    # Call getaddrinfo to resolve hostname into tuples containing IPs.
    addrinfo = socket.getaddrinfo(host, port)
    # Get the IP addresses that this entry resolves to (uniquely, in the order to try them)
    # We drop:
    #   AF_* family: It will resolve to AF_INET or AF_INET6, getaddrinfo(3) doesn't even mention AF_UNIX,
    #   socktype: We don't care if a stream/dgram/raw protocol
    #   protocol: we don't care if it is tcp or udp.
    addrinfo_results = list(dict.fromkeys(str(info[4][0]) for info in addrinfo))
    # There may be multiple (e.g. IPv4 + IPv6 or DNS round robin). Any one of these
    # could resolve to a local addresses (and could be returned by chance),
    # therefore we must check them all.
    for raw_ip in addrinfo_results:
        # Convert to an IP object so we can tell if it is in local address space.
        ip = ipaddress.ip_address(unicodify(raw_ip))
        # If this is a local address
        if _is_local(ip):
            results = []
            # If this IP is not anywhere in the allowlist
            for allowlisted in ip_allowlist:
                # If it's an IP address range (rather than a single one...)
                if isinstance(allowlisted, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
                    results.append(ip in allowlisted)
                else:
                    results.append(ip == allowlisted)

            if any(results):
                # If we had any True, then THIS (and ONLY THIS) IP address that
                # that specific DNS entry resolved to is in allowlisted and
                # safe to access. But we cannot exit here, we must ensure that
                # all IPs that that DNS entry resolves to are likewise safe.
                pass
            else:
                # Otherwise, we deny access.
                raise ConfigDoesNotAllowException("Access to this address is not permitted by server configuration")
    return addrinfo_results


CREDENTIAL_HEADERS = ("authorization", "cookie", "proxy-authorization")


class ValidatingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """A urllib redirect handler that runs validate_non_local on each redirect target before following it.

    A redirect to another host, or to another scheme or port other than the upgrade from http to https, is
    followed without the credential headers of the request. ``credential_headers`` names the headers a
    server takes credentials in besides ``CREDENTIAL_HEADERS``.
    """

    def __init__(
        self,
        ip_allowlist: list[IpAllowedListEntryT],
        schemes: tuple[str, ...] = HTTP_SCHEMES,
        credential_headers: tuple[str, ...] = (),
    ):
        self.ip_allowlist = ip_allowlist
        self.schemes = schemes
        self.credential_headers = {*CREDENTIAL_HEADERS, *(name.lower() for name in credential_headers)}

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme.lower() not in self.schemes:
            raise RequestParameterInvalidException(f"Refusing to follow redirect to unchecked URL scheme '{newurl}'.")
        validate_non_local(newurl, self.ip_allowlist, schemes=self.schemes)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        # urllib copies the request headers to the new request. Credentials go on only where requests would
        # send them: to the same host, on the same scheme and port or upgraded from http to https.
        if redirected is not None and SessionRedirectMixin().should_strip_auth(req.full_url, newurl):
            for name in list(redirected.headers):
                if name.lower() in self.credential_headers:
                    del redirected.headers[name]
        return redirected


class _ValidatingConnection(HTTPConnection):
    """A urllib3 connection to an address of its host that ``ip_allowlist`` permits."""

    def __init__(self, *args, ip_allowlist: list[IpAllowedListEntryT], **kwargs):
        super().__init__(*args, **kwargs)
        self.ip_allowlist = ip_allowlist

    def _new_conn(self) -> socket.socket:
        # Replaces urllib3's own lookup of the host, so the addresses that are checked are the ones connected to.
        # The host urllib3 itself looks up. Read with getattr, as the urllib3 type stubs that selenium installs
        # (types-urllib3, for urllib3 1.26) do not have the attribute.
        dns_host: str = getattr(self, "_dns_host")  # noqa: B009
        try:
            addresses = resolve_allowed_addresses(dns_host, self.port, self.ip_allowlist)
        except (socket.gaierror, UnicodeError) as e:
            raise NewConnectionError(self, f"Failed to resolve '{self.host}': {e}") from e
        error = None
        for address in addresses:
            try:
                sock = create_connection(
                    (address, self.port),
                    self.timeout,
                    source_address=self.source_address,
                    socket_options=self.socket_options,
                )
            except OSError as e:
                error = e
                continue
            sys.audit("http.client.connect", self, self.host, self.port)
            return sock
        if isinstance(error, socket.timeout):
            raise ConnectTimeoutError(
                self, f"Connection to {self.host} timed out. (connect timeout={self.timeout})"
            ) from error
        raise NewConnectionError(self, f"Failed to establish a new connection: {error}") from error


class _ValidatingHTTPSConnection(_ValidatingConnection, HTTPSConnection):
    """TLS is set up by urllib3 as usual, so the certificate is verified for the host."""


class _ValidatingConnectionPool(HTTPConnectionPool):
    ConnectionCls = _ValidatingConnection


class _ValidatingHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _ValidatingHTTPSConnection


class ValidatingAdapter(HTTPAdapter):
    """A requests adapter that connects only to addresses ``ip_allowlist`` permits.

    The host is resolved and checked when a connection is made, and the connection goes to one of
    the checked addresses. Requests sent through an outbound proxy are not covered: the proxy
    resolves the host.
    """

    __attrs__ = [*HTTPAdapter.__attrs__, "ip_allowlist"]

    def __init__(self, ip_allowlist: list[IpAllowedListEntryT], **kwargs):
        self.ip_allowlist = ip_allowlist
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        # Connections to proxies come from other pool managers.
        self.poolmanager.pool_classes_by_scheme = {
            "http": partial(_ValidatingConnectionPool, ip_allowlist=self.ip_allowlist),
            "https": partial(_ValidatingHTTPSConnectionPool, ip_allowlist=self.ip_allowlist),
        }


class _CheckedAddressHTTPConnection(http.client.HTTPConnection):
    """An http.client connection to an address of its host that ``ip_allowlist`` permits."""

    def __init__(self, *args, ip_allowlist: list[IpAllowedListEntryT], **kwargs):
        super().__init__(*args, **kwargs)
        self.ip_allowlist = ip_allowlist
        # http.client connects with this function. Replacing it replaces its lookup of the host, so the
        # addresses that are checked are the ones connected to.
        self._create_connection = self._connect_to_checked_address

    def _connect_to_checked_address(self, address, timeout, source_address) -> socket.socket:
        host, port = address
        error = None
        for checked_address in resolve_allowed_addresses(host, port, self.ip_allowlist):
            try:
                return socket.create_connection((checked_address, port), timeout, source_address)
            except OSError as e:
                error = e
        assert error
        raise error


class _CheckedAddressHTTPSConnection(_CheckedAddressHTTPConnection, http.client.HTTPSConnection):
    """TLS is set up by http.client as usual, so the certificate is verified for the host."""


def _sent_through_proxy(req: urllib.request.Request) -> bool:
    # urllib marks a request for a proxy in one of these two ways, the second for an https URL.
    return req.has_proxy() or bool(getattr(req, "_tunnel_host", None))


class ValidatingHTTPHandler(urllib.request.HTTPHandler):
    """A urllib HTTP handler that connects only to addresses ``ip_allowlist`` permits.

    Requests sent through an outbound proxy are not covered: the proxy resolves the host.
    """

    def __init__(self, ip_allowlist: list[IpAllowedListEntryT], **kwargs):
        super().__init__(**kwargs)
        self.ip_allowlist = ip_allowlist

    def do_open(self, http_class, req, **http_conn_args):
        if not _sent_through_proxy(req):
            http_class = partial(_CheckedAddressHTTPConnection, ip_allowlist=self.ip_allowlist)
        return super().do_open(http_class, req, **http_conn_args)


class ValidatingHTTPSHandler(urllib.request.HTTPSHandler):
    """Like :class:`ValidatingHTTPHandler`, for https URLs."""

    def __init__(self, ip_allowlist: list[IpAllowedListEntryT], **kwargs):
        super().__init__(**kwargs)
        self.ip_allowlist = ip_allowlist

    def do_open(self, http_class, req, **http_conn_args):
        if not _sent_through_proxy(req):
            http_class = partial(_CheckedAddressHTTPSConnection, ip_allowlist=self.ip_allowlist)
        return super().do_open(http_class, req, **http_conn_args)


class ValidatingFTPHandler(urllib.request.FTPHandler):
    """A urllib FTP handler that connects only to addresses ``ip_allowlist`` permits."""

    def __init__(self, ip_allowlist: list[IpAllowedListEntryT]):
        self.ip_allowlist = ip_allowlist

    def connect_ftp(self, user, passwd, host, port, dirs, timeout):
        # urllib has resolved the host by now: ``host`` is the address it connects to.
        resolve_allowed_addresses(host, port, self.ip_allowlist)
        return super().connect_ftp(user, passwd, host, port, dirs, timeout)


class ValidatingSession(GalaxySession):
    """A requests session that runs validate_non_local on each URL before sending it, redirect hops included.

    Its connections go to checked addresses only, see :class:`ValidatingAdapter`. The headers named in
    ``credential_headers`` are dropped on the redirects on which requests drops ``Authorization``. Like
    every session of ``galaxy.util.requests`` it sends Galaxy's default headers.
    """

    def __init__(self, ip_allowlist: list[IpAllowedListEntryT], credential_headers: tuple[str, ...] = ()):
        super().__init__()
        self.ip_allowlist = ip_allowlist
        self.credential_headers = credential_headers
        adapter = ValidatingAdapter(ip_allowlist)
        self.mount("https://", adapter)
        self.mount("http://", adapter)

    def send(self, request, **kwargs):
        assert request.url
        validate_non_local(request.url, self.ip_allowlist)
        return super().send(request, **kwargs)

    def rebuild_auth(self, prepared_request, response):
        if self.credential_headers and self.should_strip_auth(response.request.url, prepared_request.url):
            for name in self.credential_headers:
                prepared_request.headers.pop(name, None)
        super().rebuild_auth(prepared_request, response)


def refuse_a_private_address(url: str, ip_allowlist: list[IpAllowedListEntryT], label: str, example_url: str) -> None:
    """Refuse a URL that points into the network Galaxy itself sits on, with messages that name the file source.

    The URL is parsed as requests parses it, so the host that is checked is the one requests connects to.
    """
    try:
        parsed = parse_url(url.strip())
    except LocationParseError:
        parsed = None
    if parsed is None or parsed.scheme not in ("http", "https") or not parsed.host:
        raise MessageException(f"{label} needs an http or https URL like {example_url}, not {url}.")
    host = parsed.host.strip("[]")
    try:
        resolve_allowed_addresses(host, None, ip_allowlist)
    except ConfigDoesNotAllowException as e:
        raise ConfigDoesNotAllowException(
            f"{label} points to {host}, an address on this server's own network. An administrator "
            "can allow it by adding its IP address to fetch_url_allowlist, which applies to every URL "
            "Galaxy fetches."
        ) from e
    except (OSError, UnicodeError) as e:
        raise MessageException(f"Could not find {host}, the address of {label}.") from e


def url_origin(url: str) -> tuple[str | None, str | None, int | None]:
    """The scheme, host and port of ``url``, to keep credentials to the origin they belong to."""
    parsed = parse_url(url.strip())
    return parsed.scheme, parsed.host, parsed.port


@contextmanager
def get_checking_every_redirect(
    url: str,
    check_url: Callable[[str], None],
    headers_for: Callable[[str], dict[str, str]],
    params: dict[str, str] | None = None,
    max_redirects: int = 5,
    method: str = "GET",
    json: Any = None,
) -> Iterator[requests.Response]:
    """Stream a request to ``url``, following redirects here so ``check_url`` vets each hop before it is requested.

    ``headers_for`` gets each hop's URL, so credentials can be kept to the origin they belong to. A ``json`` body
    is never sent on to a redirect target, so it needs ``max_redirects=0``.
    """
    if json is not None and max_redirects:
        raise ValueError("A request with a body does not follow redirects; pass max_redirects=0.")
    for _ in range(max_redirects + 1):
        check_url(url)
        response = galaxy_requests.request(
            method,
            url,
            params=params,
            json=json,
            headers=headers_for(url),
            stream=True,
            timeout=DEFAULT_SOCKET_TIMEOUT,
            allow_redirects=False,
        )
        if not response.is_redirect:
            break
        response.close()
        url, params = urljoin(response.url, response.headers["Location"]), None
    else:
        if not max_redirects:
            raise requests.exceptions.TooManyRedirects(
                f"The request was redirected to {url}, which it does not follow."
            )
        raise requests.exceptions.TooManyRedirects(f"More than {max_redirects} redirects, the last to {url}.")
    with response:
        yield response


@contextmanager
def open_checking_every_redirect(
    url: str,
    service: str,
    check_url: Callable[[str], None],
    headers_for: Callable[[str], dict[str, str]],
    params: dict[str, str] | None = None,
    max_redirects: int = 5,
    check_status: Callable[[requests.Response], None] | None = None,
    method: str = "GET",
    json: Any = None,
) -> Iterator[requests.Response]:
    """``get_checking_every_redirect`` for a file source, with error statuses and dropped connections turned
    into Galaxy errors that name ``service``.

    ``check_status`` sees the response first, to raise a more specific error for the service.
    """
    try:
        with get_checking_every_redirect(url, check_url, headers_for, params, max_redirects, method, json) as response:
            if check_status:
                check_status(response)
            if response.status_code in (400, 422):
                raise RequestParameterInvalidException(f"{service} could not process the request [{response.url}].")
            if response.status_code == 404:
                raise ObjectNotFound(f"{service} object not found [{response.url}].")
            if response.status_code in (401, 403):
                raise AuthenticationRequired(f"{service} refused access to {response.url}.")
            response.raise_for_status()
            yield response
    # urllib3 raises its own errors when a connection drops while the body is read
    except (requests.exceptions.RequestException, Urllib3HTTPError) as e:
        raise MessageException(f"Could not get {url} from {service}. Reason: {e}") from e
