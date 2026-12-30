"""Test helpers that put a local web server behind a hostname: a fake DNS and a server that can speak TLS."""

from __future__ import annotations

import datetime
import json
import socket
import ssl
import threading
from collections.abc import Iterator
from dataclasses import (
    dataclass,
    field,
)
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import (
    hashes,
    serialization,
)
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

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


@pytest.fixture
def public_address_served_locally(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Send connections to ``PUBLIC_ADDRESS`` to the loopback interface, where a local server stands in for a public one.

    Returns the list of ports such connections were made to, which grows as they are made.
    """
    real_connect = socket.socket.connect
    ports: list[int] = []

    def connect(sock: socket.socket, address: Any) -> None:
        if isinstance(address, tuple) and address[0] == PUBLIC_ADDRESS:
            ports.append(address[1])
            address = (LOCAL_ADDRESS, *address[1:])
        real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    return ports


@dataclass
class ReceivedRequest:
    path: str
    host: str | None
    method: str = "GET"


@dataclass
class Reply:
    status: int = 200
    body: bytes = b"local data"
    headers: dict[str, str] = field(default_factory=dict)


class LocalServer:
    """A web server on the loopback interface that records its requests.

    It answers a request with the reply set in ``replies`` for its method and path (``"POST /path"``), or else
    for its path (without the query string), and with ``BODY`` when there is none.

    With ``tls_hostname`` it speaks HTTPS with a self-signed certificate for that hostname only, written
    to ``ca_path`` so that clients can trust it.
    """

    BODY = b"local data"

    def __init__(self, tls_hostname: str | None = None, directory: Path | None = None) -> None:
        self.requests: list[ReceivedRequest] = []
        # The server names that TLS clients asked for.
        self.server_names: list[str | None] = []
        self.ca_path: str | None = None
        self.replies: dict[str, Reply] = {}
        received = self.requests
        replies = self.replies

        class Handler(BaseHTTPRequestHandler):
            # keeps connections open, like most servers
            protocol_version = "HTTP/1.1"

            def do_GET(self) -> None:
                self.wfile.write(self._send_headers())

            def do_HEAD(self) -> None:
                self._send_headers()

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.wfile.write(self._send_headers())

            do_PUT = do_POST

            def _send_headers(self) -> bytes:
                received.append(ReceivedRequest(path=self.path, host=self.headers.get("Host"), method=self.command))
                path = self.path.partition("?")[0]
                reply = replies.get(f"{self.command} {path}") or replies.get(path, Reply())
                self.send_response(reply.status)
                for name, value in reply.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(reply.body)))
                if self.headers.get("Connection", "").lower() == "close":
                    # confirms that it closes the connection, like most servers
                    self.send_header("Connection", "close")
                self.end_headers()
                return reply.body

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer((LOCAL_ADDRESS, 0), Handler)
        self.port = self._server.server_address[1]
        if tls_hostname:
            assert directory, "a directory is needed to write the certificate to"
            self.ca_path = str(directory / "certificate.pem")
            key_path = str(directory / "key.pem")
            _write_self_signed_certificate(tls_hostname, self.ca_path, key_path)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(self.ca_path, key_path)
            context.sni_callback = lambda sock, server_name, context: self.server_names.append(server_name)
            self._server.socket = context.wrap_socket(self._server.socket, server_side=True)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, host: str = LOCAL_ADDRESS, path: str = "/data") -> str:
        scheme = "https" if self.ca_path else "http"
        return f"{scheme}://{host}:{self.port}{path}"

    def reply_json(self, path: str, data: Any, status: int = 200, method: str | None = None) -> None:
        key = f"{method} {path}" if method else path
        self.replies[key] = Reply(status, json.dumps(data).encode(), {"Content-Type": "application/json"})

    def redirect(self, path: str, location: str) -> None:
        self.replies[path] = Reply(302, b"", {"Location": location})

    def requests_to(self, host: str) -> list[ReceivedRequest]:
        """The requests that were sent to ``host``, going by their Host header."""
        return [request for request in self.requests if (request.host or "").rpartition(":")[0] == host]

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _write_self_signed_certificate(hostname: str, certificate_path: str, key_path: str) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    Path(certificate_path).write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    Path(key_path).write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )


@pytest.fixture
def local_http_server() -> Iterator[LocalServer]:
    server = LocalServer()
    try:
        yield server
    finally:
        server.stop()


TLS_HOSTNAME = "secure.example"


@pytest.fixture
def local_https_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LocalServer]:
    """An HTTPS server whose certificate is valid for ``TLS_HOSTNAME``."""
    server = LocalServer(tls_hostname=TLS_HOSTNAME, directory=tmp_path_factory.mktemp("tls"))
    try:
        yield server
    finally:
        server.stop()
