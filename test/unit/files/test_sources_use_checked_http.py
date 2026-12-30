"""File source plugins send their HTTP requests through ``galaxy.files.checked_http``.

A plugin that calls ``requests``, ``urllib``, ``aiohttp`` or ``httpx`` itself connects to whatever address its
configuration names, and the configuration of a user-defined file source is written by a user.
"""

import ast
from pathlib import Path

import galaxy.files.sources

# The names that send a request, or create a client that does, by the module they come from.
REQUEST_FUNCTIONS = {"delete", "get", "head", "options", "patch", "post", "put", "request"}
REQUESTS_NAMES = REQUEST_FUNCTIONS | {"session", "Session"}
DIRECT_HTTP_NAMES = {
    "requests": REQUESTS_NAMES,
    "requests.api": REQUESTS_NAMES,
    "requests.sessions": REQUESTS_NAMES,
    "galaxy.util.requests": REQUESTS_NAMES,
    "urllib.request": {"build_opener", "OpenerDirector", "urlopen", "urlretrieve"},
    "urllib3": {"HTTPConnectionPool", "HTTPSConnectionPool", "PoolManager", "ProxyManager", "request"},
    "http.client": {"HTTPConnection", "HTTPSConnection"},
    "aiohttp": {"ClientSession", "request"},
    "httpx": REQUEST_FUNCTIONS | {"AsyncClient", "Client", "stream"},
}

# plugin module -> name -> why the plugin may use it
NOT_CONVERTED_IN_26_2_BACKPORT = "added after 25.1; not converted when galaxy#25610 was backported to 26.2"
PERMITTED = {
    "http.py": {
        "urllib.request.build_opener": "the opener is built from the Validating handlers of galaxy.files.uris,"
        " with the ftp handler that checked_urlopen leaves out",
    },
    "util.py": {
        "galaxy.util.requests.get": "DRS lookups use a ValidatingSession; this is the identifiers.org registry and"
        f" signed S3 URLs of DRS access methods, {NOT_CONVERTED_IN_26_2_BACKPORT}",
    },
    "cbioportal.py": {"galaxy.util.requests.Session": NOT_CONVERTED_IN_26_2_BACKPORT},
    "ckan.py": {
        "galaxy.util.requests.get": NOT_CONVERTED_IN_26_2_BACKPORT,
        "galaxy.util.requests.post": NOT_CONVERTED_IN_26_2_BACKPORT,
    },
    "github_fsspec.py": {
        "galaxy.util.requests.get": NOT_CONVERTED_IN_26_2_BACKPORT,
        "galaxy.util.requests.put": NOT_CONVERTED_IN_26_2_BACKPORT,
    },
    "onedrive.py": {"galaxy.util.requests.request": NOT_CONVERTED_IN_26_2_BACKPORT},
}


def _imported_names(tree: ast.Module) -> dict[str, str]:
    """Map the names a module binds by importing to what they stand for, e.g. ``RequestsSession`` to ``requests.Session``."""
    names = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    names[alias.asname] = alias.name
                else:
                    top_level = alias.name.partition(".")[0]
                    names[top_level] = top_level
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _dotted_name(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


class _DirectHttpNames(ast.NodeVisitor):
    """Collect the uses of ``DIRECT_HTTP_NAMES``: calls, base classes and names passed on, but not type annotations."""

    def __init__(self, imported: dict[str, str]) -> None:
        self.imported = imported
        self.found: set[str] = set()

    def _record(self, node: ast.expr) -> bool:
        name = _dotted_name(node)
        if not name:
            return False
        first, _, rest = name.partition(".")
        if first in self.imported:
            used = f"{self.imported[first]}.{rest}" if rest else self.imported[first]
            module, _, attribute = used.rpartition(".")
            if attribute in DIRECT_HTTP_NAMES.get(module, ()):
                self.found.add(used)
        return True

    def visit_Name(self, node: ast.Name) -> None:
        self._record(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not self._record(node):
            self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        pass

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value:
            self.visit(node.value)

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for child in [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults, *node.body]:
            if child:
                self.visit(child)

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function


def direct_http_calls(source: str) -> set[str]:
    tree = ast.parse(source)
    visitor = _DirectHttpNames(_imported_names(tree))
    visitor.visit(tree)
    return visitor.found


def test_direct_http_calls_are_found():
    source = """
import urllib.request
from urllib.request import urlopen as open_url

import aiohttp
import http.client
import httpx
import requests as r
import urllib3
from requests import Session as RequestsSession
from requests.sessions import Session as SessionsSession

from galaxy.util import requests


class Client(SessionsSession):
    pass


def fetch(url, executor, session: RequestsSession, pool: urllib3.PoolManager) -> aiohttp.ClientSession:
    requests.get(url)
    RequestsSession()
    urllib.request.urlopen(url)
    open_url(url)
    aiohttp.ClientSession()
    httpx.Client()
    http.client.HTTPSConnection(url)
    executor.submit(r.post, url)
    # These send nothing by themselves.
    aiohttp.ClientTimeout(total=1)
    urllib.request.Request(url)
    httpx.Timeout(10)
    http.client.responses.get(404)
    session.get(url)
    checked: RequestsSession = session
"""
    assert direct_http_calls(source) == {
        "galaxy.util.requests.get",
        "requests.Session",
        "urllib.request.urlopen",
        "aiohttp.ClientSession",
        "httpx.Client",
        "http.client.HTTPSConnection",
        "requests.post",
        "requests.sessions.Session",
    }


def test_file_source_plugins_make_no_direct_http_calls():
    found = {}
    for path in sorted(Path(galaxy.files.sources.__path__[0]).glob("*.py")):
        if calls := direct_http_calls(path.read_text()):
            found[path.name] = calls
    permitted = {module: set(calls) for module, calls in PERMITTED.items()}
    assert found == permitted, (
        "File source plugins send HTTP requests through galaxy.files.checked_http. A call that is fine as it is"
        " gets an entry in PERMITTED with the reason; an entry there that matches no call is removed."
    )
