import ipaddress
import ssl
import threading
from collections.abc import Iterator
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import StreamingResponse

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.util.config_parsers import IpAllowedListEntryT
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    TLS_HOSTNAME,
)
from galaxy.webapps.galaxy.api.proxy import (
    FastAPIProxy,
    MAX_REDIRECTS,
    ValidatingTransport,
)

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


class RecordingServer:
    """A web server on the loopback interface that records what it sent and which connections its clients closed.

    ``/large`` answers with ``LARGE_BODY_SIZE`` bytes, ``/loop`` redirects to itself and any other path
    redirects to ``redirect_target``. The server keeps each connection open until the client closes it.
    """

    LARGE_BODY_SIZE = 64 * 1024 * 1024
    WAIT = 10

    def __init__(self) -> None:
        self.redirect_target = "/large"
        self.paths: list[str] = []
        self.body_bytes_sent = 0
        self._closed_by_client = 0
        self._closed = threading.Condition()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self._respond(with_body=True)

            def do_HEAD(self) -> None:
                self._respond(with_body=False)

            def _respond(self, with_body: bool) -> None:
                server.paths.append(self.path)
                if self.path == "/large":
                    self.send_response(200)
                    self.send_header("Content-Length", str(server.LARGE_BODY_SIZE))
                    self.end_headers()
                    if with_body:
                        self._send_large_body()
                else:
                    self.send_response(302)
                    self.send_header("Location", self.path if self.path == "/loop" else server.redirect_target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                self._wait_for_client_to_close()

            def _send_large_body(self) -> None:
                chunk = b"x" * 65536
                try:
                    while server.body_bytes_sent < server.LARGE_BODY_SIZE:
                        self.wfile.write(chunk)
                        server.body_bytes_sent += len(chunk)
                except OSError:
                    pass

            def _wait_for_client_to_close(self) -> None:
                self.close_connection = True
                self.connection.settimeout(server.WAIT)
                try:
                    closed_by_client = self.connection.recv(1) == b""
                except TimeoutError:
                    closed_by_client = False
                except OSError:
                    closed_by_client = True
                if closed_by_client:
                    with server._closed:
                        server._closed_by_client += 1
                        server._closed.notify_all()

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer((LOCAL_ADDRESS, 0), Handler)
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://{LOCAL_ADDRESS}:{self.port}{path}"

    def wait_for_closed_connections(self, count: int) -> bool:
        """Wait until clients have closed ``count`` connections; False if they have not in time."""
        with self._closed:
            return self._closed.wait_for(lambda: self._closed_by_client >= count, timeout=self.WAIT)

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def recording_server() -> Iterator[RecordingServer]:
    server = RecordingServer()
    try:
        yield server
    finally:
        server.stop()


async def _proxy(url: str, method: str = "GET") -> Any:
    """Call the proxy endpoint as a user of a Galaxy that allows fetching from the loopback interface."""
    config = SimpleNamespace(fetch_url_allowlist_ips=[LOOPBACK_NET])
    trans: Any = SimpleNamespace(anonymous=False, user_is_admin=False, app=SimpleNamespace(config=config))
    return await FastAPIProxy().proxy(Request({"type": "http", "method": method, "headers": []}), url, trans)


async def test_proxy_does_not_read_response_before_streaming_it(recording_server: RecordingServer) -> None:
    response = await _proxy(recording_server.url("/large"))
    assert isinstance(response, StreamingResponse)
    chunks = aiter(response.body_iterator)
    try:
        assert await anext(chunks)
        # The server cannot send more than the client reads and the buffers of the connection hold.
        assert recording_server.body_bytes_sent < RecordingServer.LARGE_BODY_SIZE
    finally:
        await chunks.aclose()
    assert recording_server.wait_for_closed_connections(1)
    assert recording_server.body_bytes_sent < RecordingServer.LARGE_BODY_SIZE


async def test_proxy_closes_redirect_response_before_streaming(recording_server: RecordingServer) -> None:
    response = await _proxy(recording_server.url("/redirect"))
    chunks = aiter(response.body_iterator)
    try:
        assert await anext(chunks)
        assert recording_server.paths == ["/redirect", "/large"]
        # The connection of the redirect is closed while the response it led to is still open.
        assert recording_server.wait_for_closed_connections(1)
    finally:
        await chunks.aclose()
    assert recording_server.wait_for_closed_connections(2)


@pytest.mark.parametrize("method", ["GET", "HEAD"])
async def test_proxy_closes_connection_when_redirect_is_refused(
    method: str, fake_dns: FakeDns, recording_server: RecordingServer
) -> None:
    fake_dns.set("private.example", ["10.0.0.1"])
    recording_server.redirect_target = "http://private.example/data"
    with pytest.raises(ConfigDoesNotAllowException):
        await _proxy(recording_server.url("/redirect"), method=method)
    assert recording_server.wait_for_closed_connections(1)


async def test_proxy_closes_connections_after_too_many_redirects(recording_server: RecordingServer) -> None:
    with pytest.raises(RequestParameterInvalidException, match="Too many redirects"):
        await _proxy(recording_server.url("/loop"))
    assert recording_server.paths == ["/loop"] * (MAX_REDIRECTS + 1)
    assert recording_server.wait_for_closed_connections(MAX_REDIRECTS + 1)
