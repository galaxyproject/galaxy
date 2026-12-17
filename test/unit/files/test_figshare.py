"""The figshare file source against a fake figshare API, and against figshare.com when asked to."""

import hashlib
import ipaddress
import os

import pytest
import responses
from responses import matchers

from galaxy.exceptions import (
    AuthenticationRequired,
    ConfigDoesNotAllowException,
    ItemAccessibilityException,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.files.plugins import FileSourcePluginsConfig
from galaxy.util.unittest_utils import skip_unless_environ
from ._util import (
    configured_file_sources,
    realize_to_temp_file,
)

API = "http://10.1.2.3/v2"
DOWNLOAD = "http://10.1.2.4/files/7"
STORAGE = "http://10.9.9.9/bucket/7/reads.fastq"
READS = {
    "id": 7,
    "name": "reads.fastq",
    "size": 3,
    "computed_md5": hashlib.md5(b"abc").hexdigest(),
    "download_url": DOWNLOAD,
}
NOTES = {"id": 8, "name": "notes.txt", "size": 3, "computed_md5": "", "download_url": DOWNLOAD}
ITEM = {
    "id": 42,
    "download_disabled": False,
    "files": [READS, NOTES, {"id": 9, "name": "elsewhere.bam", "is_link_only": True}],
    "folder_structure": {"7": "run 1/raw", "8": ""},
}


def _source(**kwd):
    allowlist = [ipaddress.ip_network("10.0.0.0/8")]
    conf = {"type": "figshare", "id": "figshare", "api_url": API, **kwd}
    return configured_file_sources([conf], FileSourcePluginsConfig(fetch_url_allowlist=allowlist))


def _file_source(**kwd):
    return _source(**kwd).get_file_source_path("gxfiles://figshare").file_source


def _fake_download():
    responses.get(DOWNLOAD, status=302, headers={"Location": STORAGE})
    # without this header, figshare's storage answers with gzipped bytes
    responses.get(STORAGE, body=b"abc", match=[matchers.header_matcher({"Accept-Encoding": "identity"})])


@responses.activate
def test_browse_items_down_their_folders_to_files():
    items = [{"id": 42, "title": "<p>RNA &amp;\n<i>reads</i></p>"}, {"id": "../x", "title": "bad"}]
    responses.get(
        f"{API}/articles",
        json=items,
        match=[matchers.query_param_matcher({"page": "3", "page_size": "2"})],
    )
    responses.get(f"{API}/articles/42", json=ITEM)
    responses.get(f"{API}/articles/43", json={"id": 43, "files": [{**NOTES, "size": None}]})
    file_source = _file_source()

    assert [(entry.name, entry.path) for entry in file_source.list("/")[0]] == [
        ("My items", "/mine"),
        ("Public items", "/public"),
    ]
    assert [entry.name for entry in file_source.list("/", query="public")[0]] == ["Public items"]
    entries, total = file_source.list("/public", limit=2, offset=4)
    assert [(entry.name, entry.path) for entry in entries] == [("RNA & reads", "/42")]
    # figshare gives no total, so a full page says there is more
    assert total == 7
    assert [(entry.name, entry.path) for entry in file_source.list("/42")[0]] == [
        ("run 1", "/42/folders/run 1"),
        ("notes.txt", "/42/files/8/notes.txt"),
    ]
    assert [entry.path for entry in file_source.list("/42/folders/run 1")[0]] == ["/42/folders/run 1/raw"]
    files = file_source.list("/42/folders/run 1/raw")[0]
    assert [(entry.name, entry.uri) for entry in files] == [
        ("reads.fastq", "gxfiles://figshare/42/files/7/reads.fastq")
    ]
    assert files[0].hashes[0].hash_value == hashlib.md5(b"abc").hexdigest()
    with pytest.raises(ObjectNotFound):
        file_source.list("/42/folders/run 2")
    # selecting a whole item or folder lists every file below it, unpaged
    assert [entry.path for entry in file_source.list("/42", recursive=True, limit=1)[0]] == [
        "/42/files/7/reads.fastq",
        "/42/files/8/notes.txt",
    ]
    assert [entry.name for entry in file_source.list("/42/folders/run 1", recursive=True)[0]] == ["reads.fastq"]
    assert file_source.to_dict()["supports"]["recursive"] is True
    assert file_source.list("/43")[0][0].size is None


@responses.activate
def test_search_posts_the_query_and_an_unparsable_one_is_an_invalid_request():
    responses.post(
        f"{API}/articles/search",
        json=[{"id": 42, "title": "Reads"}],
        match=[matchers.json_params_matcher({"search_for": "reads", "page": 1, "page_size": 10})],
    )
    entries, total = _file_source().list("/public", limit=10, offset=0, query=" reads ")
    assert ([entry.name for entry in entries], total) == (["Reads"], 1)
    responses.post(f"{API}/articles/search", status=400)
    with pytest.raises(RequestParameterInvalidException, match="could not search for"):
        _file_source().list("/public", limit=10, offset=0, query="title:(")


@responses.activate
def test_download_checks_the_bytes():
    responses.get(f"{API}/articles/42", json=ITEM)
    responses.get(f"{API}/articles/42/files/7", json=READS)
    _fake_download()
    # the name only names the dataset
    assert realize_to_temp_file(_source(), "gxfiles://figshare/42/files/7/..") == "abc"
    responses.replace(responses.GET, STORAGE, body=b"<html>")
    with pytest.raises(MessageException, match="does not match its size or MD5"):
        realize_to_temp_file(_source(), "gxfiles://figshare/42/files/7/reads.fastq")
    responses.replace(responses.GET, f"{API}/articles/42", json={**ITEM, "download_disabled": True})
    with pytest.raises(MessageException, match="does not allow downloads"):
        realize_to_temp_file(_source(), "gxfiles://figshare/42/files/7/reads.fastq")


@responses.activate
def test_a_file_left_out_of_the_latest_version_comes_from_an_older_one():
    responses.get(f"{API}/articles/42/files/8", status=404)
    responses.get(f"{API}/articles/42/files/9", status=404)
    responses.get(f"{API}/articles/42/versions", json=[{"version": 1}, {"version": 2}])
    # an older version with downloads disabled does not stop the search
    responses.get(f"{API}/articles/42/versions/2", json={**ITEM, "files": [READS], "download_disabled": True})
    responses.get(f"{API}/articles/42/versions/1", json=ITEM)
    responses.get(f"{API}/articles/42", json={**ITEM, "files": [READS]})
    _fake_download()
    assert realize_to_temp_file(_source(), "gxfiles://figshare/42/files/8/notes.txt") == "abc"
    with pytest.raises(ObjectNotFound, match="has no file 9"):
        realize_to_temp_file(_source(), "gxfiles://figshare/42/files/9/elsewhere.bam")


@responses.activate
def test_a_token_lists_own_v3_items_and_goes_only_to_the_api_and_its_downloader(fake_public_dns):
    api, download, storage = "https://api.figshare.test/v3", "https://ndownloader.figshare.test/files/7", STORAGE
    responses.get(f"{api}/account/items", json=[{"id": 42, "title": "Draft"}])
    responses.post(f"{api}/account/items/search", json=[])
    responses.get(f"{api}/account/items/42", json=ITEM)
    responses.get(f"{api}/account/items/42/files/7", json={**READS, "download_url": download})
    responses.get(download, status=302, headers={"Location": storage})
    responses.get(storage, body=b"abc")
    file_source = _file_source(api_url=f"{api}/ ", token=" secret\n")

    assert [entry.name for entry in file_source.list("/mine", limit=10, offset=0)[0]] == ["Draft"]
    assert file_source.list("/mine", limit=10, offset=0, query="x") == ([], 0)
    assert len(file_source.list("/42")[0]) == 2
    assert realize_to_temp_file(_source(api_url=api, token="secret"), "gxfiles://figshare/42/files/7/a") == "abc"
    auth = {str(call.request.url).split("?")[0]: call.request.headers.get("Authorization") for call in responses.calls}
    assert auth[f"{api}/account/items/42/files/7"] == auth[download] == "token secret"
    assert auth[storage] is None


@responses.activate
def test_a_token_falls_back_to_public_items_it_does_not_own(fake_public_dns):
    api = "https://api.figshare.test/v3"
    refused = {"status": 403, "json": {"code": "InsufficientPermissions"}}
    responses.get(f"{api}/account/items/42", **refused)
    responses.get(f"{api}/account/items/42/files/7", **refused)
    responses.get(f"{api}/items/42", json=ITEM)
    responses.get(f"{api}/items/42/files/7", json=READS)
    _fake_download()
    assert len(_file_source(api_url=api, token="secret").list("/42")[0]) == 2
    assert realize_to_temp_file(_source(api_url=api, token="secret"), "gxfiles://figshare/42/files/7/a") == "abc"


@responses.activate
def test_a_rejected_token_and_a_refused_item_are_told_apart(fake_public_dns):
    api = "https://api.figshare.test/v3"
    responses.get(f"{api}/account/items", status=403, json={"code": "OAuthInvalidToken"})
    with pytest.raises(AuthenticationRequired, match="did not accept the token"):
        _file_source(api_url=api, token="old").list("/mine", limit=10, offset=0)
    responses.get(f"{api}/items/42", status=403, json={"code": "InsufficientPermissions"})
    with pytest.raises(ItemAccessibilityException, match="may be private, or from an institutional portal"):
        _file_source(api_url=api).list("/42")
    # figshare still answers public endpoints for a dead token, so it must not hide behind them
    responses.get(f"{api}/account/items/42", status=403, json={"code": "OAuthInvalidToken"})
    responses.get(f"{api}/account/items/42/files/7", status=403, json={"code": "OAuthInvalidToken"})
    with pytest.raises(AuthenticationRequired, match="did not accept the token"):
        _file_source(api_url=api, token="old").list("/42")
    with pytest.raises(AuthenticationRequired, match="did not accept the token"):
        realize_to_temp_file(_source(api_url=api, token="old"), "gxfiles://figshare/42/files/7/a")


@responses.activate
def test_a_redirect_to_a_private_address_is_refused_before_it_is_requested():
    responses.get(f"{API}/articles/42", json=ITEM)
    responses.get(f"{API}/articles/42/files/7", json=READS)
    responses.get(DOWNLOAD, status=302, headers={"Location": "http://169.254.169.254/latest"})
    with pytest.raises(ConfigDoesNotAllowException):
        realize_to_temp_file(_source(), "gxfiles://figshare/42/files/7/reads.fastq")
    assert not any("169.254" in str(call.request.url) for call in responses.calls)


@responses.activate
def test_bad_paths_and_disabled_downloads_fail_with_a_reason():
    file_source = _file_source()
    for path in ("/x1", "/42/files", "/42/folders"):
        with pytest.raises(ObjectNotFound):
            file_source.list(path)
    for path in ("42/files/0/a", "42/versions/1/files/7/a", "42/files/7"):
        with pytest.raises(ObjectNotFound):
            realize_to_temp_file(_source(), f"gxfiles://figshare/{path}")
    for path in ("/", "/public"):
        with pytest.raises(RequestParameterInvalidException, match="every item at once"):
            file_source.list(path, recursive=True)
    with pytest.raises(AuthenticationRequired, match="My items needs a figshare personal token"):
        file_source.list("/mine")
    assert not responses.calls
    responses.get(f"{API}/articles/42", json={**ITEM, "download_disabled": True})
    with pytest.raises(MessageException, match="does not allow downloads"):
        file_source.list("/42")
    responses.replace(responses.GET, f"{API}/articles/42", status=403)
    with pytest.raises(ItemAccessibilityException, match=r"may be private\.$"):
        file_source.list("/42")
    responses.get(f"{API}/articles/42/files/9", json={"id": 9, "name": "elsewhere.bam", "is_link_only": True})
    with pytest.raises(MessageException, match="does not host"):
        realize_to_temp_file(_source(), "gxfiles://figshare/42/files/9/elsewhere.bam")
    with pytest.raises(MessageException, match="ending in /v2 or /v3"):
        _file_source(api_url="https://api.figshare.com").list("/42")


@skip_unless_environ("GALAXY_TEST_FIGSHARE")
def test_against_figshare_com():
    """Set GALAXY_TEST_FIGSHARE=1 to run, and GALAXY_TEST_FIGSHARE_TOKEN to also list My items."""
    token = os.environ.get("GALAXY_TEST_FIGSHARE_TOKEN")
    conf = {"type": "figshare", "id": "figshare", "api_url": "https://api.figshare.com/v3"}
    file_sources = configured_file_sources([{**conf, "token": token} if token else conf])
    file_source = file_sources.get_file_source_path("gxfiles://figshare").file_source
    # SIAT-HAR, a public item with a release folder
    assert [entry.name for entry in file_source.list("/33339423")[0]] == ["release"]
    assert any(
        entry.path == "/33339423" for entry in file_source.list("/public", limit=10, offset=0, query="SIAT-HAR")[0]
    )
    # the plugin checks the download against figshare's size and MD5
    csv = realize_to_temp_file(file_sources, "gxfiles://figshare/33339423/files/67854414/a.csv")
    assert csv.startswith("raw_label,canonical_label")
    if token:
        file_source.list("/mine", limit=10, offset=0)
