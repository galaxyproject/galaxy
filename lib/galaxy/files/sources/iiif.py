import os
from typing import Any

from fsspec import AbstractFileSystem

from galaxy.exceptions import MessageException
from galaxy.files.checked_http import check_server_address
from galaxy.files.models import (
    AnyRemoteEntry,
    FilesSourceRuntimeContext,
    RemoteDirectory,
    RemoteFile,
)
from galaxy.files.sources._defaults import DEFAULT_SCHEME
from galaxy.files.sources._fsspec import (
    CacheOptionsDictType,
    FsspecBaseFileSourceConfiguration,
    FsspecBaseFileSourceTemplateConfiguration,
    FsspecFilesSource,
)
from galaxy.util.config_templates import TemplateExpansion

try:
    from iiif_fsspec import IIIFFileSystem
    from iiif_fsspec.path import parse_path
except ImportError:
    IIIFFileSystem = None
    parse_path = None


class IIIFFileSourceTemplateConfiguration(FsspecBaseFileSourceTemplateConfiguration):
    manifest_url: str | TemplateExpansion


class IIIFFileSourceConfiguration(FsspecBaseFileSourceConfiguration):
    manifest_url: str


class IIIFFilesSource(FsspecFilesSource[IIIFFileSourceTemplateConfiguration, IIIFFileSourceConfiguration]):
    plugin_type = "iiif"
    required_module = IIIFFileSystem
    required_package = "iiif-fsspec"

    template_config_class = IIIFFileSourceTemplateConfiguration
    resolved_config_class = IIIFFileSourceConfiguration

    def _open_fs(
        self,
        _context: FilesSourceRuntimeContext[IIIFFileSourceConfiguration],
        cache_options: CacheOptionsDictType,
    ) -> AbstractFileSystem:
        if IIIFFileSystem is None:
            raise self.required_package_exception

        return IIIFFileSystem(**cache_options)

    def _to_filesystem_path(self, path: str, config: IIIFFileSourceConfiguration) -> str:
        if path in ("", "/"):
            filesystem_path = self._normalize_manifest_url(config.manifest_url)
        else:
            filesystem_path = path.lstrip("/")
        self._check_resource_address(filesystem_path)
        return filesystem_path

    def _check_resource_address(self, filesystem_path: str) -> None:
        """Refuse a path whose manifest or collection is on a host the allowlist does not permit.

        A path below the root carries the URL of its manifest or collection, so whoever names the path
        chooses the server. The filesystem requests the URL that ``parse_path`` returns. Its own HTTP
        client resolves the host again when it connects, and the image and member URLs that a manifest
        names, and the redirects of all requests, are not checked.
        """
        if parse_path is None:
            raise self.required_package_exception
        resource_url = parse_path(filesystem_path)[0]
        if resource_url:
            check_server_address(resource_url, self._file_sources_config.fetch_url_allowlist)

    def _info_to_entry(self, info: dict, config: IIIFFileSourceConfiguration) -> AnyRemoteEntry:
        filesystem_path = info["name"]
        entry_path = filesystem_path
        entry_name = self._entry_name_from_info(info, filesystem_path)
        uri = self.uri_from_path(entry_path)

        if info.get("type") == "directory":
            return RemoteDirectory(name=entry_name, uri=uri, path=entry_path)

        ctime = self._extract_timestamp(info)
        hashes = self._get_file_hashes(info)
        return RemoteFile(
            name=entry_name, size=self._get_file_size(info), ctime=ctime, uri=uri, path=entry_path, hashes=hashes
        )

    def _get_file_size(self, info: dict) -> Any:
        # iiif-fsspec lists a canvas with neither a known size nor dimensions to estimate it from as 0
        return info.get("size") or None

    def _entry_name_from_info(self, info: dict, filesystem_path: str) -> str:
        iiif_label = info.get("iiif_label")
        if isinstance(iiif_label, str) and iiif_label:
            return iiif_label
        return os.path.basename(filesystem_path.rstrip("/"))

    @staticmethod
    def _normalize_manifest_url(manifest_url: str) -> str:
        return manifest_url.rstrip("/")

    def _write_from(
        self,
        _target_path: str,
        _native_path: str,
        _context: FilesSourceRuntimeContext[IIIFFileSourceConfiguration],
    ):
        raise MessageException("IIIF file sources are read-only and do not support exporting files.")

    def get_scheme(self) -> str:
        return self.scheme if self.scheme and self.scheme != DEFAULT_SCHEME else "iiif"


__all__ = ("IIIFFilesSource",)
