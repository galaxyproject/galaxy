"""A local HTTP server that serves test fixtures in place of external dependencies.

Replaces httpstat.us, usegalaxy.org, and raw.githubusercontent.com URLs
with a local server. Supports configurable status codes, file serving,
HEAD requests, range requests, and response delays.

When targeting a remote Galaxy server (GALAXY_TEST_EXTERNAL), falls back to
the real external URLs with automatic skip-if-down behavior.
"""

import functools
import json
import os
import re
import threading
import time
from collections.abc import (
    Generator,
    Iterator,
)
from contextlib import contextmanager
from dataclasses import (
    dataclass,
    field,
)
from email.message import Message
from http.server import (
    BaseHTTPRequestHandler,
    HTTPServer,
    SimpleHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from galaxy.util import galaxy_directory
from galaxy.util.unittest_utils import is_site_up


@dataclass
class ResponseGate:
    """Holds back the responses of the routes registered with it until the test releases it.

    Lets a test act while Galaxy is still waiting for a download, instead of guessing how long that takes.
    """

    # Set once a request for a gated route arrives.
    requested: threading.Event = field(default_factory=threading.Event)
    released: threading.Event = field(default_factory=threading.Event)
    # Respond anyway after this many seconds, so a test that never releases the gate cannot hang the server.
    timeout: float = 120.0


@dataclass
class Route:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    sleep_ms: int = 0
    gate: ResponseGate | None = None
    method: str = "GET"
    support_head: bool = False
    support_ranges: bool = False


class TestHTTPRequestHandler(BaseHTTPRequestHandler):
    routes: dict[str, Route] = {}

    def _handle_request(self) -> None:
        route = self.routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"Not Found")
            return

        is_head = self.command == "HEAD"
        if is_head and not route.support_head:
            self.send_response(405)
            self.end_headers()
            return
        if not is_head and route.method != self.command:
            self.send_response(405)
            self.end_headers()
            return

        if route.gate is not None:
            route.gate.requested.set()
            route.gate.released.wait(route.gate.timeout)
        if route.sleep_ms > 0:
            time.sleep(route.sleep_ms / 1000.0)

        body = route.body

        # Handle range requests
        range_header = self.headers.get("Range")
        if range_header and route.support_ranges:
            match = re.match(r"bytes=(\d+)-(\d*)", range_header)
            if match:
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else len(body) - 1
                total = len(body)
                body = body[start : end + 1]
                self.send_response(206)
                for key, value in route.headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                if not is_head:
                    self.wfile.write(body)
                return

        self.send_response(route.status)
        for key, value in route.headers.items():
            self.send_header(key, value)
        if route.support_ranges:
            self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not is_head:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._handle_request()

    def do_HEAD(self) -> None:
        self._handle_request()

    def do_POST(self) -> None:
        self._handle_request()

    def log_message(self, format: str, *args: Any) -> None:
        pass


class TestHttpServer:
    """A local HTTP server with a per-test URL factory.

    When running locally, registers routes on the local server and returns local URLs.
    When targeting a remote Galaxy (GALAXY_TEST_EXTERNAL), returns the remote URL
    and skips the test if the remote site is down.
    """

    def __init__(
        self,
        base_url: str | None,
        handler_class: type[TestHTTPRequestHandler] | None,
        is_remote: bool,
    ):
        self.base_url = base_url
        self._handler_class = handler_class
        self.is_remote = is_remote
        self._counter = 0

    def get_url(
        self,
        *,
        remote_url: str,
        status: int = 200,
        body: str | bytes = "",
        file_path: str | None = None,
        content_type: str = "application/octet-stream",
        sleep_ms: int = 0,
        gate: ResponseGate | None = None,
        response_headers: dict[str, str] | None = None,
        request_method: str = "GET",
        support_head: bool = False,
        support_ranges: bool = False,
        redirect_to_self: bool = False,
    ) -> str:
        """Register an endpoint and return its URL, or return remote_url with skip-if-down.

        Args:
            remote_url: The real URL to use when targeting a remote Galaxy server.
            status: HTTP status code to return.
            body: Response body (string or bytes). Ignored if file_path is set.
            file_path: Path to a file whose contents will be served as the response body.
            content_type: Content-Type header value.
            sleep_ms: Delay in milliseconds before responding.
            gate: Hold back the response until the gate is released. Not supported for a remote Galaxy server.
            response_headers: Additional response headers.
            request_method: HTTP method to match (GET, POST, etc.).
            support_head: Whether to also respond to HEAD requests.
            support_ranges: Whether to support Range request headers (HTTP 206).
            redirect_to_self: Whether to add a Location header pointing to this route's own URL.
        """
        if self.is_remote:
            if gate is not None:
                pytest.skip("Holding back responses needs the local test HTTP server")
            if not is_site_up(remote_url):
                pytest.skip(f"Remote site {remote_url} is down")
            return remote_url

        assert self._handler_class is not None
        self._counter += 1
        # Include filename in path so tools can sniff file extensions from the URL
        if file_path is not None:
            filename = os.path.basename(file_path)
        else:
            filename = os.path.basename(urlparse(remote_url).path)
        path = f"/served/{self._counter}/{filename}" if filename else f"/served/{self._counter}"

        if file_path is not None:
            file_path_obj = Path(file_path)
            if not file_path_obj.is_absolute():
                # Resolve relative paths from the Galaxy project root
                file_path_obj = Path(galaxy_directory()) / file_path_obj
            encoded_body = file_path_obj.read_bytes()
        elif isinstance(body, str):
            encoded_body = body.encode()
        else:
            encoded_body = body

        headers = {"Content-Type": content_type}
        if response_headers:
            headers.update(response_headers)
        self._handler_class.routes[path] = Route(
            status=status,
            body=encoded_body,
            headers=headers,
            sleep_ms=sleep_ms,
            gate=gate,
            method=request_method,
            support_head=support_head,
            support_ranges=support_ranges,
        )
        url = f"{self.base_url}{path}"
        if redirect_to_self:
            headers["Location"] = url
        return url


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: Message
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)


class RecordingHTTPRequestHandler(TestHTTPRequestHandler):
    requests: list[RecordedRequest] = []

    def _handle_request(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.requests.append(RecordedRequest(self.command, self.path, self.headers, body))
        super()._handle_request()


class RecordingHttpServer:
    """A local HTTP server with routes at fixed paths that records every request it receives.

    For tests that point Galaxy's configuration at the server before Galaxy starts, then
    assert on what Galaxy sent. Each instance has its own routes and request log.
    """

    def __init__(self) -> None:
        class Handler(RecordingHTTPRequestHandler):
            routes: dict[str, Route] = {}
            requests: list[RecordedRequest] = []

        self._handler_class = Handler
        self._server: HTTPServer | None = None
        self.base_url: str | None = None

    def start(self) -> None:
        self._server, self.base_url = start_test_http_server(handler_class=self._handler_class)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def url_for(self, path: str) -> str:
        assert self.base_url is not None, "server not started"
        return f"{self.base_url}{path}"

    def add_route(
        self,
        path: str,
        *,
        body: str | bytes = "",
        status: int = 200,
        content_type: str = "application/octet-stream",
        request_method: str = "GET",
        response_headers: dict[str, str] | None = None,
    ) -> None:
        encoded_body = body.encode() if isinstance(body, str) else body
        headers = {"Content-Type": content_type, **(response_headers or {})}
        self._handler_class.routes[path] = Route(
            status=status, body=encoded_body, headers=headers, method=request_method
        )

    def add_json_route(self, path: str, data: Any, *, status: int = 200, request_method: str = "GET") -> None:
        self.add_route(
            path, body=json.dumps(data), status=status, content_type="application/json", request_method=request_method
        )

    def clear(self) -> None:
        self._handler_class.routes.clear()
        self._handler_class.requests.clear()

    @property
    def requests(self) -> list[RecordedRequest]:
        return self._handler_class.requests


def start_test_http_server(
    host: str = "127.0.0.1",
    port: int = 0,
    handler_class: type[TestHTTPRequestHandler] = TestHTTPRequestHandler,
) -> tuple[HTTPServer, str]:
    """Start the test HTTP server in a daemon thread.

    Args:
        host: Address to bind to. Defaults to 127.0.0.1.
        port: Port to bind to. 0 means OS-assigned.
        handler_class: Request handler; subclasses carry their own routes.

    Returns:
        Tuple of (server, base_url).
    """
    server = HTTPServer((host, port), handler_class)
    actual_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://{host}:{actual_port}"


class QuietDirectoryRequestHandler(SimpleHTTPRequestHandler):
    """Serve the files of a directory without logging every request."""

    def log_message(self, format: str, *args: Any) -> None:
        pass


class _BacklogThreadingHTTPServer(ThreadingHTTPServer):
    # The default backlog of 5 refuses connections when many clients connect at once (seen on macOS).
    request_queue_size = 128


@contextmanager
def serve_directory(
    directory: str | os.PathLike[str], handler_class: type[SimpleHTTPRequestHandler] = QuietDirectoryRequestHandler
) -> Iterator[str]:
    """Serve ``directory`` like a static web server on the loopback interface; yield its base URL.

    Unlike the route based test server, this serves nested paths and handles requests concurrently.
    """
    server = _BacklogThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler_class, directory=str(directory)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="session")
def test_http_server() -> Generator[TestHttpServer, None, None]:
    """Session-scoped test HTTP server, re-exported by the conftest of every suite that needs it."""
    if os.environ.get("GALAXY_TEST_EXTERNAL"):
        yield TestHttpServer(base_url=None, handler_class=None, is_remote=True)
    else:
        server, base_url = start_test_http_server()
        try:
            yield TestHttpServer(base_url=base_url, handler_class=TestHTTPRequestHandler, is_remote=False)
        finally:
            server.shutdown()
