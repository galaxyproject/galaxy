import ipaddress
import re
from collections.abc import Callable

import pytest
import responses

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    MessageException,
)
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import (
    EntryData,
    FileSourcePluginsConfig,
)
from galaxy.files.sources.dataverse import build_title_search_query
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    Reply,
)
from ._util import (
    configured_file_sources,
    list_dir,
    list_root,
    realize_to_temp_file,
    write_from,
)

MD5 = {"checksum": {"type": "MD5", "value": "887d4b7467d3c40c8b6176c57d568eac"}}
DATAVERSE_URL = "https://dataverse.example.org"
DATASET_PID = "doi:10.70122/FK2/ABCDEF"
ADD_FILE_URL = f"{DATAVERSE_URL}/api/v1/datasets/:persistentId/add?persistentId={DATASET_PID}"
FILE_SOURCES_CONF = [
    {
        "type": "dataverse",
        "id": "test_dataverse",
        "doc": "Test Dataverse",
        "url": DATAVERSE_URL,
        "token": "test-token",
        "writable": True,
    }
]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("", "*"),
        ("handwritten medieval", "title:(+handwritten* +medieval*)"),
        ("handwritten-text", "title:(+handwritten* +text*)"),
        ("title:foo OR (bar", "title:(+title* +foo* +OR* +bar*)"),
    ],
)
def test_build_title_search_query(query, expected):
    assert build_title_search_query(query) == expected


def test_converted_tabular_files_have_no_hash():
    file_sources = configured_file_sources([{"type": "dataverse", "id": "dv", "url": "https://dataverse.example.org"}])
    repository = file_sources.get_file_source_path("gxfiles://dv").file_source.repository
    files = repository._get_files_from_response(
        "doi:10.7910/DVN/25551",
        [
            {"dataFile": {"id": 1, "filename": "notes.pdf", "filesize": 3, **MD5}},
            {
                "dataFile": {
                    "id": 2,
                    "filename": "rev_lit.tab",
                    "filesize": 3,
                    "originalFileFormat": "application/x-spss-sav",
                    **MD5,
                }
            },
        ],
    )
    assert files[0].hashes[0].hash_value == MD5["checksum"]["value"]
    assert files[1].hashes is None


def _add_file_reply(*data_files: dict) -> dict:
    """The reply of Dataverse's add-file call, listing the files it stored."""
    return {"status": "OK", "data": {"files": [{"label": f["filename"], "dataFile": f} for f in data_files]}}


def _uploaded_filename(request) -> str:
    match = re.search(rb'filename="([^"]*)"', request.body)
    assert match, "the upload request has no file name"
    return match.group(1).decode()


@pytest.mark.parametrize(
    "filename, uploaded_as",
    [
        ("reads.fastq", "reads.fastq"),
        ("MFA Find OOVs on dataset 1 and 2: OOV Words.txt", "MFA Find OOVs on dataset 1 and 2_ OOV Words.txt"),
        ('a<b>c;d#e"f*g|h?i\\j.txt', "a_b_c_d_e_f_g_h_i_j.txt"),
    ],
)
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_replaces_characters_dataverse_refuses_in_file_names(filename, uploaded_as):
    upload = responses.post(ADD_FILE_URL, json=_add_file_reply({"id": 42, "filename": uploaded_as}))
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/{filename}", "content")

    assert _uploaded_filename(upload.calls[0].request) == uploaded_as


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_refused_by_dataverse_names_the_file():
    responses.post(ADD_FILE_URL, status=400, json={"status": "ERROR", "message": "Failed to add file to dataset."})
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    with pytest.raises(MessageException) as exc_info:
        write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/reads.fastq", "content")

    assert str(exc_info.value) == (
        f"Could not add file 'reads.fastq' to dataset {DATASET_PID}. "
        f"Request to {ADD_FILE_URL} failed with status code 400: Failed to add file to dataset."
    )


@pytest.mark.parametrize(
    "stored_file, written_uri",
    [
        ({"id": 42, "persistentId": f"{DATASET_PID}/NVM5RY"}, f"dataverse://test_dataverse/{DATASET_PID}/NVM5RY"),
        ({"id": 42, "persistentId": ""}, f"dataverse://test_dataverse/{DATASET_PID}/id:42"),
    ],
)
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_returns_the_uri_of_the_stored_file(stored_file, written_uri):
    # Dataverse can't find files by name, and renames a file whose name is taken.
    responses.post(ADD_FILE_URL, json=_add_file_reply({**stored_file, "filename": "history-1.tar.gz"}))
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    uri = write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/history.tar.gz", "content")

    assert uri == written_uri


@pytest.mark.parametrize("member_count", [1, 2])
@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_of_unpacked_zip_archive_returns_the_archive_uri(member_count):
    # Dataverse unpacks zip archives; reading the archive's name back downloads the whole dataset as a zip.
    members = [{"id": i, "persistentId": f"{DATASET_PID}/FILE{i}", "filename": f"{i}.txt"} for i in range(member_count)]
    responses.post(ADD_FILE_URL, json=_add_file_reply(*members))
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    uri = write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/history.rocrate.zip", "content")

    assert uri == f"dataverse://test_dataverse/{DATASET_PID}/history.rocrate.zip"


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_of_zip_archive_stored_as_is_returns_the_uri_of_the_stored_file():
    stored_archive = {"id": 42, "persistentId": f"{DATASET_PID}/NVM5RY", "filename": "history.rocrate.zip"}
    responses.post(ADD_FILE_URL, json=_add_file_reply(stored_archive))
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    uri = write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/history.rocrate.zip", "content")

    assert uri == f"dataverse://test_dataverse/{DATASET_PID}/NVM5RY"


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_upload_with_reply_listing_no_files_returns_the_target_uri():
    responses.post(ADD_FILE_URL, json={"status": "OK"})
    file_sources = configured_file_sources(FILE_SOURCES_CONF)

    uri = write_from(file_sources, f"dataverse://test_dataverse/{DATASET_PID}/history.tar.gz", "content")

    assert uri == f"dataverse://test_dataverse/{DATASET_PID}/history.tar.gz"


ROOT = "dataverse://test_dataverse"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources], object]


def _file_sources_at(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> ConfiguredFileSources:
    conf = {**FILE_SOURCES_CONF[0], "url": server.url(host, path="")}
    return configured_file_sources([conf], file_sources_config)


def _list_datasets(file_sources: ConfiguredFileSources):
    return list_root(file_sources, ROOT, recursive=False)


def _list_files(file_sources: ConfiguredFileSources):
    return list_dir(file_sources, f"{ROOT}/{DATASET_PID}", recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{ROOT}/{DATASET_PID}/id:42")


def _upload(file_sources: ConfiguredFileSources):
    return write_from(file_sources, f"{ROOT}/{DATASET_PID}/a.txt", "content")


def _create_dataset(file_sources: ConfiguredFileSources):
    return file_sources.get_file_source_path(ROOT).file_source.create_entry(EntryData(name="A dataset"))


OPERATIONS = [_list_datasets, _list_files, _download, _upload, _create_dataset]


def _serve_dataset(server: LocalServer) -> None:
    """Make ``server`` answer like a Dataverse instance with one dataset that has one file."""
    data_file = {"id": 42, "filename": "a.txt", "filesize": 10, "creationDate": "2026-01-01", "persistentId": ""}
    dataset = {"global_id": DATASET_PID, "name": "A dataset"}
    server.reply_json("/api/v1/search", {"data": {"total_count": 1, "items": [dataset]}})
    server.reply_json("/api/v1/datasets/:persistentId/versions/:latest/files", {"data": [{"dataFile": data_file}]})
    server.reply_json("/api/v1/datasets/:persistentId/add", _add_file_reply(data_file))
    server.reply_json("/api/v1/dataverses/:root", {"data": {"alias": "collection"}}, status=201)
    server.reply_json("/api/v1/dataverses/collection/datasets", {"data": {"persistentId": DATASET_PID}}, status=201)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server)
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_datasets, "/api/v1/search"),
        (_list_files, "/api/v1/datasets/:persistentId/versions/:latest/files"),
        (_download, "/api/v1/access/datafile/42"),
        (_upload, "/api/v1/datasets/:persistentId/add"),
        (_create_dataset, "/api/v1/dataverses/:root"),
    ],
)
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server)
    local_http_server.redirect(redirected_path, local_http_server.url("internal.example"))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to("internal.example")


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_datasets, "/api/v1/search"),
        (_download, "/api/v1/access/datafile/42"),
    ],
)
def test_sends_api_key_to_the_configured_host_only(
    operation: Operation, redirected_path: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("storage.example", [PUBLIC_ADDRESS])
    _serve_dataset(local_http_server)
    local_http_server.replies["/stored"] = local_http_server.replies.get(redirected_path, Reply())
    local_http_server.redirect(redirected_path, local_http_server.url("storage.example", "/stored"))
    operation(_file_sources_at(local_http_server, "public.example"))

    def api_keys(host: str) -> list[str | None]:
        return [
            {name.lower(): value for name, value in request.headers.items()}.get("x-dataverse-key")
            for request in local_http_server.requests_to(host)
        ]

    assert api_keys("public.example") == ["test-token"]
    assert api_keys("storage.example") == [None]


@pytest.mark.usefixtures("public_address_served_locally")
def test_refuses_server_whose_address_changes(fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_dataset(local_http_server)
    with pytest.raises(ConfigDoesNotAllowException):
        _list_datasets(_file_sources_at(local_http_server, "changing.example"))
    assert not local_http_server.requests


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server)
    file_sources = _file_sources_at(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_datasets(file_sources)] == ["A dataset"]
    assert [entry.name for entry in _list_files(file_sources)] == ["a.txt"]
    assert _download(file_sources) == LocalServer.BODY.decode()
    assert _upload(file_sources) == f"{ROOT}/{DATASET_PID}/id:42"
