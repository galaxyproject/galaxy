import asyncio
import ipaddress
import ssl
import urllib.request
from collections.abc import Callable

import aiohttp
import pytest

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.files.checked_http import (
    check_server_address,
    checked_aiohttp_session,
    checked_request,
    checked_urlopen,
    IpAllowlist,
)
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    ReceivedRequest,
    TLS_HOSTNAME,
)

LOOPBACK = ipaddress.ip_address(LOCAL_ADDRESS)

Get = Callable[[str, IpAllowlist], bytes]


def _get_with_requests(url: str, ip_allowlist: IpAllowlist) -> bytes:
    return checked_request("GET", url, ip_allowlist, timeout=5).content


def _get_with_urllib(url: str, ip_allowlist: IpAllowlist) -> bytes:
    with checked_urlopen(url, ip_allowlist, timeout=5) as response:
        return response.read()


def _get_with_aiohttp(url: str, ip_allowlist: IpAllowlist, **kwargs) -> bytes:
    async def get() -> bytes:
        async with checked_aiohttp_session(ip_allowlist) as session, session.get(url, **kwargs) as response:
            return await response.read()

    return asyncio.run(get())


@pytest.fixture(params=[_get_with_requests, _get_with_urllib, _get_with_aiohttp], ids=["requests", "urllib", "aiohttp"])
def get(request: pytest.FixtureRequest) -> Get:
    return request.param


@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_private_address(get: Get, host: str, fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        get(local_http_server.url(host), [])
    assert not local_http_server.requests


@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_reaches_allowlisted_private_address(get: Get, host: str, fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    assert get(local_http_server.url(host), [LOOPBACK]) == LocalServer.BODY
    assert len(local_http_server.requests_to(host)) == 1


@pytest.mark.usefixtures("public_address_served_locally")
def test_follows_redirect_between_public_addresses(get: Get, fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("other.example", [PUBLIC_ADDRESS])
    local_http_server.redirect("/start", local_http_server.url("other.example"))
    assert get(local_http_server.url("public.example", "/start"), []) == LocalServer.BODY
    assert [request.path for request in local_http_server.requests_to("other.example")] == ["/data"]


API_KEY_HEADER = "X-Api-Key"


def _send_api_key_with_requests(url: str) -> None:
    checked_request("GET", url, [], credential_headers=(API_KEY_HEADER,), headers={API_KEY_HEADER: "key"}, timeout=5)


def _send_api_key_with_urllib(url: str) -> None:
    request = urllib.request.Request(url, headers={API_KEY_HEADER: "key"})
    checked_urlopen(request, [], timeout=5, credential_headers=(API_KEY_HEADER,)).close()


send_api_key = pytest.mark.parametrize(
    "send_api_key", [_send_api_key_with_requests, _send_api_key_with_urllib], ids=["requests", "urllib"]
)


def _has_api_key(request: ReceivedRequest) -> bool:
    return API_KEY_HEADER.lower() in {name.lower() for name in request.headers}


@send_api_key
@pytest.mark.usefixtures("public_address_served_locally")
def test_drops_named_credential_header_on_redirect_to_other_host(
    send_api_key: Callable[[str], None], fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("other.example", [PUBLIC_ADDRESS])
    local_http_server.redirect("/start", local_http_server.url("other.example"))
    send_api_key(local_http_server.url("public.example", "/start"))
    assert [_has_api_key(request) for request in local_http_server.requests_to("public.example")] == [True]
    assert [_has_api_key(request) for request in local_http_server.requests_to("other.example")] == [False]


@send_api_key
@pytest.mark.usefixtures("public_address_served_locally")
def test_keeps_named_credential_header_on_redirect_to_same_host(
    send_api_key: Callable[[str], None], fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    local_http_server.redirect("/start", local_http_server.url("public.example"))
    send_api_key(local_http_server.url("public.example", "/start"))
    assert [_has_api_key(request) for request in local_http_server.requests] == [True, True]


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize("private_host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_redirect_to_private_address(
    get: Get, private_host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    local_http_server.redirect("/start", local_http_server.url(private_host))
    with pytest.raises(ConfigDoesNotAllowException):
        get(local_http_server.url("public.example", "/start"), [])
    assert [request.path for request in local_http_server.requests] == ["/start"]


@pytest.mark.parametrize("get", [_get_with_requests, _get_with_urllib], ids=["requests", "urllib"])
def test_connects_only_to_checked_address(get: Get, fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        get(local_http_server.url("changing.example"), [])
    assert not local_http_server.requests


def test_aiohttp_session_connects_to_the_address_it_checked(
    fake_dns: FakeDns, local_http_server: LocalServer, public_address_served_locally: list[int]
):
    # The session looks a host up once: it checks the answer and connects to it.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    assert _get_with_aiohttp(local_http_server.url("changing.example"), []) == LocalServer.BODY
    assert public_address_served_locally == [local_http_server.port]


def test_aiohttp_session_refuses_host_with_a_private_address_among_others(
    fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("several.example", [LOCAL_ADDRESS, PUBLIC_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        _get_with_aiohttp(local_http_server.url("several.example"), [])
    assert not local_http_server.requests


def test_aiohttp_session_checks_requests_that_set_their_own_middlewares(local_http_server: LocalServer):
    with pytest.raises(ConfigDoesNotAllowException):
        _get_with_aiohttp(local_http_server.url(), [], middlewares=())
    assert not local_http_server.requests


def test_aiohttp_session_verifies_certificate_for_hostname(fake_dns: FakeDns, local_https_server: LocalServer):
    fake_dns.set(TLS_HOSTNAME, [LOCAL_ADDRESS])
    fake_dns.set("other.example", [LOCAL_ADDRESS])
    trusted = ssl.create_default_context(cafile=local_https_server.ca_path)
    assert _get_with_aiohttp(local_https_server.url(TLS_HOSTNAME), [LOOPBACK], ssl=trusted) == LocalServer.BODY
    with pytest.raises(aiohttp.ClientConnectorCertificateError):
        _get_with_aiohttp(local_https_server.url("other.example"), [LOOPBACK], ssl=trusted)
    assert local_https_server.server_names == [TLS_HOSTNAME, "other.example"]
    assert len(local_https_server.requests) == 1


@pytest.mark.parametrize("url", ["file:///etc/hostname", "ftp://public.example/data", "public.example/data"])
def test_checked_urlopen_refuses_other_than_http_urls(url: str):
    with pytest.raises(RequestParameterInvalidException):
        checked_urlopen(url, [])


@pytest.mark.parametrize("url", ["internal.example", "ftp://internal.example", "//internal.example/"])
def test_check_server_address_refuses_other_than_http_urls(url: str):
    with pytest.raises(RequestParameterInvalidException):
        check_server_address(url, [LOOPBACK])


def test_check_server_address(fake_dns: FakeDns):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    check_server_address("https://public.example", [])
    check_server_address("https://internal.example", [LOOPBACK])
    with pytest.raises(ConfigDoesNotAllowException):
        check_server_address("https://internal.example", [])
