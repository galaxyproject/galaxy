from typing import Any

from fsspec.implementations.memory import MemoryFileSystem

from galaxy.files.models import (
    FileSourcePluginsConfig,
    RemoteFile,
)
from galaxy.files.sources._fsspec import FsspecBaseFileSourceTemplateConfiguration
from galaxy.files.sources.memory import MemoryFilesSource

ROOT = "/fsspec_file_sizes"
MISSING = object()
# the size each file's listing entry reports, as some fsspec filesystems omit it or report None
REPORTED_SIZES: dict[str, Any] = {
    "missing.txt": MISSING,
    "none.txt": None,
    "empty.txt": 0,
    "known.txt": 2048,
}


class ReportedSizesFileSystem(MemoryFileSystem):  # type: ignore[misc]
    def ls(self, path, detail=True, **kwargs):
        entries = super().ls(path, detail=detail, **kwargs)
        for entry in entries:
            reported = REPORTED_SIZES[entry["name"].rsplit("/", 1)[-1]]
            if reported is MISSING:
                del entry["size"]
            else:
                entry["size"] = reported
        return entries


class ReportedSizesFilesSource(MemoryFilesSource):
    required_module = ReportedSizesFileSystem

    def _open_fs(self, context, cache_options):
        return ReportedSizesFileSystem(**cache_options)


def test_fsspec_listing_reports_unknown_sizes_as_none():
    fs = ReportedSizesFileSystem()
    for name in REPORTED_SIZES:
        fs.pipe(f"{ROOT}/{name}", b"")
    source = ReportedSizesFilesSource(
        FsspecBaseFileSourceTemplateConfiguration(
            id="sizes", type="memory", file_sources_config=FileSourcePluginsConfig()
        )
    )
    try:
        entries, _ = source.list(ROOT)
    finally:
        fs.rm(ROOT, recursive=True)

    assert all(isinstance(entry, RemoteFile) for entry in entries)
    assert {entry.name: entry.size for entry in entries if isinstance(entry, RemoteFile)} == {
        "missing.txt": None,
        "none.txt": None,
        "empty.txt": 0,
        "known.txt": 2048,
    }
