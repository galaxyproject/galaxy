"""File source plugins send their HTTP requests through ``galaxy.files.checked_http``.

A plugin that calls ``requests``, ``urllib``, ``aiohttp`` or ``httpx`` itself connects to whatever address its
configuration names, and the configuration of a user-defined file source is written by a user.
"""

import ast
from pathlib import Path

import galaxy.files.sources

# The calls that send a request, or create a client that does, by the module they come from.
REQUESTS_CALLS = {"delete", "get", "head", "options", "patch", "post", "put", "request", "session", "Session"}
DIRECT_HTTP_CALLS = {
    "requests": REQUESTS_CALLS,
    "galaxy.util.requests": REQUESTS_CALLS,
    "urllib.request": {"build_opener", "OpenerDirector", "urlopen", "urlretrieve"},
    "aiohttp": {"ClientSession", "request"},
}
# No call into these is expected in a plugin.
DIRECT_HTTP_MODULES = ("httpx", "http.client")

# plugin module -> call -> why the plugin may make it
PERMITTED = {
    "http.py": {
        "urllib.request.build_opener": "the opener is built from the Validating handlers of galaxy.files.uris,"
        " with the ftp handler that checked_urlopen leaves out",
    },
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


def _is_direct_http_call(call: str) -> bool:
    module, _, name = call.rpartition(".")
    if name in DIRECT_HTTP_CALLS.get(module, ()):
        return True
    return any(call.startswith(f"{http_module}.") for http_module in DIRECT_HTTP_MODULES)


def direct_http_calls(source: str) -> set[str]:
    tree = ast.parse(source)
    imported = _imported_names(tree)
    calls = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted_name(node.func)
        if not name:
            continue
        first, _, rest = name.partition(".")
        if first not in imported:
            continue
        call = f"{imported[first]}.{rest}" if rest else imported[first]
        if _is_direct_http_call(call):
            calls.add(call)
    return calls


def test_direct_http_calls_are_found():
    source = """
import urllib.request
from urllib.request import urlopen as open_url

import aiohttp
import httpx
import requests as r
from requests import Session as RequestsSession

from galaxy.util import requests


def fetch(url, session: RequestsSession):
    requests.get(url)
    r.post(url)
    RequestsSession()
    urllib.request.urlopen(url)
    open_url(url)
    aiohttp.ClientSession()
    httpx.Client()
    # These send nothing by themselves.
    aiohttp.ClientTimeout(total=1)
    urllib.request.Request(url)
    session.get(url)
"""
    assert direct_http_calls(source) == {
        "galaxy.util.requests.get",
        "requests.post",
        "requests.Session",
        "urllib.request.urlopen",
        "aiohttp.ClientSession",
        "httpx.Client",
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
