import ipaddress
import json
import os
import tempfile
from collections.abc import Callable
from datetime import (
    datetime,
    timezone,
)
from typing import Any

import pytest

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import (
    AnyRemoteEntry,
    FileSourcePluginsConfig,
    RemoteDirectory,
    RemoteFile,
)
from galaxy.files.sources.elabftw import (
    eLabFTWFileSourceTemplateConfiguration,
    eLabFTWFilesSource,
    MAX_ITEMS_PER_PAGE,
    remote_entry_sort_key,
)
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    Reply,
)
from galaxy.util.unittest_utils.mock_http_server import (
    MockHTTPRequestHandler,
    Route,
)
from ._util import (
    configured_file_sources,
    list_dir,
    write_from,
)

LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources, str], object]

EXPERIMENTS_PAGE = f"/api/v2/experiments?order=id&sort=asc&limit={MAX_ITEMS_PER_PAGE}&offset=0"

NEWEST_FILE = RemoteFile(
    name="z.txt",
    uri="elabftw://elabftw/experiments/1/1",
    path="/experiments/1/1",
    size=5,
    ctime=datetime(2025, 1, 15, tzinfo=timezone.utc),
)
LARGEST_FILE = RemoteFile(
    name="b.txt",
    uri="elabftw://elabftw/experiments/1/2",
    path="/experiments/1/2",
    size=10,
    ctime=datetime(2024, 1, 15, tzinfo=timezone.utc),
)
UNDATED_FILE = RemoteFile(name="a.txt", uri="elabftw://elabftw/experiments/1/3", path="/experiments/1/3", size=1)
EXPERIMENT = RemoteDirectory(name="m", uri="elabftw://elabftw/experiments/9", path="/experiments/9")
ENTRIES: list[AnyRemoteEntry] = [LARGEST_FILE, EXPERIMENT, UNDATED_FILE, NEWEST_FILE]


def _elabftw_file_source(endpoint: str) -> eLabFTWFilesSource:
    return eLabFTWFilesSource(
        eLabFTWFileSourceTemplateConfiguration(
            id="elabftw",
            type="elabftw",
            endpoint=endpoint,
            api_key="key",
            # the mock HTTP server listens on the loopback address
            file_sources_config=LOOPBACK_ALLOWED,
        )
    )


def _serve_json(monkeypatch: pytest.MonkeyPatch, path: str, content: Any) -> None:
    monkeypatch.setitem(
        MockHTTPRequestHandler.routes,
        path,
        Route(body=json.dumps(content).encode(), headers={"Content-Type": "application/json"}),
    )


def _serve_uploads(monkeypatch: pytest.MonkeyPatch, uploads: list[dict]) -> None:
    _serve_json(monkeypatch, "/api/v2/experiments/1", {"uploads": uploads})


def test_list_attachments(mock_http_server, monkeypatch, non_utc_local_time):
    _serve_uploads(monkeypatch, [{"id": 2, "real_name": "b.txt", "filesize": 10, "created_at": "2024-01-15 10:00:00"}])
    entries, count = _elabftw_file_source(mock_http_server.base_url).list("/experiments/1")
    assert count == 1
    (entry,) = entries
    assert isinstance(entry, RemoteFile)
    assert (entry.name, entry.path, entry.size, entry.ctime) == (
        "b.txt",
        "/experiments/1/2",
        10,
        datetime(2024, 1, 15, 10, tzinfo=timezone.utc),
    )


def test_list_entities(mock_http_server, monkeypatch):
    _serve_json(monkeypatch, EXPERIMENTS_PAGE, [{"id": 2, "title": "Second"}, {"id": 1, "title": "First"}])
    entries, count = _elabftw_file_source(mock_http_server.base_url).list("/experiments")
    assert count == 2
    assert all(isinstance(entry, RemoteDirectory) for entry in entries)
    assert [(entry.name, entry.path) for entry in entries] == [
        ("First", "/experiments/1"),
        ("Second", "/experiments/2"),
    ]


@pytest.mark.parametrize(
    "sort_by, expected",
    [
        (None, [NEWEST_FILE, LARGEST_FILE, UNDATED_FILE, EXPERIMENT]),
        ("uri", [NEWEST_FILE, LARGEST_FILE, UNDATED_FILE, EXPERIMENT]),
        ("name", [UNDATED_FILE, LARGEST_FILE, EXPERIMENT, NEWEST_FILE]),
        ("class", [EXPERIMENT, NEWEST_FILE, LARGEST_FILE, UNDATED_FILE]),
        ("size", [EXPERIMENT, UNDATED_FILE, NEWEST_FILE, LARGEST_FILE]),
        ("ctime", [UNDATED_FILE, EXPERIMENT, LARGEST_FILE, NEWEST_FILE]),
    ],
)
def test_remote_entry_sort_key(sort_by, expected):
    assert sorted(ENTRIES, key=lambda entry: remote_entry_sort_key(entry, sort_by)) == expected


@pytest.mark.parametrize(
    "sort_by, expected_names",
    [
        (None, ["c.txt", "a.txt", "b.txt"]),
        ("name", ["a.txt", "b.txt", "c.txt"]),
        ("size", ["b.txt", "c.txt", "a.txt"]),
        ("ctime", ["a.txt", "b.txt", "c.txt"]),
    ],
)
def test_list_sorts_attachments(mock_http_server, monkeypatch, sort_by, expected_names):
    _serve_uploads(
        monkeypatch,
        [
            {"id": 2, "real_name": "a.txt", "filesize": 10, "created_at": "2024-01-15 10:00:00"},
            {"id": 1, "real_name": "c.txt", "filesize": 5, "created_at": "2025-01-15 10:00:00"},
            {"id": 3, "real_name": "b.txt", "filesize": 1, "created_at": "2024-06-15 10:00:00"},
        ],
    )
    entries, _ = _elabftw_file_source(mock_http_server.base_url).list("/experiments/1", sort_by=sort_by)
    assert [entry.name for entry in entries] == expected_names


def test_list_entities_sorted_by_name_pages_by_id(mock_http_server, monkeypatch):
    _serve_json(monkeypatch, EXPERIMENTS_PAGE, [{"id": 1, "title": "Zeta"}, {"id": 2, "title": "Alpha"}])
    entries, _ = _elabftw_file_source(mock_http_server.base_url).list("/experiments", sort_by="name")
    assert [entry.name for entry in entries] == ["Alpha", "Zeta"]


def test_list_rejects_unknown_sort_by(mock_http_server):
    with pytest.raises(RequestParameterInvalidException):
        _elabftw_file_source(mock_http_server.base_url).list("/", sort_by="hashes")


def _file_sources(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> tuple[ConfiguredFileSources, str]:
    """Return file sources with an eLabFTW source for ``server`` at ``host``, and the root URI of that source."""
    conf = {
        "type": "elabftw",
        "id": "test_elabftw",
        "endpoint": server.url(host, path=""),
        "api_key": "test-key",
        "writable": True,
    }
    return configured_file_sources([conf], file_sources_config), f"elabftw://{host}:{server.port}"


def _list_entity_types(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, root, recursive=False)


def _list_experiments(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, f"{root}/experiments", recursive=False)


def _list_attachments(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, f"{root}/experiments/1", recursive=False)


def _list_recursively(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, root, recursive=True)


def _download(file_sources: ConfiguredFileSources, root: str):
    # The plugin removes the target of a download that fails, which a NamedTemporaryFile does not survive on
    # Python 3.10 and 3.11: it raises FileNotFoundError when it is closed.
    file_source_path = file_sources.get_file_source_path(f"{root}/experiments/1/7")
    with tempfile.TemporaryDirectory() as directory:
        target = os.path.join(directory, "download")
        file_source_path.file_source.realize_to(file_source_path.path, target)
        with open(target) as fh:
            return fh.read()


def _upload(file_sources: ConfiguredFileSources, root: str):
    return write_from(file_sources, f"{root}/experiments/1/a.txt", "content")


OPERATIONS = [_list_entity_types, _list_experiments, _list_attachments, _list_recursively, _download, _upload]


def _serve_experiment(server: LocalServer, host: str) -> None:
    """Make ``server`` answer like an eLabFTW instance at ``host`` with one experiment that has one attachment.

    The experiment is left out of the list of experiments, so a recursive listing ends with the entity types.
    """
    attachment = {"id": 7, "real_name": "a.txt", "filesize": 10, "created_at": "2026-01-01 00:00:00"}
    server.reply_json("/api/v2/info", {"elabftw_version": "5.0.0"})
    server.reply_json("/api/v2/experiments", [])
    server.reply_json("/api/v2/items", [])
    server.reply_json("/api/v2/experiments/1", {"uploads": [attachment]})
    server.replies["/api/v2/experiments/1/uploads"] = Reply(
        201, b"", {"Location": server.url(host, "/api/v2/experiments/1/uploads/8")}
    )


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, host)
    with pytest.raises(ConfigDoesNotAllowException):
        operation(*_file_sources(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_entity_types, "/api/v2/info"),
        (_list_experiments, "/api/v2/experiments"),
        (_list_attachments, "/api/v2/experiments/1"),
        (_list_recursively, "/api/v2/items"),
        (_download, "/api/v2/experiments/1/uploads/7"),
        (_upload, "/api/v2/experiments/1/uploads"),
    ],
)
@pytest.mark.parametrize("private_host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, private_host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "public.example")
    local_http_server.redirect(redirected_path, local_http_server.url(private_host))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(*_file_sources(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to(private_host)


@pytest.mark.usefixtures("public_address_served_locally")
def test_listing_refuses_redirect_named_in_uri_header(fake_dns: FakeDns, local_http_server: LocalServer):
    # aiohttp follows the URI header when a redirect has no Location
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    _serve_experiment(local_http_server, "public.example")
    local_http_server.replies["/api/v2/experiments"] = Reply(302, b"", {"URI": local_http_server.url(LOCAL_ADDRESS)})
    with pytest.raises(ConfigDoesNotAllowException):
        _list_experiments(*_file_sources(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to(LOCAL_ADDRESS)


@pytest.mark.usefixtures("public_address_served_locally")
def test_download_refuses_server_whose_address_changes(fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "changing.example")
    with pytest.raises(ConfigDoesNotAllowException):
        _download(*_file_sources(local_http_server, "changing.example"))
    assert not local_http_server.requests


def test_listing_connects_to_the_address_it_checked(
    fake_dns: FakeDns, local_http_server: LocalServer, public_address_served_locally: list[int]
):
    # A listing looks the host up once: it checks the answer and connects to it.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "changing.example")
    _list_entity_types(*_file_sources(local_http_server, "changing.example"))
    assert public_address_served_locally == [local_http_server.port]


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "internal.example")
    file_sources, root = _file_sources(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_entity_types(file_sources, root)] == ["Experiments", "Resources"]
    assert _download(file_sources, root) == LocalServer.BODY.decode()
    assert _upload(file_sources, root) == "/experiments/1/8"
