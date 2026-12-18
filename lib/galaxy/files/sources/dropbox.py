try:
    from dropbox.exceptions import ApiError
    from dropbox.files import GetMetadataError
    from dropboxdrivefs import DropboxDriveFileSystem
except ImportError:
    DropboxDriveFileSystem = None


import errno
import os
import posixpath
import re
from typing import (
    Annotated,
)

from fsspec import AbstractFileSystem
from pydantic import (
    AliasChoices,
    Field,
)

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
)
from galaxy.files.models import (
    FilesSourceRuntimeContext,
    RemoteFileTimestamp,
)
from galaxy.util.config_templates import TemplateExpansion
from ._fsspec import (
    CacheOptionsDictType,
    FsspecBaseFileSourceConfiguration,
    FsspecBaseFileSourceTemplateConfiguration,
    FsspecFilesSource,
)

GalaxyDropboxDriveFileSystem: type[AbstractFileSystem] | None

if DropboxDriveFileSystem is not None:

    class _GalaxyDropboxDriveFileSystem(DropboxDriveFileSystem):  # type: ignore[misc]  # dropboxdrivefs is untyped
        def info(self, url, **kwargs):
            try:
                return super().info(url, **kwargs)
            except ApiError as e:
                # fsspec callers expect FileNotFoundError for a missing path.
                error = e.error
                if isinstance(error, GetMetadataError) and error.is_path() and error.get_path().is_not_found():
                    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), url) from e
                raise

    GalaxyDropboxDriveFileSystem = _GalaxyDropboxDriveFileSystem

else:
    GalaxyDropboxDriveFileSystem = None

AccessTokenField = Field(
    ...,
    title="Access Token",
    description="The access token for Dropbox. You can generate one from your Dropbox app settings.",
    validation_alias=AliasChoices("oauth2_access_token", "accessToken", "access_token"),
)


class DropboxFileSourceTemplateConfiguration(FsspecBaseFileSourceTemplateConfiguration):
    access_token: Annotated[str | TemplateExpansion, AccessTokenField]


class DropboxFilesSourceConfiguration(FsspecBaseFileSourceConfiguration):
    access_token: Annotated[str, AccessTokenField]


class DropboxFilesSource(FsspecFilesSource[DropboxFileSourceTemplateConfiguration, DropboxFilesSourceConfiguration]):
    plugin_type = "dropbox"
    required_module = GalaxyDropboxDriveFileSystem
    required_package = "dropboxdrivefs"

    template_config_class = DropboxFileSourceTemplateConfiguration
    resolved_config_class = DropboxFilesSourceConfiguration

    def _open_fs(
        self,
        context: FilesSourceRuntimeContext[DropboxFilesSourceConfiguration],
        _cache_options: CacheOptionsDictType,
    ):
        if not context.config.access_token:
            raise AuthenticationRequired(
                f"No Dropbox access token is set for {self.label}. Add one in your user preferences."
            )

        if GalaxyDropboxDriveFileSystem is None:
            raise self.required_package_exception

        try:
            return GalaxyDropboxDriveFileSystem(token=context.config.access_token)
        except Exception as e:
            if "OAuth2" in str(e):
                raise AuthenticationRequired(
                    f"Permission Denied. Reason: {e}. Please check your credentials in your preferences for {self.label}."
                )
            raise MessageException(f"Error connecting to Dropbox. Reason: {e}")

    def _to_filesystem_path(self, path: str, config: DropboxFilesSourceConfiguration) -> str:
        if path in ("", "/"):
            return ""
        # Dropbox refuses a path with an empty segment.
        return re.sub("/+", "/", f"/{path}")

    def _adapt_entry_path(self, filesystem_path: str, config: DropboxFilesSourceConfiguration) -> str:
        if not filesystem_path or filesystem_path == "/":
            return "/"
        return filesystem_path if filesystem_path.startswith("/") else f"/{filesystem_path}"

    def _extract_timestamp(self, info: dict) -> RemoteFileTimestamp:
        return info.get("server_modified") or info.get("client_modified") or super()._extract_timestamp(info)

    def _write_from(
        self,
        target_path: str,
        native_path: str,
        context: FilesSourceRuntimeContext[DropboxFilesSourceConfiguration],
    ):
        cache_options = self._get_cache_options(context.config)
        fs = self._open_fs(context, cache_options)
        target_path = self._to_filesystem_path(target_path, context.config)
        dirname = posixpath.dirname(target_path)
        if dirname and dirname != "/":
            self._ensure_directory(fs, dirname)
        fs.put_file(native_path, target_path)

    def _ensure_directory(self, fs, dirname: str):
        current = ""
        for part in dirname.strip("/").split("/"):
            current = f"{current}/{part}"
            if not self._is_directory(fs, current):
                fs.mkdir(current)

    def _is_directory(self, fs, path: str) -> bool:
        try:
            return fs.info(path).get("type") == "directory"
        except Exception:
            return False


__all__ = ("DropboxFilesSource",)
