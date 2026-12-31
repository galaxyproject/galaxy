import ipaddress
from collections.abc import Callable

import pytest

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import (
    EntryData,
    FileSourcePluginsConfig,
)
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
)
from ._util import (
    configured_file_sources,
    list_dir,
    list_root,
    realize_to_temp_file,
    write_from,
)

ROOT = "invenio://test_invenio"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

# A record without a draft: the files of a record that has one are listed from the draft.
PUBLISHED_RECORD = "2"

Operation = Callable[[ConfiguredFileSources], object]


def _file_sources(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> ConfiguredFileSources:
    conf = {
        "type": "inveniordm",
        "id": "test_invenio",
        "url": server.url(host, path=""),
        "token": "test-token",
        "writable": True,
    }
    return configured_file_sources([conf], file_sources_config)


def _list_records(file_sources: ConfiguredFileSources):
    return list_root(file_sources, ROOT, recursive=False)


def _list_files(file_sources: ConfiguredFileSources):
    return list_dir(file_sources, f"{ROOT}/{PUBLISHED_RECORD}", recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{ROOT}/1/a.txt")


def _upload(file_sources: ConfiguredFileSources):
    return write_from(file_sources, f"{ROOT}/1/a.txt", "content")


def _create_record(file_sources: ConfiguredFileSources):
    return file_sources.get_file_source_path(ROOT).file_source.create_entry(EntryData(name="A record"))


OPERATIONS = [_list_records, _list_files, _download, _upload, _create_record]


def _serve_record(server: LocalServer, host: str) -> None:
    """Make ``server`` answer like an InvenioRDM instance at ``host`` with one record that has one file.

    The record is served a second time as ``PUBLISHED_RECORD``, without a draft.
    """
    record = {"id": "1", "title": "A record", "metadata": {}, "links": {"self_html": server.url(host, "/records/1")}}
    upload_links = {
        "content": server.url(host, "/api/records/1/draft/files/a.txt/content"),
        "commit": server.url(host, "/api/records/1/draft/files/a.txt/commit"),
    }
    files = {
        "enabled": True,
        "entries": [
            {"key": "a.txt", "status": "completed", "size": 10, "created": "2026-01-01T00:00:00", "links": upload_links}
        ],
    }
    draft = {**record, "links": {"files": server.url(host, "/api/records/1/draft/files")}}
    server.reply_json("/api/records", {"hits": {"total": 1, "hits": [record]}})
    # where the records of a user with a token are listed
    server.reply_json("/api/user/records", {"hits": {"total": 1, "hits": [record]}})
    server.reply_json(f"/api/records/{PUBLISHED_RECORD}/files", files)
    server.reply_json(f"/api/records/{PUBLISHED_RECORD}/draft", {}, status=404)
    server.reply_json("/api/records/1", record)
    server.reply_json("/api/records/1/files", files)
    server.reply_json("/api/records/1/draft", draft)
    server.reply_json("/api/records/1/draft/files", files, status=201)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_record(local_http_server, host)
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_records, "/api/user/records"),
        (_list_files, f"/api/records/{PUBLISHED_RECORD}/files"),
        (_download, "/records/1/files/a.txt"),
        (_upload, "/api/records/1/draft"),
        (_create_record, "/api/records"),
    ],
)
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_record(local_http_server, "public.example")
    local_http_server.redirect(redirected_path, local_http_server.url("internal.example"))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to("internal.example")


@pytest.mark.usefixtures("public_address_served_locally")
def test_refuses_upload_link_to_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_record(local_http_server, "public.example")
    local_http_server.reply_json(
        "/api/records/1/draft", {"links": {"files": local_http_server.url("internal.example")}}
    )
    with pytest.raises(ConfigDoesNotAllowException):
        _upload(_file_sources(local_http_server, "public.example"))
    assert not local_http_server.requests_to("internal.example")


@pytest.mark.usefixtures("public_address_served_locally")
def test_refuses_server_whose_address_changes(fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_record(local_http_server, "changing.example")
    with pytest.raises(ConfigDoesNotAllowException):
        _list_records(_file_sources(local_http_server, "changing.example"))
    assert not local_http_server.requests


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_record(local_http_server, "internal.example")
    file_sources = _file_sources(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_records(file_sources)] == ["A record"]
    assert [entry.name for entry in _list_files(file_sources)] == ["a.txt"]
    assert _download(file_sources) == LocalServer.BODY.decode()
    _upload(file_sources)
    uploads = [request.path for request in local_http_server.requests if request.method in ("POST", "PUT")]
    assert uploads == [
        "/api/records/1/draft/files",
        "/api/records/1/draft/files/a.txt/content",
        "/api/records/1/draft/files/a.txt/commit",
    ]
