"""
Manage tool data tables, which store (at the application level) data that is
used by tools, for example in the generation of dynamic options. Tables are
loaded and stored by names which tools use to refer to them. This allows
users to configure data tables for a local Galaxy instance without needing
to modify the tool configurations.
"""

import errno
import hashlib
import json
import logging
import os
import os.path
import re
import string
from collections.abc import (
    Callable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass
from glob import glob
from tempfile import NamedTemporaryFile
from typing import (
    Any,
    BinaryIO,
    NotRequired,
    overload,
    TYPE_CHECKING,
    Union,
)

from typing_extensions import (
    Protocol,
    TypedDict,
)

from galaxy import util
from galaxy.exceptions import MessageException
from galaxy.util import (
    Element,
    requests,
    RW_R__R__,
)
from galaxy.util.compression_utils import decompress_path_to_directory
from galaxy.util.dictifiable import Dictifiable
from galaxy.util.filelock import FileLock
from galaxy.util.path import StrPath
from galaxy.util.renamed_temporary_file import RenamedTemporaryFile
from galaxy.util.template import fill_template
from ._schema import (
    ToolDataEntry,
    ToolDataEntryList,
)
from .bundles.models import (
    DataTableBundle,
    DataTableBundleProcessorDescription,
    get_path_headers,
    RepoInfo,
)

if TYPE_CHECKING:
    from galaxy.tools.data_manager.manager import DataManager


log = logging.getLogger(__name__)

BUNDLE_INDEX_FILE_NAME = "_gx_data_bundle_index.json"
DEFAULT_TABLE_TYPE = "tabular"

TOOL_DATA_TABLE_CONF_XML = """<?xml version="1.0"?>
<tables>
</tables>
"""

# Internally just the first two - but tool shed code (data_manager_manual) will still
# pass DataManager in.
EntrySource = Union[dict, RepoInfo, "DataManager"] | None


class StoresConfigFilePaths(Protocol):
    def get(self, key: Any, default: Any | None) -> Any | None: ...


@dataclass(frozen=True)
class UserToolTableAccess:
    """The tool data tables Galaxy's configuration opens to user-defined tools."""

    # Names of closed tables, or "*" to close every table.
    denied: Collection[str] = ()

    def can_open(self, table_name: str) -> bool:
        return "*" not in self.denied and table_name not in self.denied


class ToolDataFilesystem(Protocol):
    """The two filesystem operations ``ToolDataPathFiles`` performs.

    Injected so tests can supply an in-memory implementation and assert caching
    behaviour (e.g. one walk per load pass) without monkeypatching ``os``.
    """

    def walk(self, path: str) -> Iterator[tuple[str, list[str], list[str]]]: ...

    def exists(self, path: str) -> bool: ...


class _OsFilesystem:
    def walk(self, path: str) -> Iterator[tuple[str, list[str], list[str]]]:
        return os.walk(path)

    def exists(self, path: str) -> bool:
        return os.path.exists(path)


class ToolDataPathFiles:
    # ``None`` means no directory listing is cached, in which case ``exists()``
    # resolves each path directly via the filesystem. A listing is only cached
    # for the duration of a load pass (see ``cached``), so it can never outlive
    # the on-disk state it was taken from.
    _tool_data_path_files: set[str] | None

    def __init__(self, tool_data_path, filesystem: ToolDataFilesystem | None = None):
        self.tool_data_path = os.path.abspath(tool_data_path)
        self._fs = filesystem or _OsFilesystem()
        self._tool_data_path_files = None
        self._cache_depth = 0

    @property
    def tool_data_path_files(self) -> set[str]:
        return self._tool_data_path_files if self._tool_data_path_files is not None else set()

    @contextmanager
    def cached(self) -> Iterator[None]:
        # Walk the tool-data tree once and share the listing for the duration of
        # a load pass, so the many ``exists()`` checks a pass performs don't each
        # re-walk (a full walk of a production tool-data tree can take longer
        # than a single table takes to load). The snapshot is dropped on exit so
        # it can never go stale relative to disk. Re-entrant: only the outermost
        # ``cached`` builds and clears the listing.
        if self._cache_depth == 0:
            self.update_files()
        self._cache_depth += 1
        try:
            yield
        finally:
            self._cache_depth -= 1
            if self._cache_depth == 0:
                self.invalidate()

    def invalidate(self) -> None:
        self._tool_data_path_files = None

    def update_files(self) -> None:
        try:
            content = self._fs.walk(self.tool_data_path)
            self._tool_data_path_files = set(
                filter(
                    self._fs.exists,
                    [
                        os.path.join(dirpath, fn)
                        for dirpath, _, fn_list in content
                        for fn in fn_list
                        if fn and fn.endswith(".loc") or fn.endswith(".loc.sample")
                    ],
                )
            )
        except Exception:
            log.exception("Failed to update _tool_data_path_files")
            # Leave the listing uncached so exists() falls back to
            # os.path.exists(); the walk is retried on the next load pass.
            self.invalidate()

    def exists(self, path: str) -> bool:
        path = os.path.abspath(path)
        if path in self.tool_data_path_files:
            return True
        else:
            return self._fs.exists(path)


ErrorListT = list[str]


class FileNameInfoT(TypedDict):
    found: bool
    filename: str
    from_shed_config: bool
    tool_data_path: StrPath | None
    config_element: Element | None
    tool_shed_repository: dict[str, Any] | None
    errors: ErrorListT
    transient: NotRequired[bool]


LoadInfoT = tuple[tuple[Element, StrPath | None], dict[str, Any]]


class DataTableColumnMismatch(Exception):
    """Two data tables share a name but declare different columns."""

    def __init__(
        self,
        table_name: str,
        existing_columns: dict[str, int],
        incoming_columns: dict[str, int],
        config_filename: StrPath | None = None,
        repository_info: dict[str, str | None] | None = None,
        existing_config_filenames: list[StrPath] | None = None,
    ):
        self.table_name = table_name
        self.existing_config_filenames = existing_config_filenames or []
        self.existing_columns = existing_columns
        self.incoming_columns = incoming_columns
        self.config_filename = config_filename
        self.repository_info = repository_info
        source = ""
        if config_filename is not None:
            source = f" from file '{config_filename}'"
        if repository_info is not None:
            source += (
                f" (installed by repository {repository_info['owner']}/{repository_info['name']} "
                f"revision {repository_info['installed_changeset_revision']} from {repository_info['tool_shed']})"
            )
        super().__init__(
            f"Data table {table_name!r} is already registered with columns {existing_columns}, "
            f"refusing to register conflicting columns {incoming_columns}{source}."
        )


def _parse_tool_shed_repository(table_elem: Element) -> dict[str, str | None] | None:
    repo_elem = table_elem.find("tool_shed_repository")
    if repo_elem is None:
        return None
    tool_shed_elem = repo_elem.find("tool_shed")
    assert tool_shed_elem is not None
    repository_name_elem = repo_elem.find("repository_name")
    assert repository_name_elem is not None
    repository_owner_elem = repo_elem.find("repository_owner")
    assert repository_owner_elem is not None
    installed_changeset_revision_elem = repo_elem.find("installed_changeset_revision")
    assert installed_changeset_revision_elem is not None
    return dict(
        tool_shed=tool_shed_elem.text,
        name=repository_name_elem.text,
        owner=repository_owner_elem.text,
        installed_changeset_revision=installed_changeset_revision_elem.text,
    )


class ToolDataTable(Dictifiable):
    type_key: str
    columns: dict[str, int]
    data: list[list[str]]
    empty_field_value: str
    empty_field_values: dict[str | None, str]
    filenames: dict[str, FileNameInfoT]
    # Whether user-defined tools may read this table. Tool Shed repositories can't set this.
    user_accessible: bool = False
    # Whether Galaxy's configuration opens this table to user-defined tools.
    opened_by_configuration: bool = False
    _load_info: LoadInfoT
    _merged_load_info: list[tuple[type["ToolDataTable"], LoadInfoT]]

    @classmethod
    def from_dict(cls, d):
        data_table_class = globals()[d["model_class"]]
        data_table = data_table_class.__new__(data_table_class)
        for attr, val in d.items():
            if not attr == "model_class":
                setattr(data_table, attr, val)
        data_table._loaded_content_version = 1
        return data_table

    def __init__(
        self,
        config_element: Element,
        tool_data_path: StrPath | None,
        tool_data_path_files: ToolDataPathFiles,
        from_shed_config: bool = False,
        filename: StrPath | None = None,
        other_config_dict: StoresConfigFilePaths | None = None,
        user_tool_access: UserToolTableAccess | None = None,
    ) -> None:
        name = config_element.get("name")
        assert name
        self.name = name
        self.empty_field_value = config_element.get("empty_field_value", "")
        self.empty_field_values: dict[str, str] = {}
        self.allow_duplicate_entries = util.asbool(config_element.get("allow_duplicate_entries", True))
        self.user_accessible = util.asbool(config_element.get("user_accessible", False))
        self.opened_by_configuration = (user_tool_access or UserToolTableAccess()).can_open(name)
        self.here = os.path.dirname(filename) if filename else None
        self.filenames: dict[str, FileNameInfoT] = {}
        self.tool_data_path = tool_data_path
        self.tool_data_path_files = tool_data_path_files
        self.other_config_dict = other_config_dict or {}
        self.missing_index_file: str | None = None
        # increment this variable any time a new entry is added, or when the table is totally reloaded
        # This value has no external meaning, and does not represent an abstract version of the underlying data
        self._loaded_content_version = 1
        self._load_info = (
            (config_element, tool_data_path),
            {
                "from_shed_config": from_shed_config,
                "tool_data_path_files": self.tool_data_path_files,
                "other_config_dict": other_config_dict,
                "user_tool_access": user_tool_access,
                "filename": filename,
            },
        )
        self._merged_load_info: list[tuple[type[ToolDataTable], tuple[tuple[Element, StrPath], dict[str, Any]]]] = []

    def config_filenames(self) -> list[StrPath]:
        """Config files this table and its merged definitions were loaded from."""
        load_infos = [self._load_info] + [load_info for _, load_info in self._merged_load_info]
        return [load_info[1]["filename"] for load_info in load_infos if load_info[1]["filename"]]

    def _update_version(self, version: int | None = None) -> int:
        if version is not None:
            self._loaded_content_version = version
        else:
            self._loaded_content_version += 1
        return self._loaded_content_version

    def _replace_with(self, other: "ToolDataTable") -> None:
        """Adopt another table's type and state in place so held references see the rebuild."""
        self.__class__ = type(other)
        self.__dict__ = other.__dict__

    def get_empty_field_by_name(self, name: str | None) -> str:
        return self.empty_field_values.get(name, self.empty_field_value)

    def _add_entry(
        self,
        entry: list[str] | dict[str, str],
        allow_duplicates: bool = True,
        persist: bool = False,
        entry_source: EntrySource = None,
        tool_data_file_path: str | None = None,
        bundle_mode: bool = False,
        **kwd,
    ) -> None:
        raise NotImplementedError("Abstract method")

    def add_entry(
        self,
        entry: list[str] | dict[str, str],
        allow_duplicates: bool = True,
        persist: bool = False,
        entry_source: EntrySource = None,
        tool_data_file_path: str | None = None,
        bundle_mode: bool = False,
        **kwd,
    ) -> int:
        self._add_entry(
            entry,
            allow_duplicates=allow_duplicates,
            persist=persist,
            entry_source=entry_source,
            tool_data_file_path=tool_data_file_path,
            bundle_mode=bundle_mode,
            **kwd,
        )
        return self._update_version()

    def add_entries(
        self,
        entries: list[list[str]],
        allow_duplicates: bool = True,
        persist: bool = False,
        entry_source: EntrySource = None,
        **kwd,
    ) -> int:
        for entry in entries:
            try:
                self.add_entry(
                    entry, allow_duplicates=allow_duplicates, persist=persist, entry_source=entry_source, **kwd
                )
            except MessageException as e:
                if e.type == "warning":
                    log.warning(str(e))
                else:
                    log.error(str(e))
            except Exception as e:
                log.error(str(e))
        return self._loaded_content_version

    def _remove_entry(self, values):
        raise NotImplementedError("Abstract method")

    def remove_entry(self, values):
        self._remove_entry(values)
        return self._update_version()

    def is_current_version(self, other_version):
        return self._loaded_content_version == other_version

    def readable_by(self, *, trusted: bool) -> bool:
        """Whether a tool of the given trust may read this table's entries."""
        return trusted or self.user_accessible or self.opened_by_configuration

    def get_fields(self) -> list[list[str]]:
        raise NotImplementedError("Abstract method")

    def get_named_fields_list(self) -> list[dict[str | int, str]]:
        raise NotImplementedError("Abstract method")

    def merge_tool_data_table(
        self,
        other_table: "ToolDataTable",
        allow_duplicates: bool = True,
        persist: bool = False,
        **kwd,
    ) -> int:
        raise NotImplementedError("Abstract method")

    def reload_from_files(self) -> int:
        new_version = self._update_version()
        # Load into a new instance and swap its state in at the end: other threads
        # (job preparation, data manager hooks) read this table while the queue
        # worker reloads it and must not see it empty or partially loaded.
        reloaded = self.__class__(*self._load_info[0], **self._load_info[1])
        reloaded._update_version(version=new_version)
        for tool_data_table_class, load_info in self._merged_load_info:
            reloaded.merge_tool_data_table(tool_data_table_class(*load_info[0], **load_info[1]), allow_duplicates=False)
        reloaded._update_version()
        self.__dict__ = reloaded.__dict__
        return self._loaded_content_version


class TabularToolDataTable(ToolDataTable):
    """
    Data stored in a tabular / separated value format on disk, allows multiple
    files to be merged but all must have the same column definitions:

    .. code-block:: xml

        <table type="tabular" name="test">
            <column name='...' index = '...' />
            <file path="..." />
            <file path="..." />
        </table>

    """

    dict_collection_visible_keys = ["name"]
    dict_element_visible_keys = ["name", "fields"]
    dict_export_visible_keys = [
        "name",
        "data",
        "largest_index",
        "columns",
        "missing_index_file",
        "user_accessible",
        "opened_by_configuration",
    ]

    type_key = "tabular"

    def __init__(
        self,
        config_element: Element,
        tool_data_path: StrPath | None,
        tool_data_path_files: ToolDataPathFiles,
        from_shed_config: bool = False,
        filename: StrPath | None = None,
        other_config_dict: StoresConfigFilePaths | None = None,
        user_tool_access: UserToolTableAccess | None = None,
    ) -> None:
        super().__init__(
            config_element,
            tool_data_path,
            tool_data_path_files,
            from_shed_config,
            filename,
            other_config_dict=other_config_dict,
            user_tool_access=user_tool_access,
        )
        self.config_element = config_element
        self.data = []
        self.configure_and_load(config_element, tool_data_path, from_shed_config)

    def configure_and_load(
        self,
        config_element: Element,
        tool_data_path: StrPath | None,
        from_shed_config: bool = False,
        url_timeout: float = 10,
    ) -> None:
        """
        Configure and load table from an XML element.
        """
        self.separator = config_element.get("separator", "\t")
        self.comment_char = config_element.get("comment_char", "#")
        # Configure columns
        self.parse_column_spec(config_element)

        # store repo info if available:
        repo_info = _parse_tool_shed_repository(config_element)
        # Read every file
        for file_element in config_element.findall("file"):
            tmp_file = None
            filename = file_element.get("path", None)
            if filename is None:
                # Handle URLs as files
                filename = file_element.get("url", None)
                if filename:
                    tmp_file = NamedTemporaryFile(prefix=f"TTDT_URL_{self.name}-", mode="w")
                    try:
                        tmp_file.write(requests.get(filename, timeout=url_timeout).text)
                    except Exception as e:
                        log.error('Error loading Data Table URL "%s": %s', filename, e)
                        continue
                    log.debug('Loading Data Table URL "%s" as filename "%s".', filename, tmp_file.name)
                    filename = tmp_file.name
                    tmp_file.flush()
                else:
                    # Pull the filename from a global config
                    filename = file_element.get("from_config")
                    if filename:
                        filename = self.other_config_dict.get(filename, None)
            if filename:
                filename = _expand_here_template(filename, here=self.here)
            found = False
            if filename is None:
                log.debug(
                    "Encountered a file element (%s) that does not contain a path value when loading tool data table '%s'.",
                    util.xml_to_string(file_element),
                    self.name,
                )
                continue

            # FIXME: splitting on and merging paths from a configuration file when loading is wonky
            # Data should exist on disk in the state needed, i.e. the xml configuration should
            # point directly to the desired file to load. Munging of the tool_data_tables_conf.xml.sample
            # can be done during installing / testing / metadata resetting with the creation of a proper
            # tool_data_tables_conf.xml file, containing correct <file path=> attributes. Allowing a
            # path.join with a different root should be allowed, but splitting should not be necessary.
            if tool_data_path and from_shed_config:
                # Must identify with from_shed_config as well, because the
                # regular galaxy app has and uses tool_data_path.
                # We're loading a tool in the tool shed, so we cannot use the Galaxy tool-data
                # directory which is hard-coded into the tool_data_table_conf.xml entries.
                filename = os.path.split(filename)[1]
                filename = os.path.join(tool_data_path, filename)
            if self.tool_data_path_files.exists(filename):
                found = True
            elif not os.path.isabs(filename):
                # Since the path attribute can include a hard-coded path to a specific directory
                # (e.g., <file path="tool-data/cg_crr_files.loc" />) which may not be the same value
                # as self.tool_data_path, we'll parse the path to get the filename and see if it is
                # in self.tool_data_path.
                file_path, file_name = os.path.split(filename)
                if file_path != self.tool_data_path:
                    assert self.tool_data_path
                    corrected_filename = os.path.join(self.tool_data_path, file_name)
                    if self.tool_data_path_files.exists(corrected_filename):
                        filename = corrected_filename
                        found = True
                    elif not from_shed_config and self.tool_data_path_files.exists(f"{corrected_filename}.sample"):
                        log.info(f"Could not find tool data {corrected_filename}, reading sample")
                        filename = f"{corrected_filename}.sample"
                        found = True

            errors: ErrorListT = []
            if found:
                self.extend_data_with(filename, errors=errors)
                self._update_version()
            else:
                self.missing_index_file = filename
                # TODO: some data tables need to exist (even if they are empty)
                # for tools to load. In an installed Galaxy environment and the
                # default tool_data_table_conf.xml, this will emit spurious
                # warnings about missing location files that would otherwise be
                # empty and we don't care about unless the admin chooses to
                # populate them.
                log.warning(f"Cannot find index file '{filename}' for tool data table '{self.name}'")

            if filename not in self.filenames or not self.filenames[filename]["found"]:
                self.filenames[filename] = dict(
                    found=found,
                    filename=filename,
                    from_shed_config=from_shed_config,
                    tool_data_path=tool_data_path,
                    config_element=config_element,
                    tool_shed_repository=repo_info,
                    errors=errors,
                    transient=tmp_file is not None,
                )
            else:
                log.debug(
                    "Filename '%s' already exists in filenames (%s), not adding", filename, list(self.filenames.keys())
                )
            # Remove URL tmp file
            if tmp_file is not None:
                tmp_file.close()

    def merge_tool_data_table(self, other_table, allow_duplicates=True, persist=False, **kwd):
        if self.columns != other_table.columns:
            raise DataTableColumnMismatch(self.name, self.columns, other_table.columns)
        # merge filename info
        for filename, info in other_table.filenames.items():
            if filename not in self.filenames:
                self.filenames[filename] = info
        # save info about table
        self._merged_load_info.append((other_table.__class__, other_table._load_info))
        self.user_accessible = self.user_accessible or other_table.user_accessible
        # If we are merging in a data table that does not allow duplicates, enforce that upon the data table
        if self.allow_duplicate_entries and not other_table.allow_duplicate_entries:
            log.debug(
                'While attempting to merge tool data table "%s", the other instance of the table specified that duplicate entries are not allowed, now deduplicating all previous entries.',
                self.name,
            )
            self.allow_duplicate_entries = False
            self._deduplicate_data()
        # Rows sharing a value can differ by version or other tool-specific filters.
        # Let add_entries apply the duplicate policy to complete rows so those filters can run later.
        return self.add_entries(other_table.data, allow_duplicates=allow_duplicates, persist=persist, **kwd)

    def handle_found_index_file(self, filename):
        self.missing_index_file = None
        self.extend_data_with(filename)

    # This method is used in tools, so need to keep its API stable
    def get_fields(self) -> list[list[str]]:
        return self.data.copy()

    def get_field(self, value):
        for i in self.get_named_fields_list():
            if i["value"] == value:
                return TabularToolDataField(i)
        return None

    # This method is used in tools, so need to keep its API stable
    def get_named_fields_list(self) -> list[dict[str | int, str]]:
        rval = []
        named_columns = self.get_column_name_list()
        for fields in self.get_fields():
            field_dict = {}
            for i, field in enumerate(fields):
                if i == len(named_columns):
                    break
                field_name: str | int | None = named_columns[i]
                if field_name is None:
                    field_name = i  # check that this is supposed to be 0 based.
                field_dict[field_name] = field
            rval.append(field_dict)
        return rval

    def get_version_fields(self):
        return (self._loaded_content_version, self.get_fields())

    @staticmethod
    def parse_column_spec_element(
        config_element: Element,
    ) -> tuple[dict[str, int], int, dict[str, str]]:
        """
        Parse column definitions into ``(columns, largest_index, empty_field_values)``.
        Does not mutate or assert — callers layer their own validation.
        """
        columns: dict[str, int] = {}
        empty_field_values: dict[str, str] = {}
        largest_index = 0
        if (columns_elem := config_element.find("columns")) is not None:
            column_names = util.xml_text(columns_elem)
            for index, name in enumerate(n.strip() for n in column_names.split(",")):
                columns[name] = index
                largest_index = index
        else:
            for column_elem in config_element.findall("column"):
                name = column_elem.get("name")
                index_attr = column_elem.get("index")
                if name is None or index_attr is None:
                    continue
                index = int(index_attr)
                columns[name] = index
                if index > largest_index:
                    largest_index = index
                empty_field_value = column_elem.get("empty_field_value", None)
                if empty_field_value is not None:
                    empty_field_values[name] = empty_field_value
        return columns, largest_index, empty_field_values

    def parse_column_spec(self, config_element: Element) -> None:
        """
        Parse column definitions, which can either be a set of 'column' elements
        with a name and index (as in dynamic options config), or a shorthand
        comma separated list of names in order as the text of a 'column_names'
        element.

        A column named 'value' is required.
        """
        if config_element.find("columns") is None:
            for column_elem in config_element.findall("column"):
                assert column_elem.get("name") is not None, "Required 'name' attribute missing from column def"
                assert column_elem.get("index") is not None, "Required 'index' attribute missing from column def"
        self.columns, self.largest_index, parsed_empty_field_values = self.parse_column_spec_element(config_element)
        self.empty_field_values.update(parsed_empty_field_values)
        assert "value" in self.columns, "Required 'value' column missing from column def"

    def extend_data_with(self, filename: str, errors: ErrorListT | None = None) -> None:
        here = os.path.dirname(os.path.abspath(filename))
        self.data.extend(self.parse_file_fields(filename, errors=errors, here=here))
        if not self.allow_duplicate_entries:
            self._deduplicate_data()

    def parse_file_fields(
        self, filename: str, errors: ErrorListT | None = None, here: str = "__HERE__"
    ) -> list[list[str]]:
        """
        Parse separated lines from file and return a list of tuples.

        TODO: Allow named access to fields using the column names.
        """
        separator_char = "<TAB>" if self.separator == "\t" else self.separator
        rval = []
        with open(filename) as fh:
            for i, line in enumerate(fh):
                if line.lstrip().startswith(self.comment_char):
                    continue
                line = line.rstrip("\n\r")
                if line:
                    line = _expand_here_template(line, here=here)
                    fields = line.split(self.separator)
                    if self.largest_index < len(fields):
                        rval.append(fields)
                    else:
                        line_error = f"Line {i + 1} in tool data table '{self.name}' is invalid (HINT: '{separator_char}' characters must be used to separate fields):\n{line}"
                        if errors is not None:
                            errors.append(line_error)
                        log.warning(line_error)
        log.debug("Loaded %i lines from '%s' for '%s'", len(rval), filename, self.name)
        return rval

    # This method is used in tools, so need to keep its API stable
    def get_column_name_list(self) -> list[str | None]:
        rval: list[str | None] = []
        for i in range(self.largest_index + 1):
            found_column = False
            for name, index in self.columns.items():
                if index == i:
                    if not found_column:
                        rval.append(name)
                    elif name == "value":
                        # the column named 'value' always has priority over other named columns
                        rval[-1] = name
                    found_column = True
            if not found_column:
                rval.append(None)
        return rval

    # This method is used in tools, so need to keep its API stable
    def get_entry(self, query_attr: str, query_val: str, return_attr: str, default: None = None):
        """
        Returns table entry associated with a col/val pair.
        """
        rval = self.get_entries(query_attr, query_val, return_attr, limit=1)
        if rval:
            return rval[0]
        return default

    def get_entries(self, query_attr: str, query_val: str, return_attr: str, limit=None) -> list:
        """
        Returns table entries associated with a col/val pair.
        """
        query_col = self.columns.get(query_attr, None)
        if query_col is None:
            return []
        if return_attr is not None:
            return_col = self.columns.get(return_attr, None)
            if return_col is None:
                return []
        rval = []
        # Look for table entry.
        for fields in self.get_fields():
            if fields[query_col] == query_val:
                if return_attr is None:
                    field_dict = {}
                    for i, col_name in enumerate(self.get_column_name_list()):
                        field_dict[col_name or i] = fields[i]
                    rval.append(field_dict)
                else:
                    rval.append(fields[return_col])
                if limit is not None and len(rval) == limit:
                    break
        return rval

    def _tabular_filenames(self) -> list[str]:
        """Return the index files that contain separated lines.

        Files merged in from other table types, e.g. the config file of a refgenie
        table with the same name, cannot hold tabular entries and must not be written to.
        """
        tabular = TabularToolDataTable.type_key
        filenames = []
        for name, info in self.filenames.items():
            config_element = info.get("config_element")
            if config_element is None or config_element.get("type", tabular) == tabular:
                filenames.append(name)
        return filenames

    # This method is used in tools, so need to keep its API stable
    def get_filename_for_source(self, source: EntrySource, default: str | None = None) -> str | None:
        source_repo_info: dict | None = None
        if source:
            # if dict, assume is compatible info dict, otherwise call method

            if isinstance(source, dict):
                source_repo_info = source
            else:
                source_repo_info_model: RepoInfo | None
                if source is None or isinstance(source, RepoInfo):
                    source_repo_info_model = source
                else:
                    # we have a data manager, use its repo_info method
                    source_repo_info_model = source.repo_info
                source_repo_info = source_repo_info_model.model_dump() if source_repo_info_model else None
        filename = default
        shared_fallback: str | None = None
        for name in self._tabular_filenames():
            repo_info = self.filenames[name].get("tool_shed_repository")
            if (not source_repo_info and not repo_info) or (
                source_repo_info and repo_info and source_repo_info == repo_info
            ):
                filename = name
                break
            if source_repo_info and not repo_info and shared_fallback is None:
                # Loc file registered without repo_info (shared install) — use as fallback
                # when a tool-shed source has no exact match. Preserves legacy behavior where
                # a `<tool_shed_repository>`-tagged filename matches exactly.
                shared_fallback = name
        else:
            if shared_fallback is not None:
                filename = shared_fallback
        return filename

    def _add_entry(
        self,
        entry: list[str] | dict[str, str],
        allow_duplicates: bool = True,
        persist: bool = False,
        entry_source: EntrySource = None,
        tool_data_file_path: str | None = None,
        bundle_mode: bool = False,
        **kwd,
    ) -> None:
        # accepts dict or list of columns
        if isinstance(entry, dict):
            fields = []
            for column_name in self.get_column_name_list():
                if column_name not in entry:
                    log.debug(
                        "Using default column value for column '%s' when adding data table entry (%s) to table '%s'.",
                        column_name,
                        entry,
                        self.name,
                    )
                    field_value = self.get_empty_field_by_name(column_name)
                else:
                    field_value = entry[column_name]
                fields.append(field_value)
        else:
            fields = entry
        if self.largest_index < len(fields):
            fields = self._replace_field_separators(fields)
            if (allow_duplicates and self.allow_duplicate_entries) or fields not in self.get_fields():
                self.data.append(fields)
            else:
                raise MessageException(
                    f"Attempted to add fields ({fields}) to data table '{self.name}', but this entry already exists and allow_duplicates is False.",
                    type="warning",
                )
        else:
            raise MessageException(
                f"Attempted to add fields ({fields}) to data table '{self.name}', but there were not enough fields specified ( {len(fields)} < {self.largest_index + 1} )."
            )

        if persist:
            filename = self._locate_filename(tool_data_file_path, entry_source, bundle_mode)
            if filename is None:
                # If we reach this point, there is no data table with a corresponding .loc file.
                raise MessageException(
                    f"Unable to determine filename for persisting data table '{self.name}' values: '{fields}'."
                )
            else:
                log.debug("Persisting changes to file: %s", filename)
                data_table_fh: BinaryIO
                with FileLock(filename):
                    try:
                        if os.path.exists(filename):
                            data_table_fh = open(filename, "r+b")
                            if os.stat(filename).st_size > 0:
                                # ensure last existing line ends with new line
                                data_table_fh.seek(-1, 2)  # last char in file
                                last_char = data_table_fh.read(1)
                                if last_char not in [b"\n", b"\r"]:
                                    data_table_fh.write(b"\n")
                        else:
                            data_table_fh = open(filename, "wb")
                    except OSError as e:
                        log.exception("Error opening data table file (%s): %s", filename, e)
                        raise
                fields_collapsed = f"{self.separator.join(fields)}\n"
                data_table_fh.write(fields_collapsed.encode("utf-8"))

    def append_entries_with_attribution(
        self,
        entries: list[list[str]],
        attribution: str,
        allow_duplicates: bool = False,
    ) -> int:
        """Append ``entries`` to this table's loc file with an attribution comment line.

        When ``allow_duplicates`` is False, dedupes entries by the ``value`` column
        (the table's primary key) against existing in-memory rows and the pending
        batch. Writes a single ``{comment_char} {attribution}`` line before the first
        new row. No-op if no rows survive the dedup.
        """
        filename: str | None = self.get_filename_for_source(None)
        if filename is None:
            filename = next(iter(self._tabular_filenames()), None)
        if filename is None:
            raise MessageException(f"Unable to determine filename for appending entries to data table '{self.name}'.")
        value_index = self.columns.get("value", 0)
        existing_values: set[str] | None = None
        if not allow_duplicates:
            existing_values = {row[value_index] for row in self.data if value_index < len(row)}
        new_rows: list[list[str]] = []
        for entry in entries:
            fields = self._replace_field_separators(list(entry))
            if self.largest_index >= len(fields):
                log.warning(
                    "Skipping fields (%s) for data table '%s': only %d field(s) provided.",
                    fields,
                    self.name,
                    len(fields),
                )
                continue
            if existing_values is not None and fields[value_index] in existing_values:
                continue
            new_rows.append(fields)
            if existing_values is not None:
                existing_values.add(fields[value_index])
        if not new_rows:
            return self._loaded_content_version
        with FileLock(filename):
            if os.path.exists(filename) and os.stat(filename).st_size > 0:
                with open(filename, "rb+") as fh:
                    fh.seek(-1, 2)
                    if fh.read(1) not in (b"\n", b"\r"):
                        fh.write(b"\n")
            with open(filename, "ab") as fh:
                fh.write(f"{self.comment_char} {attribution}\n".encode())
                for fields in new_rows:
                    fh.write(f"{self.separator.join(fields)}\n".encode())
        for fields in new_rows:
            self.data.append(fields)
        return self._update_version()

    def _locate_filename(self, tool_data_file_path, entry_source, bundle_mode):
        if tool_data_file_path is not None:
            filename = tool_data_file_path
            if os.path.realpath(filename) not in [os.path.realpath(n) for n in self._tabular_filenames()]:
                raise MessageException(f"Path '{tool_data_file_path}' is not a known data table file path.")
        elif not bundle_mode:
            filename = self.get_filename_for_source(entry_source)
        else:
            filename = next(iter(self._tabular_filenames()), None)
        return filename

    def _remove_entry(self, values):
        # update every file
        for filename in self._tabular_filenames():
            if os.path.exists(filename):
                values = self._replace_field_separators(values)
                self.filter_file_fields(filename, values)
            else:
                log.warning(f"Cannot find index file '{filename}' for tool data table '{self.name}'")

        self.reload_from_files()

    def filter_file_fields(self, loc_file, values):
        """
        Reads separated lines from file and print back only the lines that pass a filter.
        """
        with open(loc_file) as reader:
            rval = ""
            for line in reader:
                if line.lstrip().startswith(self.comment_char):
                    rval += line
                else:
                    line_s = line.rstrip("\n\r")
                    if line_s:
                        fields = line_s.split(self.separator)
                        if fields != values:
                            rval += line

        with open(loc_file, "w") as writer:
            writer.write(rval)

        return rval

    def _replace_field_separators(self, fields, separator=None, replace=None, comment_char=None):
        # make sure none of the fields contain separator
        # make sure separator replace is different from comment_char,
        # due to possible leading replace
        if separator is None:
            separator = self.separator
        if replace is None:
            if separator == " ":
                if comment_char == "\t":
                    replace = "_"
                else:
                    replace = "\t"
            else:
                if comment_char == " ":
                    replace = "_"
                else:
                    replace = " "
        return [x.replace(separator, replace) for x in fields]

    def _deduplicate_data(self):
        # Remove duplicate entries, without recreating self.data object
        dup_lines = []
        hash_set = set()
        for i, fields in enumerate(self.data):
            fields_hash = hash(self.separator.join(fields))
            if fields_hash in hash_set:
                dup_lines.append(i)
                log.debug(
                    'Found duplicate entry in tool data table "%s", but duplicates are not allowed, removing additional entry for: "%s"',
                    self.name,
                    fields,
                )
            else:
                hash_set.add(fields_hash)
        for i in reversed(dup_lines):
            self.data.pop(i)

    @property
    def xml_string(self):
        return util.xml_to_string(self.config_element)

    def to_dict(self, view: str = "collection", value_mapper: dict[str, Callable] | None = None) -> dict[str, Any]:
        rval = super().to_dict(view, value_mapper)
        if view == "element":
            rval["columns"] = sorted(self.columns.keys(), key=lambda x: self.columns[x])
            rval["fields"] = self.get_fields()
        return rval


class TabularToolDataField(Dictifiable):
    dict_collection_visible_keys: list[str] = []

    def __init__(self, data: dict):
        self.data = data

    def __getitem__(self, key):
        return self.data[key]

    def get_base_path(self):
        return os.path.normpath(os.path.abspath(self.data["path"]))

    def get_base_dir(self):
        path = self.get_base_path()
        if not os.path.isdir(path):
            path = os.path.dirname(path)
        return path

    def clean_base_dir(self, path):
        return re.sub(f"^{self.get_base_dir()}/*", "", path)

    def get_files(self):
        return glob(f"{self.get_base_path()}*")

    def get_filesize_map(self, rm_base_dir=False):
        out = {}
        for path in self.get_files():
            if rm_base_dir:
                out[self.clean_base_dir(path)] = os.path.getsize(path)
            else:
                out[path] = os.path.getsize(path)
        return out

    def get_fingerprint(self):
        sha1 = hashlib.sha1()
        fmap = self.get_filesize_map(True)
        for k in sorted(fmap.keys()):
            sha1.update(util.smart_str(k))
            sha1.update(util.smart_str(fmap[k]))
        return sha1.hexdigest()

    def to_dict(self, view: str = "collection", value_mapper: dict[str, Callable] | None = None) -> dict[str, Any]:
        rval = super().to_dict(view, value_mapper)
        rval["name"] = self.data["value"]
        rval["fields"] = self.data
        rval["base_dir"] = [self.get_base_dir()]
        rval["files"] = self.get_filesize_map(True)
        rval["fingerprint"] = self.get_fingerprint()
        return rval


@overload
def _expand_here_template(content: str, here: str | None) -> str: ...


@overload
def _expand_here_template(content: None, here: str | None) -> None: ...


def _expand_here_template(content: str | None, here: str | None) -> str | None:
    if here and content:
        content = string.Template(content).safe_substitute({"__HERE__": here})
    return content


# Registry of tool data types by type_key
tool_data_table_types_list: list[type[ToolDataTable]] = [TabularToolDataTable]


class HasExtraFiles(Protocol):
    extra_files_path: str

    def extra_files_path_exists(self) -> bool: ...


class DirectoryAsExtraFiles(HasExtraFiles):
    def __init__(self, directory):
        self.extra_files_path = directory

    def extra_files_path_exists(self) -> bool:
        return True


class OutputDataset(HasExtraFiles, Protocol):
    ext: str

    def get_file_name(self, sync_cache=True, auth=None) -> str: ...


@dataclass(frozen=True)
class ToolDataTableConfigSource:
    """A read source, retaining its configured path for XML-relative references."""

    filename: StrPath
    from_shed_config: bool = False
    optional: bool = False


def tool_data_table_config_sources(
    config_paths: StrPath | Sequence[StrPath] | None,
    managed: StrPath,
    from_shed_config: bool = False,
    managed_optional: bool = False,
) -> list[ToolDataTableConfigSource]:
    """Order sources as configured; the managed file keeps its first listed position, else loads last."""
    managed_identity = os.path.normcase(os.path.realpath(managed))
    sources = []
    managed_seen = False
    for filename in util.listify(config_paths):
        if not filename:
            continue
        is_managed = os.path.normcase(os.path.realpath(filename)) == managed_identity
        if is_managed and managed_seen:
            continue
        managed_seen = managed_seen or is_managed
        sources.append(
            ToolDataTableConfigSource(
                filename,
                from_shed_config=from_shed_config and is_managed,
                optional=managed_optional and is_managed,
            )
        )
    if not managed_seen:
        sources.append(ToolDataTableConfigSource(managed, from_shed_config, managed_optional))
    return sources


class ToolDataTableManager(Dictifiable):
    """Manages a collection of tool data tables"""

    data_tables: dict[str, ToolDataTable]
    tool_data_table_types = {cls.type_key: cls for cls in tool_data_table_types_list}

    def __init__(
        self,
        tool_data_path: str,
        config_filename: StrPath | list[StrPath] | None = None,
        tool_data_table_config_path_set=None,
        other_config_dict: StoresConfigFilePaths | None = None,
        filesystem: ToolDataFilesystem | None = None,
        config_sources: list[ToolDataTableConfigSource] | None = None,
        on_registration: Callable[[list[str]], None] | None = None,
        user_tool_access: UserToolTableAccess | None = None,
    ) -> None:
        if config_sources is not None and config_filename:
            raise ValueError("Pass either config_sources or config_filename, not both")
        self.config_sources = config_sources
        self._loaded_config_definitions: dict[str, list[tuple[StrPath, str]]] = {}
        # Tables whose definition was removed, reused if it returns so held references stay live.
        self._removed_tables: dict[str, ToolDataTable] = {}
        self.on_registration = on_registration
        self.tool_data_path = tool_data_path
        # This stores all defined data table entries from both the tool_data_table_conf.xml file and the shed_tool_data_table_conf.xml file
        # at server startup. If tool shed repositories are installed that contain a valid file named tool_data_table_conf.xml.sample, entries
        # from that file are inserted into this dict at the time of installation.
        self.data_tables = {}
        self.tool_data_path_files = ToolDataPathFiles(self.tool_data_path, filesystem=filesystem)
        self.other_config_dict = other_config_dict or {}
        self.user_tool_access = user_tool_access or UserToolTableAccess()
        if config_sources is not None:
            self.reload_tables()
        for single_config_filename in util.listify(config_filename):
            if not single_config_filename:
                continue
            self.load_from_config_file(single_config_filename, self.tool_data_path, from_shed_config=False)

    def index(self) -> ToolDataEntryList:
        data_tables = [ToolDataEntry(**table.to_dict()) for table in self.data_tables.values()]
        return ToolDataEntryList.model_construct(root=data_tables)

    def __getitem__(self, key: str) -> ToolDataTable:
        return self.data_tables.__getitem__(key)

    def __setitem__(self, key: str, value) -> None:
        return self.data_tables.__setitem__(key, value)

    def __contains__(self, key: str) -> bool:
        return self.data_tables.__contains__(key)

    def get(self, name: str, default=None):
        try:
            return self[name]
        except KeyError:
            return default

    def set(self, name: str, value: ToolDataTable) -> None:
        self[name] = value

    def get_tables(self) -> dict[str, "ToolDataTable"]:
        return self.data_tables

    def assert_data_table_consistency(
        self,
        candidate_name: str,
        candidate_columns: dict[str, int],
        config_filename: StrPath | None = None,
        repository_info: dict[str, str | None] | None = None,
    ) -> None:
        """Raise if ``candidate_name`` is already registered with different columns."""
        existing = self.data_tables.get(candidate_name)
        if existing is not None and existing.columns != candidate_columns:
            raise DataTableColumnMismatch(
                candidate_name,
                existing.columns,
                candidate_columns,
                config_filename=config_filename,
                repository_info=repository_info,
                existing_config_filenames=existing.config_filenames(),
            )

    def to_dict(
        self, view: str = "collection", value_mapper: dict[str, Callable] | None = None
    ) -> dict[str, dict[str, Any]]:
        return {
            name: data_table.to_dict(view="export", value_mapper=value_mapper)
            for name, data_table in self.data_tables.items()
        }

    def to_json(self, path: StrPath) -> None:
        with open(path, "w") as out:
            out.write(json.dumps(self.to_dict()))

    def load_from_config_file(
        self,
        config_filename: StrPath,
        tool_data_path: StrPath | None,
        from_shed_config: bool = False,
        table_names: list[str] | None = None,
    ) -> list[Element]:
        """
        A table whose columns conflict with an already registered table of the same name raises
        ``DataTableColumnMismatch`` naming the file and, for shed tables, the installing repository.

        This method is called under 3 conditions:

        1. When the ToolDataTableManager is initialized (see __init__ above).
        2. Just after the ToolDataTableManager is initialized and the additional entries defined by shed_tool_data_table_conf.xml
           are being loaded into the ToolDataTableManager.data_tables.
        3. When a tool shed repository that includes a tool_data_table_conf.xml.sample file is being installed into a local
           Galaxy instance.  In this case, we have 2 entry types to handle, files whose root tag is <tables>, for example:
        """
        tree = util.parse_xml(config_filename)
        return self._load_from_elements(
            tree.getroot().findall("table"), config_filename, tool_data_path, from_shed_config, table_names
        )

    def _load_from_elements(
        self,
        elements: list[Element],
        config_filename: StrPath,
        tool_data_path: StrPath | None,
        from_shed_config: bool,
        table_names: list[str] | None,
    ) -> list[Element]:
        table_elems = []
        # Share a single directory listing across every table in this config so
        # the per-table exists() checks don't each re-walk the tool-data tree.
        with self.tool_data_path_files.cached():
            for table_elem in elements:
                if table_names is not None and table_elem.get("name") not in table_names:
                    continue
                if from_shed_config:
                    # The element is persisted and reloaded as local configuration, so drop this
                    # here: only an admin may open a table to user-defined tools.
                    table_elem.attrib.pop("user_accessible", "")
                table = self.from_elem(
                    table_elem,
                    tool_data_path,
                    from_shed_config,
                    filename=config_filename,
                    tool_data_path_files=self.tool_data_path_files,
                    other_config_dict=self.other_config_dict,
                    user_tool_access=self.user_tool_access,
                )
                self.assert_data_table_consistency(
                    table.name,
                    table.columns,
                    config_filename=config_filename,
                    repository_info=_parse_tool_shed_repository(table_elem),
                )
                table_elems.append(table_elem)
                if table.name not in self.data_tables:
                    self.data_tables[table.name] = table
                    log.debug("Loaded tool data table '%s' from file '%s'", table.name, config_filename)
                else:
                    log.debug(
                        "Loading another instance of data table '%s' from file '%s', attempting to merge content.",
                        table.name,
                        config_filename,
                    )
                    # Merge without persisting to disk, skipping only identical rows.
                    self.data_tables[table.name].merge_tool_data_table(table, allow_duplicates=False)
        return table_elems

    def from_elem(
        self,
        table_elem: Element,
        tool_data_path: StrPath | None,
        from_shed_config: bool,
        filename: StrPath,
        tool_data_path_files: ToolDataPathFiles,
        other_config_dict: StoresConfigFilePaths | None = None,
        user_tool_access: UserToolTableAccess | None = None,
    ) -> ToolDataTable:
        table_type = table_elem.get("type", "tabular")
        assert table_type in self.tool_data_table_types, f"Unknown data table type '{table_type}'"
        return self.tool_data_table_types[table_type](
            table_elem,
            tool_data_path,
            tool_data_path_files=tool_data_path_files,
            from_shed_config=from_shed_config,
            filename=filename,
            other_config_dict=other_config_dict,
            user_tool_access=user_tool_access,
        )

    def add_new_entries_from_config_file(
        self,
        config_filename: StrPath,
        tool_data_path: StrPath | None,
        shed_tool_data_table_config: StrPath,
        persist: bool = False,
    ) -> tuple[list[Element], str]:
        """
        This method is called when a tool shed repository that includes a tool_data_table_conf.xml.sample file is being
        installed into a local galaxy instance.  We have 2 cases to handle, files whose root tag is <tables>, for example::

            <tables>
                <!-- Location of Tmap files -->
                <table name="tmap_indexes" comment_char="#">
                    <columns>value, dbkey, name, path</columns>
                    <file path="tool-data/tmap_index.loc" />
                </table>
            </tables>

        and files whose root tag is <table>, for example::

            <!-- Location of Tmap files -->
            <table name="tmap_indexes" comment_char="#">
                <columns>value, dbkey, name, path</columns>
                <file path="tool-data/tmap_index.loc" />
            </table>

        """
        if persist and self.config_sources is not None:
            return self._register_from_config_file(config_filename, tool_data_path, shed_tool_data_table_config)
        error_message = ""
        try:
            table_elems = self.load_from_config_file(
                config_filename=config_filename, tool_data_path=tool_data_path, from_shed_config=True
            )
        except Exception as e:
            error_message = (
                f"Error attempting to parse file {str(os.path.split(config_filename)[1])}: {util.unicodify(e)}"
            )
            log.debug(error_message, exc_info=True)
            table_elems = []
        if persist:
            # Persist Galaxy's version of the changed tool_data_table_conf.xml file.
            self.to_xml_file(shed_tool_data_table_config, table_elems)
        return table_elems, error_message

    def _new_staging_manager(self) -> "ToolDataTableManager":
        staging = type(self)(
            self.tool_data_path, other_config_dict=self.other_config_dict, user_tool_access=self.user_tool_access
        )
        staging.tool_data_path_files = self.tool_data_path_files
        return staging

    def _register_from_config_file(
        self, config_filename: StrPath, tool_data_path: StrPath | None, destination: StrPath
    ) -> tuple[list[Element], str]:
        # Validate the entire registration before modifying either live tables or disk.
        staging = self._new_staging_manager()
        try:
            table_elems = staging.load_from_config_file(config_filename, tool_data_path, from_shed_config=True)
            for name, table in staging.data_tables.items():
                if name in self.data_tables and isinstance(table, TabularToolDataTable):
                    self.assert_data_table_consistency(name, table.columns)
        except Exception as exc:
            message = f"Error attempting to parse file {os.path.basename(config_filename)}: {util.unicodify(exc)}"
            log.debug(message, exc_info=True)
            return [], message
        self.to_xml_file(destination, table_elems)
        if names := list(staging.data_tables):
            try:
                self.reload_tables(names)
            except Exception as exc:
                message = f"Registered {os.path.basename(config_filename)} but reloading data tables failed: {util.unicodify(exc)}"
                log.exception(message)
                return table_elems, message
            finally:
                # The registration is on disk even if this process cannot reload it.
                if self.on_registration:
                    self.on_registration(names)
        return table_elems, ""

    def _reload_from_config_sources(self, table_names: list[str] | None, path: str | None) -> list[str]:
        assert self.config_sources is not None
        definitions: dict[str, list[tuple[StrPath, str]]] = {}
        source_elements = []
        for source in self.config_sources:
            try:
                elements = util.parse_xml(source.filename).getroot().findall("table")
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    # A missing source must not abort loading of every other table
                    # (e.g. a down CVMFS mount): skip just this source, but keep
                    # the misconfiguration loudly visible in the logs.
                    if source.optional:
                        log.debug(
                            "Optional tool data table config source %r does not exist; skipping it.",
                            source.filename,
                        )
                    else:
                        log.exception(
                            "Tool data table config source %r does not exist; tables "
                            "defined there will not be available. Check "
                            "tool_data_table_config_path in the Galaxy configuration "
                            "and restore the file.",
                            source.filename,
                        )
                    continue
                raise
            source_elements.append((source, elements))
            for element in elements:
                name = element.get("name")
                assert name
                definitions.setdefault(name, []).append((source.filename, util.xml_to_string(element)))
        if table_names is None and path:
            # Changed definitions must be discovered even when the triggering path
            # belongs to a table the process has not loaded yet.
            changed = [
                name
                for name in dict.fromkeys([*definitions, *self._loaded_config_definitions])
                if definitions.get(name) != self._loaded_config_definitions.get(name)
            ]
            table_names = list(dict.fromkeys([*self.get_table_names_by_path(path), *changed]))
        if table_names is None:
            table_names = list(dict.fromkeys([*self.data_tables, *definitions]))
        staging = self._new_staging_manager()
        # Build affected tables before publishing, leaving live tables intact on error.
        with self.tool_data_path_files.cached():
            for source, elements in source_elements:
                staging._load_from_elements(
                    elements, source.filename, self.tool_data_path, source.from_shed_config, table_names
                )
        for name in table_names:
            existing = self.data_tables.get(name) or self._removed_tables.get(name)
            rebuilt = staging.data_tables.get(name)
            if existing is not None:
                version = existing._loaded_content_version + 1
                if rebuilt is None:
                    existing.data = []
                    existing._update_version(version)
                    self.data_tables.pop(name, None)
                    self._removed_tables[name] = existing
                else:
                    rebuilt._update_version(version)
                    existing._replace_with(rebuilt)
                    self.data_tables[name] = existing
                    self._removed_tables.pop(name, None)
            elif rebuilt is not None:
                self.data_tables[name] = rebuilt
            if name in definitions:
                self._loaded_config_definitions[name] = definitions[name]
            else:
                self._loaded_config_definitions.pop(name, None)
        return table_names

    def to_xml_file(
        self,
        shed_tool_data_table_config: StrPath,
        new_elems: list[Element] | None = None,
        remove_elems: list[Element] | None = None,
    ) -> None:
        """
        Write the current in-memory version of the shed_tool_data_table_conf.xml file to disk.
        remove_elems are removed before new_elems are added.
        """
        if not (new_elems or remove_elems):
            log.debug("ToolDataTableManager.to_xml_file called without any elements to add or remove.")
            return  # no changes provided, no need to persist any changes
        if not new_elems:
            new_elems = []
        if not remove_elems:
            remove_elems = []
        full_path = os.path.realpath(shed_tool_data_table_config)
        # FIXME: we should lock changing this file by other threads / head nodes
        try:
            try:
                tree = util.parse_xml(full_path)
            except OSError as e:
                if e.errno == errno.ENOENT:
                    with open(full_path, "w") as fh:
                        fh.write(TOOL_DATA_TABLE_CONF_XML)
                    tree = util.parse_xml(full_path)
                else:
                    raise
            root = tree.getroot()
            out_elems = list(root)
        except Exception as e:
            out_elems = []
            log.debug("Could not parse existing tool data table config, assume no existing elements: %s", e)
        out_elems = [elem for elem in out_elems if elem not in remove_elems]
        # add new elems
        out_elems.extend(new_elems)

        root = util.parse_xml_string('<?xml version="1.0"?>\n<tables></tables>')
        for elem in out_elems:
            root.append(elem)
        with RenamedTemporaryFile(full_path, mode="w") as out:
            out.write(util.xml_to_string(root, pretty=True))
        os.chmod(full_path, RW_R__R__)

    def reload_tables(self, table_names: list[str] | str | None = None, path: str | None = None) -> list[str]:
        """
        Reload tool data tables. If neither table_names nor path is given, reloads all tool data tables.
        """
        if self.config_sources is not None:
            names = util.listify(table_names) if table_names else None
            return self._reload_from_config_sources(names, path)
        tables = self.get_tables()
        if not table_names:
            if path:
                table_names = self.get_table_names_by_path(path)
            else:
                table_names = list(tables.keys())
        elif not isinstance(table_names, list):
            table_names = [table_names]
        # Share a single, freshly walked directory listing across every table
        # reloaded in this pass, then drop it so it can't go stale on disk.
        with self.tool_data_path_files.cached():
            for table_name in table_names:
                tables[table_name].reload_from_files()
                log.debug("Reloaded tool data table '%s' from files.", table_name)
        return table_names

    def get_table_names_by_path(self, path: str) -> list[str]:
        """Returns a list of table names given a path"""
        table_names = set()
        for name, data_table in self.data_tables.items():
            if path in data_table.filenames:
                table_names.add(name)
        return list(table_names)

    def process_bundle(
        self,
        out_data: dict[str, OutputDataset],
        bundle_description: DataTableBundleProcessorDescription,
        repo_info: RepoInfo | None,
        options: "BundleProcessingOptions",
        source_extra_files_paths: Mapping[str, str] | None = None,
    ) -> list[str]:
        data_manager_dict: dict[str, Any] = _data_manager_dict(out_data)
        for output_name, source_extra_files_path in (source_extra_files_paths or {}).items():
            _rebase_bundle_data_table_paths(
                data_manager_dict.get("data_tables", {}),
                source_extra_files_path,
                bundle_description,
                target_extra_files_path=out_data[output_name].extra_files_path,
            )
        bundle = DataTableBundle(
            processor_description=bundle_description,
            data_tables=data_manager_dict.get("data_tables", {}),
            repo_info=repo_info,
        )
        return _process_bundle(out_data, bundle, options, self)

    def import_bundle(
        self,
        target: str,
        options: "BundleProcessingOptions",
    ) -> list[str]:
        if not os.path.isdir(target):
            target_directory = decompress_path_to_directory(target)
        else:
            target_directory = target
        index_json = os.path.join(target_directory, BUNDLE_INDEX_FILE_NAME)
        with open(index_json) as f:
            index = json.load(f)
        bundle = DataTableBundle(**index)
        assert bundle.output_name
        out_data = {bundle.output_name: DirectoryAsExtraFiles(target_directory)}
        return _process_bundle(out_data, bundle, options, self, bundle_mode=True)

    def write_bundle(
        self,
        out_data: dict[str, OutputDataset],
        bundle_description: DataTableBundleProcessorDescription,
        repo_info: RepoInfo | None,
        source_extra_files_paths: Mapping[str, str] | None = None,
    ) -> dict[str, OutputDataset]:
        """Writes bundle and returns bundle path."""
        data_manager_dict = _data_manager_dict(out_data, ensure_single_output=True)
        bundle_datasets: dict[str, OutputDataset] = {}
        for output_name, dataset in out_data.items():
            if dataset.ext != "data_manager_json":
                continue

            extra_files_path = dataset.extra_files_path
            source_extra_files_path = (source_extra_files_paths or {}).get(output_name, extra_files_path)
            _rebase_bundle_data_table_paths(
                data_manager_dict.get("data_tables", {}), source_extra_files_path, bundle_description
            )
            bundle = DataTableBundle(
                data_tables=data_manager_dict.get("data_tables", {}),
                output_name=output_name,
                processor_description=bundle_description,
                repo_info=repo_info,
            )
            # A data manager that records only data table values writes no
            # extra files, so the directory for the index may not exist yet.
            os.makedirs(extra_files_path, exist_ok=True)
            bundle_path = os.path.join(extra_files_path, BUNDLE_INDEX_FILE_NAME)
            with open(bundle_path, "w") as fw:
                fw.write(bundle.model_dump_json())
            bundle_datasets[bundle_path] = dataset
        return bundle_datasets


SUPPORTED_DATA_TABLE_TYPES = TabularToolDataTable


@dataclass
class BundleProcessingOptions:
    what: str
    data_manager_path: str
    target_config_file: str
    tool_data_file_path: str | None = None


def _iter_bundle_rows(data_table_values: Any) -> Iterator[dict[str, Any]]:
    """Yield row dicts from a data-table value (list, single dict, or add/remove wrapper)."""
    if isinstance(data_table_values, dict):
        if "add" in data_table_values or "remove" in data_table_values:
            for section in ("add", "remove"):
                rows = data_table_values.get(section)
                if isinstance(rows, list):
                    yield from (row for row in rows if isinstance(row, dict))
                elif isinstance(rows, dict):
                    yield rows
            return
        yield data_table_values
    elif isinstance(data_table_values, list):
        yield from (row for row in data_table_values if isinstance(row, dict))


def _rebase_bundle_data_table_paths(
    data_tables: dict[str, Any],
    extra_files_path: str,
    bundle_description: DataTableBundleProcessorDescription,
    target_extra_files_path: str | None = None,
) -> None:
    """Rewrite absolute path values under the compute-side extra-files dir.

    Some data managers record the absolute path inside the (transient) job
    directory (e.g. MetaPhlAn's ``$out_file.extra_files_path/$index``) rather
    than the expected relative path; that absolute path no longer resolves once
    the bundle is staged elsewhere, so imports and chained data managers fail.
    Such paths become relative to the extra-files dir. For declared tables they
    are joined onto ``target_extra_files_path`` when given, which is where their
    ``<move>`` and value translations look. Undeclared tables keep relative
    paths because their files move into the data manager path wholesale. Paths
    already relative, or outside that directory, are left untouched.
    """
    for data_table_name, data_table_values in data_tables.items():
        path_headers = get_path_headers(bundle_description, data_table_name)
        target = target_extra_files_path if data_table_name in bundle_description.data_table_names else None
        for row in _iter_bundle_rows(data_table_values):
            for header in path_headers:
                path = row.get(header)
                if path and os.path.isabs(path):
                    rel = os.path.relpath(path, extra_files_path)
                    if rel != os.pardir and not rel.startswith(os.pardir + os.sep):
                        if target is not None:
                            rel = os.path.normpath(os.path.join(target, rel))
                        row[header] = rel


def _data_manager_dict(out_data: dict[str, OutputDataset], ensure_single_output: bool = False) -> dict[str, Any]:
    data_manager_dict: dict[str, Any] = {}
    found_output = False

    for output_name, output_dataset in out_data.items():
        if output_dataset.ext != "data_manager_json":
            continue
        if found_output and ensure_single_output:
            raise Exception("Galaxy can only write bundles for data managers with a single output data_manager_json.")
        found_output = True

        try:
            output_dict = json.loads(open(output_dataset.get_file_name()).read())
        except Exception as e:
            log.warning(f'Error reading DataManagerTool json for "{output_name}": {e}')
            continue
        for key, value in output_dict.items():
            if key not in data_manager_dict:
                data_manager_dict[key] = {}
            data_manager_dict[key].update(value)
        data_manager_dict.update(output_dict)
    return data_manager_dict


def _process_bundle(
    out_data: Mapping[str, HasExtraFiles],
    bundle: DataTableBundle,
    options: BundleProcessingOptions,
    tool_data_tables: ToolDataTableManager,
    bundle_mode: bool = False,
):
    updated_data_tables = []
    data_tables_dict = bundle.data_tables
    bundle_description = bundle.processor_description
    for data_table_name in bundle_description.data_table_names:
        data_table_values = data_tables_dict.pop(data_table_name, None)
        if not data_table_values:
            log.warning(f'No values for data table "{data_table_name}" were returned by "{options.what}".')
            continue  # next data table
        data_table_remove_values = None
        if isinstance(data_table_values, dict):
            values_to_add = data_table_values.get("add")
            data_table_remove_values = data_table_values.get("remove")
            if values_to_add or data_table_remove_values:
                # We don't have an old style data table definition
                data_table_values = values_to_add

        data_table = tool_data_tables.get(data_table_name, None)
        if data_table is None:
            log.error(
                f'Processing by {options.what} returned an unknown data table "{data_table_name}" with new entries "{data_table_values}". These entries will not be created. Please confirm that an entry for "{data_table_name}" exists in your "tool_data_table_conf.xml" file.'
            )
            continue  # next table name
        if not isinstance(data_table, SUPPORTED_DATA_TABLE_TYPES):
            log.error(
                f'Processing by {options.what} returned an unsupported data table "{data_table_name}" with type "{type(data_table)}" with new entries "{data_table_values}". These entries will not be created. Please confirm that the data table is of a supported type ({SUPPORTED_DATA_TABLE_TYPES}).'
            )
            continue  # next table name
        output_ref_values = {}
        output_ref_by_data_table = bundle_description.output_ref_by_data_table
        if data_table_name in output_ref_by_data_table:
            for data_table_column, output_ref in output_ref_by_data_table[data_table_name].items():
                output_ref_dataset = out_data.get(output_ref, None)
                assert output_ref_dataset is not None, "Referenced output was not found."
                output_ref_values[data_table_column] = output_ref_dataset

        if not isinstance(data_table_values, list):
            data_table_values = [data_table_values] if data_table_values else []
        if not isinstance(data_table_remove_values, list):
            data_table_remove_values = [data_table_remove_values] if data_table_remove_values else []
        for data_table_row in data_table_values:
            data_table_value = dict(**data_table_row)  # keep original values here
            for (
                name
            ) in (
                data_table_row.keys()
            ):  # FIXME: need to loop through here based upon order listed in data_manager config
                if name in output_ref_values:
                    _process_move(
                        data_table_name,
                        name,
                        output_ref_values[name].extra_files_path,
                        bundle_description,
                        options,
                        **data_table_value,
                    )
                    data_table_value[name] = _process_value_translations(
                        data_table_name, name, bundle_description, options, **data_table_value
                    )
            data_table.add_entry(
                data_table_value,
                persist=True,
                entry_source=bundle.repo_info,
                tool_data_file_path=options.tool_data_file_path,
                bundle_mode=bundle_mode,
            )
        # Removes data table entries
        for data_table_row in data_table_remove_values:
            data_table_value = dict(**data_table_row)  # keep original values here
            data_table.remove_entry(list(data_table_value.values()))

        updated_data_tables.append(data_table_name)
    if bundle_description.undeclared_tables and data_tables_dict:
        # We handle the data move, by just moving all the data out of the extra files path
        # moving a directory and the target already exists, we move the contents instead
        log.debug("Attempting to add entries for undeclared tables: %s.", ", ".join(data_tables_dict.keys()))
        for ref_file in out_data.values():
            if ref_file.extra_files_path_exists():
                util.move_merge(ref_file.extra_files_path, options.data_manager_path)
        for data_table_name, data_table_values in data_tables_dict.items():
            path_headers = get_path_headers(bundle_description, data_table_name)
            data_table = tool_data_tables.get(data_table_name, None)
            if not isinstance(data_table_values, list):
                data_table_values = [data_table_values]
            for data_table_row in data_table_values:
                data_table_value = dict(**data_table_row)  # keep original values here
                for name, value in data_table_row.items():
                    if name in path_headers:
                        data_table_value[name] = os.path.abspath(os.path.join(options.data_manager_path, value))
                data_table.add_entry(
                    data_table_value,
                    persist=True,
                    entry_source=bundle.repo_info,
                    bundle_mode=bundle_mode,
                )
            updated_data_tables.append(data_table_name)
    else:
        for data_table_name, data_table_values in data_tables_dict.items():
            # tool returned extra data table entries, but data table was not declared in data manager
            # do not add these values, but do provide messages
            log.warning(
                f'Processing by {options.what} returned an undeclared data table "{data_table_name}" with new entries "{data_table_values}". These entries will not be created. Please confirm that an entry for "{data_table_name}" exists in your "{options.target_config_file}" file.'
            )
    return updated_data_tables


def _process_move(
    data_table_name: str,
    column_name: str,
    source_base_path: str,
    bundle_description: DataTableBundleProcessorDescription,
    options: BundleProcessingOptions,
    **kwd,
):
    move_by_data_table_column = bundle_description.move_by_data_table_column
    if data_table_name in move_by_data_table_column and column_name in move_by_data_table_column[data_table_name]:
        move = move_by_data_table_column[data_table_name][column_name]
        source = move.source_base
        if source is None:
            source = source_base_path
        else:
            source = fill_template(
                source,
                GALAXY_DATA_MANAGER_DATA_PATH=options.data_manager_path,
                **kwd,
            ).strip()
        assert source

        if move.source_value:
            source = os.path.join(
                source,
                fill_template(
                    move.source_value,
                    GALAXY_DATA_MANAGER_DATA_PATH=options.data_manager_path,
                    **kwd,
                ).strip(),
            )

        target = move.target_base
        if target is None:
            target = options.data_manager_path
        else:
            target = fill_template(
                target,
                GALAXY_DATA_MANAGER_DATA_PATH=options.data_manager_path,
                **kwd,
            ).strip()
        assert target

        if move.target_value:
            target = os.path.join(
                target,
                fill_template(
                    move.target_value,
                    GALAXY_DATA_MANAGER_DATA_PATH=options.data_manager_path,
                    **kwd,
                ).strip(),
            )

        if move.type == "file":
            dirs = os.path.split(target)[0]
            try:
                os.makedirs(dirs)
            except OSError as e:
                if e.errno != errno.EEXIST:
                    raise e
        # moving a directory and the target already exists, we move the contents instead
        if os.path.exists(source):
            util.move_merge(source, target)

        if move.relativize_symlinks:
            util.relativize_symlinks(target)

        return True
    return False


def _process_value_translations(
    data_table_name: str,
    column_name: str,
    bundle_description: DataTableBundleProcessorDescription,
    options: BundleProcessingOptions,
    **kwd,
) -> str:
    value_translation_by_data_table_column = bundle_description.value_translation_by_data_table_column
    value = kwd.get(column_name)
    if (
        data_table_name in value_translation_by_data_table_column
        and column_name in value_translation_by_data_table_column[data_table_name]
    ):
        for value_translation in value_translation_by_data_table_column[data_table_name][column_name]:
            if isinstance(value_translation, str):
                value = fill_template(
                    value_translation,
                    GALAXY_DATA_MANAGER_DATA_PATH=options.data_manager_path,
                    **kwd,
                ).strip()
            else:
                value = value_translation(value)
    assert value
    return value
