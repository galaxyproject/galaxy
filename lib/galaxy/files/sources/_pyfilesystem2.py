import abc
import functools
import logging
import os
from typing import (
    ClassVar,
)

import fs
import fs.errors
from fs.base import FS

from galaxy.exceptions import (
    AuthenticationRequired,
    MessageException,
)
from galaxy.files.models import (
    AnyRemoteEntry,
    FilesSourceRuntimeContext,
    RemoteDirectory,
    RemoteFile,
    TResolvedConfig,
    TTemplateConfig,
)
from . import (
    BaseFilesSource,
    DEFAULT_PAGE_LIMIT,
)

log = logging.getLogger(__name__)

PACKAGE_MESSAGE = "FilesSource plugin is missing required Python PyFilesystem2 plugin package [%s]"


class PyFilesystem2FilesSource(BaseFilesSource[TTemplateConfig, TResolvedConfig]):
    required_module: ClassVar[type[FS] | None]
    required_package: ClassVar[str]
    supports_pagination = True
    supports_search = True
    allow_key_error_on_empty_directories = False  # work around a bug in webdav

    def __init__(self, template_config: TTemplateConfig):
        if self.required_module is None:
            raise self.required_package_exception
        super().__init__(template_config)

    @property
    def required_package_exception(self) -> Exception:
        return Exception(PACKAGE_MESSAGE % self.required_package)

    @abc.abstractmethod
    def _open_fs(self, context: FilesSourceRuntimeContext[TResolvedConfig]) -> FS:
        """Subclasses must instantiate a PyFilesystem2 handle for this file system.

        All the required properties should be already set in the config.
        """

    def _list(
        self,
        context: FilesSourceRuntimeContext[TResolvedConfig],
        path="/",
        recursive=False,
        write_intent: bool = False,
        limit: int | None = None,
        offset: int | None = None,
        query: str | None = None,
        sort_by: str | None = None,
    ) -> tuple[list[AnyRemoteEntry], int]:
        """Return dictionary of 'Directory's and 'File's."""
        try:
            with self._open_fs(context) as h:
                if recursive:
                    recursive_result: list[AnyRemoteEntry] = []
                    try:
                        for p, dirs, files in h.walk(path, namespaces=["details"]):
                            to_dict = functools.partial(self._resource_info_to_dict, p)
                            recursive_result.extend(map(to_dict, dirs))
                            recursive_result.extend(map(to_dict, files))
                    except KeyError:
                        if not self.allow_key_error_on_empty_directories:
                            raise
                    return recursive_result, len(recursive_result)
                else:
                    page = self._to_page(limit, offset)
                    filter = self._query_to_filter(query)
                    count = self._get_total_matches_count(h, path, filter)
                    result = h.filterdir(path, namespaces=["details"], page=page, files=filter, dirs=filter)
                    to_dict = functools.partial(self._resource_info_to_dict, path)
                    return list(map(to_dict, result)), count
        except fs.errors.PermissionDenied as e:
            raise AuthenticationRequired(
                f"Permission Denied. Reason: {e}. Please check your credentials in your preferences for {self.label}."
            )
        except fs.errors.FSError as e:
            raise MessageException(f"Problem listing file source path {path}. Reason: {e}") from e

    def _get_total_matches_count(self, fs: FS, path: str, filter: list[str] | None = None) -> int:
        return sum(1 for _ in fs.filterdir(path, namespaces=["basic"], files=filter, dirs=filter))

    def _to_page(self, limit: int | None = None, offset: int | None = None) -> tuple[int, int] | None:
        if limit is None and offset is None:
            return None
        limit = limit or DEFAULT_PAGE_LIMIT
        start = offset or 0
        end = start + limit
        return (start, end)

    def _query_to_filter(self, query: str | None) -> list[str] | None:
        if not query:
            return None
        return [f"*{query}*"]

    def _exists(self, path: str, context: FilesSourceRuntimeContext[TResolvedConfig]) -> bool:
        try:
            with self._open_fs(context) as h:
                return h.exists(path)
        except fs.errors.PermissionDenied as e:
            raise AuthenticationRequired(
                f"Permission Denied. Reason: {e}. Please check your credentials in your preferences for {self.label}."
            )
        except fs.errors.FSError as e:
            raise MessageException(f"Problem checking file source path {path}. Reason: {e}") from e

    def _realize_to(self, source_path: str, native_path: str, context: FilesSourceRuntimeContext[TResolvedConfig]):
        with open(native_path, "wb") as write_file:
            with self._open_fs(context) as openfs:
                openfs.download(source_path, write_file)

    def _write_from(self, target_path: str, native_path: str, context: FilesSourceRuntimeContext[TResolvedConfig]):
        with (
            open(native_path, "rb") as read_file,
            self._open_fs(context) as openfs,
        ):
            dirname = fs.path.dirname(target_path)
            if not openfs.isdir(dirname):
                openfs.makedirs(dirname)
            openfs.upload(target_path, read_file)

    def _resource_info_to_dict(self, dir_path, resource_info) -> AnyRemoteEntry:
        name = str(resource_info.name)
        path = os.path.join(dir_path, name)
        uri = self.uri_from_path(path)
        if resource_info.is_dir:
            return RemoteDirectory(name=name, uri=uri, path=path)
        else:
            return RemoteFile(
                name=name,
                size=resource_info.size,
                ctime=resource_info.created,
                uri=uri,
                path=path,
            )
