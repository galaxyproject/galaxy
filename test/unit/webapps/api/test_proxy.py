import ipaddress
import ssl

import httpx
import pytest

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    TLS_HOSTNAME,
)
from galaxy.webapps.galaxy.api.proxy import ValidatingTransport

LOOPBACK_NET = ipaddress.ip_network("127.0.0.0/24")


def _client(ip_allowlist: list[IpAllowedListEntryT], verify: ssl.SSLContext | bool = True) -> httpx.AsyncClient:
    transport = ValidatingTransport(ip_allowlist, httpx.AsyncHTTPTransport(verify=verify))
    return httpx.AsyncClient(transport=transport, timeout=5)


@pytest.mark.parametrize("addresses", [[LOCAL_ADDRESS], [PUBLIC_ADDRESS, LOCAL_ADDRESS]])
async def test_transport_refuses_host_with_a_private_address(
    addresses: list[str], fake_dns: FakeDns, local_http_server: LocalServer
) -> None:
    fake_dns.set("internal.example", addresses)
    async with _client([]) as client:
        with pytest.raises(ConfigDoesNotAllowException):
            await client.get(local_http_server.url("internal.example"))
    assert not local_http_server.requests


async def test_transport_connects_to_checked_address(fake_dns: FakeDns, local_http_server: LocalServer) -> None:
    # A second lookup would name an address without a server.
    fake_dns.set("internal.example", [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    url = local_http_server.url("internal.example")
    async with _client([LOOPBACK_NET]) as client:
        response = await client.get(url)
    assert response.content == LocalServer.BODY
    assert response.url == url
    assert [request.host for request in local_http_server.requests] == [f"internal.example:{local_http_server.port}"]


async def test_transport_tries_every_address_of_a_host(fake_dns: FakeDns, local_http_server: LocalServer) -> None:
    # Nothing listens on the first address.
    fake_dns.set("internal.example", ["::1", LOCAL_ADDRESS])
    async with _client([LOOPBACK_NET, ipaddress.ip_address("::1")]) as client:
        response = await client.get(local_http_server.url("internal.example"))
    assert response.content == LocalServer.BODY


async def test_transport_verifies_certificate_for_hostname(fake_dns: FakeDns, local_https_server: LocalServer) -> None:
    fake_dns.set(TLS_HOSTNAME, [LOCAL_ADDRESS])
    fake_dns.set("other.example", [LOCAL_ADDRESS])
    assert local_https_server.ca_path
    context = ssl.create_default_context(cafile=local_https_server.ca_path)
    async with _client([LOOPBACK_NET], verify=context) as client:
        response = await client.get(local_https_server.url(TLS_HOSTNAME))
        assert response.content == LocalServer.BODY
        # The server is the same, but its certificate is not valid for this host.
        with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
            await client.get(local_https_server.url("other.example"))
    assert local_https_server.server_names == [TLS_HOSTNAME, "other.example"]
    assert len(local_https_server.requests) == 1
