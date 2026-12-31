"""Common Crawl and IIIF list files with a size of 0 when they do not know it.

The fake filesystems return what ``commoncrawl-fsspec`` and ``iiif-fsspec`` return, since CI does not install them.
"""

import pytest

from galaxy.files.models import (
    FileSourcePluginsConfig,
    RemoteFile,
)
from galaxy.files.sources import (
    commoncrawl,
    iiif,
)

MANIFEST_URL = "https://iiif.example.org/manifest.json"


class FakeCommonCrawlFileSystem:
    """Lists every file as 0, as the crawl manifests have no sizes; ``info`` asks the server for each file."""

    def __init__(self, **kwargs):
        pass

    def ls(self, path, detail=True):
        return [
            {"name": f"{path}/{name}", "type": "file", "size": 0, "mtime": None}
            for name in ("known.warc.gz", "head_failed.warc.gz", "unreachable.warc.gz")
        ]

    def info(self, path):
        if path.endswith("known.warc.gz"):
            return {"name": path, "type": "file", "size": 2048, "mtime": 1700000000.0}
        if path.endswith("head_failed.warc.gz"):
            # commoncrawl-fsspec falls back to 0 when its HEAD request fails
            return {"name": path, "type": "file", "size": 0}
        raise ConnectionError("Common Crawl did not answer")


class FakeIIIFFileSystem:
    """Lists a canvas with neither a known size nor dimensions as 0."""

    def __init__(self, **kwargs):
        pass

    def ls(self, path, detail=True):
        return [
            {"name": f"{path}/sized.jpg", "type": "file", "size": 1200},
            {"name": f"{path}/unsized.jpg", "type": "file", "size": 0},
        ]


@pytest.fixture(autouse=True)
def fake_filesystems(monkeypatch):
    monkeypatch.setattr(commoncrawl, "CommonCrawlFileSystem", FakeCommonCrawlFileSystem)
    monkeypatch.setattr(commoncrawl.CommonCrawlFilesSource, "required_module", FakeCommonCrawlFileSystem)
    monkeypatch.setattr(iiif, "IIIFFileSystem", FakeIIIFFileSystem)
    monkeypatch.setattr(iiif.IIIFFilesSource, "required_module", FakeIIIFFileSystem)
    # the root of a source is the URL of its manifest, which is the address the source checks
    monkeypatch.setattr(iiif, "parse_path", lambda path: (path, None))


def _file_sizes(entries) -> dict[str, int | None]:
    assert all(isinstance(entry, RemoteFile) for entry in entries)
    return {entry.name: entry.size for entry in entries}


def test_common_crawl_files_whose_size_cannot_be_fetched_have_unknown_size():
    source = commoncrawl.CommonCrawlFilesSource(
        commoncrawl.CommonCrawlFileSourceTemplateConfiguration(
            id="commoncrawl", type="commoncrawl", file_sources_config=FileSourcePluginsConfig()
        )
    )

    entries, _ = source.list("/crawls/CC-MAIN-2024-10/segments/1/warc")

    assert _file_sizes(entries) == {
        "known.warc.gz": 2048,
        "head_failed.warc.gz": None,
        "unreachable.warc.gz": None,
    }


@pytest.mark.usefixtures("fake_public_dns")
def test_iiif_canvases_without_a_size_have_unknown_size():
    source = iiif.IIIFFilesSource(
        iiif.IIIFFileSourceTemplateConfiguration(
            id="iiif", type="iiif", manifest_url=MANIFEST_URL, file_sources_config=FileSourcePluginsConfig()
        )
    )

    entries, _ = source.list("/")

    assert _file_sizes(entries) == {"sized.jpg": 1200, "unsized.jpg": None}
