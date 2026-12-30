"""Test helpers that put a local web server behind a hostname: a fake DNS and a server that can speak TLS.

The fixture for an HTTPS server, which makes its certificate, is in :mod:`galaxy.util.unittest_utils.local_https`.
"""

from __future__ import annotations

import socket
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from typing import Any

import pytest

PUBLIC_ADDRESS = "8.8.8.8"
LOCAL_ADDRESS = "127.0.0.1"


class FakeDns:
    """Answers the lookups of the hosts it was given, the others are resolved as usual."""

    def __init__(self) -> None:
        self._real_getaddrinfo = socket.getaddrinfo
        self._lookups: dict[str, list[list[str]]] = {}

    def set(self, host: str, *lookups: list[str]) -> None:
        """Answer successive lookups of ``host`` with ``lookups``, each a list of addresses; the last one repeats."""
        self._lookups[host] = list(lookups)

    def getaddrinfo(self, host: Any, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        lookups = self._lookups.get(host)
        if lookups is None:
            return self._real_getaddrinfo(host, port, *args, **kwargs)
        addresses = lookups.pop(0) if len(lookups) > 1 else lookups[0]
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port or 0)) for address in addresses
        ]

    def gethostbyname(self, host: str) -> str:
        return str(self.getaddrinfo(host, None, socket.AF_INET)[0][4][0])


@pytest.fixture
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> FakeDns:
    dns = FakeDns()
    monkeypatch.setattr(socket, "getaddrinfo", dns.getaddrinfo)
    # urllib resolves ftp hosts with this
    monkeypatch.setattr(socket, "gethostbyname", dns.gethostbyname)
    return dns


@dataclass
class ReceivedRequest:
    path: str
    host: str | None


class LocalServer:
    """A web server on the loopback interface that answers every GET with ``BODY`` and records its requests.

    With ``ca_path`` and ``key_path`` it speaks HTTPS with that self-signed certificate, which clients
    can trust through ``ca_path``.
    """

    BODY = b"local data"

    def __init__(self, ca_path: str | None = None, key_path: str | None = None) -> None:
        self.requests: list[ReceivedRequest] = []
        # The server names that TLS clients asked for.
        self.server_names: list[str | None] = []
        self.ca_path = ca_path
        received = self.requests

        class Handler(BaseHTTPRequestHandler):
            # keeps connections open, like most servers
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self._send_headers()
                self.wfile.write(LocalServer.BODY)

            def do_HEAD(self) -> None:
                self._send_headers()

            def _send_headers(self) -> None:
                received.append(ReceivedRequest(path=self.path, host=self.headers.get("Host")))
                self.send_response(200)
                self.send_header("Content-Length", str(len(LocalServer.BODY)))
                if self.headers.get("Connection", "").lower() == "close":
                    # confirms that it closes the connection, like most servers
                    self.send_header("Connection", "close")
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer((LOCAL_ADDRESS, 0), Handler)
        self.port = self._server.server_address[1]
        if ca_path:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(ca_path, key_path)
            context.sni_callback = lambda sock, server_name, context: self.server_names.append(server_name)
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, host: str = LOCAL_ADDRESS, path: str = "/data") -> str:
        scheme = "https" if self.ca_path else "http"
        return f"{scheme}://{host}:{self.port}{path}"

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def local_http_server() -> Iterator[LocalServer]:
    server = LocalServer()
    try:
        yield server
    finally:
        server.stop()


TLS_HOSTNAME = "secure.example"
