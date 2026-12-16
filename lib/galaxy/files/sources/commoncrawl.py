"""Common Crawl file source plugin using fsspec.

This plugin wraps the ``commoncrawl-fsspec`` library's
:class:`~commoncrawl_fsspec.filesystem.CommonCrawlFileSystem` to provide
read-only access to the `Common Crawl <https://commoncrawl.org/>`_ archive
through Galaxy's file source framework.

Users can browse crawl releases, navigate segments, and download individual
WARC, WET, or WAT files that can be imported into Galaxy histories.
"""

import logging
from typing import Any

from fsspec import AbstractFileSystem

from galaxy.files.models import (
    AnyRemoteEntry,
    FilesSourceRuntimeContext,
    RemoteFile,
    to_utc_datetime,
)
from galaxy.files.sources._fsspec import (
    CacheOptionsDictType,
    FsspecBaseFileSourceConfiguration,
    FsspecBaseFileSourceTemplateConfiguration,
    FsspecFilesSource,
)

try:
    from commoncrawl_fsspec import CommonCrawlFileSystem
except ImportError:
    CommonCrawlFileSystem = None  # type: ignore[assignment, misc, unused-ignore]


REQUIRED_PACKAGE = "commoncrawl-fsspec"
FS_PLUGIN_TYPE = "commoncrawl"

log = logging.getLogger(__name__)


class CommonCrawlFileSourceTemplateConfiguration(FsspecBaseFileSourceTemplateConfiguration):
    """Template configuration for the Common Crawl file source."""


class CommonCrawlFileSourceConfiguration(FsspecBaseFileSourceConfiguration):
    """Resolved configuration for the Common Crawl file source."""


class CommonCrawlFilesSource(
    FsspecFilesSource[CommonCrawlFileSourceTemplateConfiguration, CommonCrawlFileSourceConfiguration]
):
    """File source plugin for browsing Common Crawl data.

    The plugin is strictly read-only. It delegates to
    :class:`~commoncrawl_fsspec.filesystem.CommonCrawlFileSystem` for all
    filesystem operations (listing, file retrieval).
    """

    plugin_type = FS_PLUGIN_TYPE
    required_module = CommonCrawlFileSystem
    required_package = REQUIRED_PACKAGE

    template_config_class = CommonCrawlFileSourceTemplateConfiguration
    resolved_config_class = CommonCrawlFileSourceConfiguration

    def get_writable(self) -> bool:
        """Common Crawl is a public read-only dataset."""
        return False

    def _get_file_size(self, info: dict[str, Any]) -> Any:
        # commoncrawl-fsspec lists every file as 0 and falls back to 0 when it cannot fetch the size
        return info.get("size") or None

    def _enrich_entries(
        self,
        fs: AbstractFileSystem,
        entries: list[AnyRemoteEntry],
        config: CommonCrawlFileSourceConfiguration,
    ) -> None:
        """Fetch exact metadata for the visible page of file entries.

        Listing a manifest-backed directory returns entries without size or
        timestamps (computing them requires one HEAD request per file, which is
        too slow for a full listing). Since pagination is applied before this
        hook, we only pay for one HEAD request per entry on the current page.
        """
        for entry in entries:
            if not isinstance(entry, RemoteFile):
                continue
            try:
                info = fs.info(entry.path)
            except Exception:
                log.warning("Could not fetch metadata for '%s'", entry.path, exc_info=True)
                continue
            entry.size = self._get_file_size(info) or entry.size
            entry.ctime = to_utc_datetime(self._extract_timestamp(info))

    def _open_fs(
        self,
        context: FilesSourceRuntimeContext[CommonCrawlFileSourceConfiguration],
        cache_options: CacheOptionsDictType,
    ) -> AbstractFileSystem:
        if CommonCrawlFileSystem is None:
            raise self.required_package_exception

        return CommonCrawlFileSystem(**cache_options)


__all__ = ("CommonCrawlFilesSource",)
