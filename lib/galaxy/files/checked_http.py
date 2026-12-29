"""HTTP clients for file sources whose server address can come from a user.

A file source that sends requests to an address taken from its configuration uses these instead of
``requests``, ``urllib``, ``aiohttp`` or ``httpx``: the configuration of a user-defined file source is
written by a user. Each URL requested through them, redirect hops included, is checked against
``fetch_url_allowlist``, and their connections go only to addresses that were checked.

Requests sent through an outbound proxy are checked by URL only: the proxy resolves the host.
"""

import asyncio
import socket
import urllib.request
from http.client import HTTPResponse
from typing import (
    Any,
    Union,
)

import requests

try:
    import aiohttp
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


def checked_session(ip_allowlist: IpAllowlist) -> ValidatingSession:
    """Return a ``requests`` session for the server of a file source; close it after use.

    Use one session per operation: a session keeps the cookies a server sets, and a file source is shared
    between users.
    """
    session = ValidatingSession(ip_allowlist)
    session.headers.update(get_default_headers())
    return session


def checked_request(method: str, url: str, ip_allowlist: IpAllowlist, **kwargs: Any) -> requests.Response:
    """Send one request to the server of a file source, like ``requests.request``."""
    with checked_session(ip_allowlist) as session:
        return session.request(method, url, **kwargs)


def checked_urlopen(
    request: Union[str, urllib.request.Request], ip_allowlist: IpAllowlist, timeout: float = DEFAULT_SOCKET_TIMEOUT
) -> HTTPResponse:
    """Open an http(s) URL on the server of a file source, like ``urllib.request.urlopen``."""
    url = request if isinstance(request, str) else request.full_url
    check_server_address(url, ip_allowlist)
    opener = urllib.request.build_opener(
        ValidatingRedirectHandler(ip_allowlist),
        ValidatingHTTPHandler(ip_allowlist),
        ValidatingHTTPSHandler(ip_allowlist),
    )
    return opener.open(request, timeout=timeout)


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


def checked_aiohttp_session(
    ip_allowlist: IpAllowlist, connection_limit: int = 100, **kwargs: Any
) -> "aiohttp.ClientSession":
    """Return an ``aiohttp`` session for the server of a file source; ``kwargs`` go to ``aiohttp.ClientSession``.

    Create it inside a running event loop.
    """
    if aiohttp is None:
        raise ImportError("aiohttp is required for this file source")

    async def check_url(request: "aiohttp.ClientRequest", handler: Any) -> "aiohttp.ClientResponse":
        # aiohttp runs this for each request it sends, so for each redirect hop too. The resolver is not
        # asked about a host that is an IP address, this check is what covers those.
        await asyncio.get_running_loop().run_in_executor(None, validate_non_local, str(request.url), ip_allowlist)
        return await handler(request)

    connector = aiohttp.TCPConnector(
        resolver=_CheckedResolver(ip_allowlist),
        # Each connection is made to addresses resolved and checked for it.
        use_dns_cache=False,
        limit=connection_limit,
    )
    return aiohttp.ClientSession(connector=connector, middlewares=(check_url,), **kwargs)
