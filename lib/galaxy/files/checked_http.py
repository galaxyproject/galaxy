"""HTTP clients for file sources whose server address can come from a user.

A file source that sends requests to an address taken from its configuration uses these instead of
``requests``, ``urllib``, ``aiohttp`` or ``httpx``: the configuration of a user-defined file source is
written by a user. Each URL requested through them, redirect hops included, is checked against
``fetch_url_allowlist``, and their connections go only to addresses that were checked.

Requests sent through an outbound proxy are not covered: the proxy resolves the host. Galaxy has to be
able to resolve the host of the server itself, also when a proxy is set.
"""

import asyncio
import socket
import urllib.request
from http.client import HTTPResponse
from typing import (
    Any,
)

import requests

try:
    import aiohttp
    from aiohttp import SocketFactoryType
    from aiohttp.abc import (
        AbstractResolver,
        ResolveResult,
    )
except ImportError:
    aiohttp = None  # type: ignore[assignment]
    AbstractResolver = object  # type: ignore[assignment,misc]

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.files.uris import (
    HTTP_SCHEMES,
    resolve_allowed_addresses,
    validate_non_local,
    ValidatingHTTPHandler,
    ValidatingHTTPSHandler,
    ValidatingRedirectHandler,
    ValidatingSession,
)
from galaxy.util import DEFAULT_SOCKET_TIMEOUT
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.requests import create_ssl_context
from galaxy.util.user_agent import get_default_headers

IpAllowlist = list[IpAllowedListEntryT]


def check_server_address(url: str, ip_allowlist: IpAllowlist) -> None:
    """Refuse ``url`` unless it is an http(s) URL whose host ``ip_allowlist`` permits.

    This is the check for a file source that hands its server address to a third-party client instead of
    sending the requests itself. Run it each time before the client is created. It covers the address as
    configured, at the time of the check: the client resolves the host again when it connects, and the
    redirects it follows are not checked.
    """
    scheme, separator, _ = url.lstrip().partition("://")
    if not separator or scheme.lower() not in HTTP_SCHEMES:
        raise RequestParameterInvalidException(f"Expected an http or https URL, got '{url}'.")
    validate_non_local(url, ip_allowlist)


def checked_session(ip_allowlist: IpAllowlist, credential_headers: tuple[str, ...] = ()) -> ValidatingSession:
    """Return a ``requests`` session for the server of a file source; close it after use.

    Use one session per operation: a session keeps the cookies a server sets, and a file source is shared
    between users. Name in ``credential_headers`` each header other than ``Authorization`` that carries
    a credential of the server, so that a redirect to another host is followed without it.
    """
    session = ValidatingSession(ip_allowlist, credential_headers)
    session.headers.update(get_default_headers())
    return session


def checked_request(
    method: str, url: str, ip_allowlist: IpAllowlist, credential_headers: tuple[str, ...] = (), **kwargs: Any
) -> requests.Response:
    """Send one request to the server of a file source, like ``requests.request``.

    ``credential_headers`` is as for :func:`checked_session`.
    """
    with checked_session(ip_allowlist, credential_headers) as session:
        return session.request(method, url, **kwargs)


def checked_urlopen(
    request: str | urllib.request.Request,
    ip_allowlist: IpAllowlist,
    timeout: float = DEFAULT_SOCKET_TIMEOUT,
    credential_headers: tuple[str, ...] = (),
) -> HTTPResponse:
    """Open an http(s) URL on the server of a file source, like ``urllib.request.urlopen``.

    ``credential_headers`` is as for :func:`checked_session`.
    """
    url = request if isinstance(request, str) else request.full_url
    check_server_address(url, ip_allowlist)
    opener = urllib.request.build_opener(
        ValidatingRedirectHandler(ip_allowlist, credential_headers=credential_headers),
        ValidatingHTTPHandler(ip_allowlist),
        ValidatingHTTPSHandler(ip_allowlist),
    )
    response: HTTPResponse = opener.open(request, timeout=timeout)
    return response


class _CheckedResolver(AbstractResolver):
    """Resolves a host to the addresses ``ip_allowlist`` permits, so that aiohttp connects only to those.

    aiohttp keeps the hostname for TLS, so the certificate is verified for the host.
    """

    def __init__(self, ip_allowlist: IpAllowlist):
        self.ip_allowlist = ip_allowlist

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> "list[ResolveResult]":
        addresses = await asyncio.get_running_loop().run_in_executor(
            None, resolve_allowed_addresses, host, port, self.ip_allowlist
        )
        return [
            {
                "hostname": host,
                "host": address,
                "port": port,
                "family": socket.AF_INET6 if ":" in address else socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
            for address in addresses
        ]

    async def close(self) -> None:
        pass


def _checked_socket_factory(ip_allowlist: IpAllowlist) -> "SocketFactoryType":
    def checked_socket(addr_info: Any) -> socket.socket:
        family, type_, proto, _, address = addr_info
        # aiohttp makes every connection with a socket from here, also the one to a host given as an IP
        # address, which it does not pass to the resolver.
        resolve_allowed_addresses(address[0], address[1], ip_allowlist)
        return socket.socket(family=family, type=type_, proto=proto)

    return checked_socket


def checked_aiohttp_session(
    ip_allowlist: IpAllowlist, connection_limit: int = 100, **kwargs: Any
) -> "aiohttp.ClientSession":
    """Return an ``aiohttp`` session for the server of a file source; ``kwargs`` go to ``aiohttp.ClientSession``.

    The check is made when a connection is set up, for the first request and for each redirect hop alike:
    a host is resolved once, and the connection goes to one of the addresses that were checked. Create
    the session inside a running event loop.
    """
    if aiohttp is None:
        raise ImportError("aiohttp is required for this file source")
    connector = aiohttp.TCPConnector(
        resolver=_CheckedResolver(ip_allowlist),
        socket_factory=_checked_socket_factory(ip_allowlist),
        # Each connection is made to addresses resolved and checked for it.
        use_dns_cache=False,
        limit=connection_limit,
        ssl=create_ssl_context(),
    )
    return aiohttp.ClientSession(connector=connector, **kwargs)
