"""
Support for generating the options for a SelectToolParameter dynamically (based
on the values of other parameters or other aspects of the current state)
"""

import copy
import json
import logging
import os
import re
from collections.abc import (
    Callable,
    Sequence,
)
from dataclasses import dataclass
from io import StringIO
from typing import (
    Any,
    cast,
    get_args,
    Literal,
)
from urllib.parse import quote

from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import (
    DatasetCollectionElement,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    LibraryDatasetDatasetAssociation,
    MetadataFile,
    User,
)
from galaxy.model.dataset_collections.adapters import CollectionAdapter
from galaxy.tool_util.data.bundles.models import get_path_headers
from galaxy.tool_util.parser.util import resolve_tool_data_file
from galaxy.tool_util_models.untrusted import is_loading_untrusted_tools
from galaxy.tools.expressions import do_eval
from galaxy.tools.parameters.options import ParameterOption
from galaxy.tools.parameters.workflow_utils import (
    is_runtime_value,
    workflow_building_modes,
)
from galaxy.util import (
    Element,
    string_as_bool,
)
from galaxy.util.template import fill_template
from . import validation
from .cancelable_request import request

log = logging.getLogger(__name__)


class Filter:
    """
    A filter takes the current options list and modifies it.
    """

    @classmethod
    def from_element(cls, d_option, elem):
        """Loads the proper filter by the type attribute of elem"""
        type = elem.get("type", None)
        assert type is not None, "Required 'type' attribute missing from filter"
        return filter_types[type.strip()](d_option, elem)

    def __init__(self, d_option, elem):
        self.dynamic_option = d_option
        # TODO unused could be removed?
        self.elem = elem

    def get_dependency_name(self):
        """Returns the name of any dependencies, otherwise None"""
        return None

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        """Returns a list of options after the filter is applied"""
        raise TypeError("Abstract Method")

    def _parse_column(self, column_spec: str) -> int | str:
        """Index of ``column_spec``, or the spec itself while the columns come from a data table
        that isn't configured here; ``_column_index`` resolves it once the table is."""
        d_option = self.dynamic_option
        if d_option.columns_from_table and d_option.tool_data_table is None:
            return column_spec
        return d_option.column_spec_to_index(column_spec)

    def _column_index(self, column: int | str) -> int | None:
        """Index of a column returned by ``_parse_column``; ``None`` while its data table isn't configured,
        in which case the filter leaves the options (only those added by ``add_value``) unchanged."""
        if isinstance(column, int):
            return column
        if self.dynamic_option.tool_data_table is None:
            return None
        return self.dynamic_option.column_spec_to_index(column)

    def _column_indices(self, columns: list[int | str]) -> list[int] | None:
        indices = [self._column_index(column) for column in columns]
        if any(index is None for index in indices):
            return None
        return cast(list[int], indices)


class StaticValueFilter(Filter):
    """
    Filters a list of options on a column by a static value.

    Type: static_value

    Required Attributes:
        value: static value to compare to
        column: column in options to compare with
    Optional Attributes:
        keep: Keep columns matching value (True)
              Discard columns matching value (False)
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.value = elem.get("value", None)
        assert self.value is not None, "Required 'value' attribute missing from filter"
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter, when loading from file"
        self.column = self._parse_column(column)
        self.keep = string_as_bool(elem.get("keep", "True"))

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        column = self._column_index(self.column)
        if column is None:
            return list(options)
        rval = []
        filter_value = self.value
        try:
            filter_value = User.expand_user_properties(trans.user, filter_value)
        except Exception:
            pass
        for fields in options:
            if self.keep == (filter_value == fields[column]):
                rval.append(fields)
        return rval


class RegexpFilter(Filter):
    """
    Filters a list of options on a column by a regular expression.

    Type: regexp

    Required Attributes:
        value: regular expression to compare to
        column: column in options to compare with
    Optional Attributes:
        keep: Keep columns matching the regexp (True)
              Discard columns matching the regexp (False)
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.value = elem.get("value", None)
        assert self.value is not None, "Required 'value' attribute missing from filter"
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter, when loading from file"
        self.column = self._parse_column(column)
        self.keep = string_as_bool(elem.get("keep", "True"))

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        column = self._column_index(self.column)
        if column is None:
            return list(options)
        rval = []
        filter_value = self.value
        try:
            filter_value = User.expand_user_properties(trans.user, filter_value)
        except Exception:
            pass
        filter_pattern = re.compile(filter_value)
        for fields in options:
            if self.keep == (filter_pattern.match(fields[column]) is not None):
                rval.append(fields)
        return rval


class ValidatorFilter(Filter):
    """

    Type: TODO

    Required Attributes:
    Optional Attributes:
    """

    def __init__(self, d_option, elem):
        if elem.get("type") == "regexp":
            elem["expression"] = elem.get("value")
        self.validator = validation.Validator.from_element(elem)

        Filter.__init__(self, d_option, elem)

        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter, when loading from file"
        self.column = d_option.column_spec_to_index(column)
        # TODO keep keep?
        self.keep = string_as_bool(elem.get("keep", "True"))

    def filter_options(self, options, trans, other_values):
        rval = []
        for fields in options:
            try:
                self.validator.validate(fields[self.column])
                validates = True
            except ValueError:
                validates = False
            if self.keep == validates:
                rval.append(fields)
        return rval



class DataMetaFilter(Filter):
    """
    Filters a list of options on a column by a dataset metadata value.

    Type: data_meta

    When no 'from' source has been specified in the <options> tag, this will populate the options list with (meta_value, meta_value, False).
    Otherwise, options which do not match the metadata value in the column are discarded.

    Required Attributes:

        - ref: Name of input dataset
        - key: Metadata key to use for comparison
        - column: column in options to compare with (not required when not associated with input options)

    Optional Attributes:

        - multiple: Option values are multiple, split column by separator (True)
        - separator: When multiple split by this (,)

    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.ref_name = elem.get("ref", None)
        assert self.ref_name is not None, "Required 'ref' attribute missing from filter"
        d_option.has_dataset_dependencies = True
        self.key = elem.get("key", None)
        assert self.key is not None, "Required 'key' attribute missing from filter"
        self.column = elem.get("column", None)
        if self.column is None:
            assert (
                self.dynamic_option.file_fields is None and self.dynamic_option.dataset_ref_name is None
            ), "Required 'column' attribute missing from filter, when loading from file"
        else:
            self.column = self._parse_column(self.column)
        self.multiple = string_as_bool(elem.get("multiple", "False"))
        self.separator = elem.get("separator", ",")

    def get_dependency_name(self):
        return self.ref_name

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        options = list(options)
        if trans and trans.workflow_building_mode is workflow_building_modes.USE_HISTORY:
            # We're in the run form, can't possibly apply a data_meta filter.
            return options

        def _add_meta(meta_value, m):
            if isinstance(m, list):
                meta_value |= set(m)
            elif isinstance(m, dict):
                meta_value |= {f"{k},{v}" for k, v in m.items()}
            elif isinstance(m, str) and os.path.isfile(m):
                with open(m) as fh:
                    for line in fh:
                        meta_value.add(line)
            else:
                meta_value.add(m)

        def compare_meta_value(file_value, dataset_value):
            if isinstance(dataset_value, set):
                if self.multiple:
                    file_value = file_value.split(self.separator)
                    for value in dataset_value:
                        if value not in file_value:
                            return False
                    return True
                return file_value in dataset_value
            if self.multiple:
                return dataset_value in file_value.split(self.separator)
            return file_value == dataset_value

        try:
            ref = _get_ref_data(other_values, self.ref_name)
        except KeyError:  # no such dataset
            log.warning(f"could not filter by metadata: {self.ref_name} unknown")
            return copy.deepcopy(options)
        except ValueError:  # not a valid dataset
            log.warning(f"could not filter by metadata: {self.ref_name} not a data or collection parameter")
            return copy.deepcopy(options)
        # get the metadata value.
        # - for lists: (of data sets) and collections the meta data values of all
        #   elements is determined
        # - for data sets: the meta data value
        # in both cases only meta data that is set (i.e. differs from the no_value)
        # is considered
        meta_value: set[Any] = set()
        for r in ref:
            if not r.metadata.element_is_set(self.key):
                continue
            meta_val = r.metadata.get(self.key)
            if meta_val is not None:
                _add_meta(meta_value, meta_val)

        # if no meta data value could be determined just return a copy
        # of the original options
        if len(meta_value) == 0:
            return copy.deepcopy(options)

        if self.column is not None:
            column = self._column_index(self.column)
            if column is None:
                return list(options)
            rval: list[ParameterOption] = []
            for fields in options:
                if compare_meta_value(fields[column], meta_value):
                    rval.append(fields)
            return rval
        else:
            if not self.dynamic_option.columns:
                self.dynamic_option.columns = {"name": 0, "value": 1, "selected": 2}
                self.dynamic_option.largest_index = 2
            for value in meta_value:
                options.append(ParameterOption(value, value, False))
            return options


class ParamValueFilter(Filter):
    """
    Filters a list of options on a column by the value of another input.

    Type: param_value

    Required Attributes:

        - ref: Name of input value
        - column: column in options to compare with

    Optional Attributes:

        - keep: Keep columns matching value (True)
                Discard columns matching value (False)
        - ref_attribute: Period (.) separated attribute chain of input (ref) to use as value for filter

    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.ref_name = elem.get("ref", None)
        assert self.ref_name is not None, "Required 'ref' attribute missing from filter"
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter"
        self.column = self._parse_column(column)
        self.keep = string_as_bool(elem.get("keep", "True"))
        self.ref_attribute = elem.get("ref_attribute", None)
        if self.ref_attribute:
            self.ref_attribute = self.ref_attribute.split(".")
        else:
            self.ref_attribute = []

    def get_dependency_name(self):
        return self.ref_name

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        ref = other_values.get(self.ref_name, None)
        if ref is None:
            ref = []
        elif is_runtime_value(ref) and trans and trans.workflow_building_mode is workflow_building_modes.USE_HISTORY:
            # We're in the run form, can't possibly apply a param_value filter.
            return options

        # - for HDCAs the list of contained HDAs is extracted
        # - single values are transformed in a single element list
        # - remaining cases are already lists (select and data parameters with multiple=true)
        if isinstance(ref, HistoryDatasetCollectionAssociation):
            ref = ref.to_hda_representative(multiple=True)
        elif not isinstance(ref, list):
            ref = [ref]

        ref_values = []
        for r in ref:
            for ref_attribute in self.ref_attribute:
                # ref does not have attribute, so we cannot filter,
                # but other refs might have it
                if not hasattr(r, ref_attribute):
                    break
                r = getattr(r, ref_attribute)
            ref_values.append(r)
        ref_values = [str(_) for _ in ref_values]

        column = self._column_index(self.column)
        if column is None:
            return list(options)
        rval = []
        for fields in options:
            if self.keep == (fields[column] in ref_values):
                rval.append(fields)
        return rval


class UniqueValueFilter(Filter):
    """
    Filters a list of options to be unique by a column value.

    Type: unique_value

    Required Attributes:
        column: column in options to compare with
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter"
        self.column = self._parse_column(column)

    def get_dependency_name(self):
        return self.dynamic_option.dataset_ref_name

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        column = self._column_index(self.column)
        if column is None:
            return list(options)
        rval = []
        seen = set()
        for fields in options:
            if fields[column] not in seen:
                rval.append(fields)
                seen.add(fields[column])
        return rval


class MultipleSplitterFilter(Filter):
    """
    Turns a single line of options into multiple lines, by splitting a column and creating a line for each item.

    Type: multiple_splitter

    Required Attributes:
        column: column in options to compare with
    Optional Attributes:
        separator: Split column by this (,)
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.separator = elem.get("separator", ",")
        columns = elem.get("column", None)
        assert columns is not None, "Required 'column' attribute missing from filter"
        self.columns = [self._parse_column(column) for column in columns.split(",")]

    def filter_options(self, options: Sequence[ParameterOption], trans: ProvidesHistoryContext, other_values):
        columns = self._column_indices(self.columns)
        if columns is None:
            return list(options)
        rval = []
        for fields in options:
            for column in columns:
                field = fields[column]
                if isinstance(field, str):
                    for split_field in field.split(self.separator):
                        new_options = list(fields[0:column]) + [split_field] + list(fields[column + 1 :])
                        # tested in filter_multiple_splitter.xml
                        option = tuple(new_options)
                        rval.append(option)
        return rval


class AttributeValueSplitterFilter(Filter):
    """
    Filters a list of attribute-value pairs to be unique attribute names.

    Type: attribute_value_splitter

    Required Attributes:
        column: column in options to compare with
    Optional Attributes:
        pair_separator: Split column by this (,)
        name_val_separator: Split name-value pair by this ( whitespace )
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.pair_separator = elem.get("pair_separator", ",")
        self.name_val_separator = elem.get("name_val_separator", None)
        columns = elem.get("column", None)
        assert columns is not None, "Required 'column' attribute missing from filter"
        self.columns = [self._parse_column(column) for column in columns.split(",")]

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        columns = self._column_indices(self.columns)
        if columns is None:
            return list(options)
        attr_names = set()
        rval = []
        for fields in options:
            for column in columns:
                for pair in fields[column].split(self.pair_separator):
                    ary = pair.split(self.name_val_separator)
                    if len(ary) == 2:
                        name = ary[0]
                        if name not in attr_names:
                            rval.append(fields[0:column] + [name] + fields[column:])
                            attr_names.add(name)
        return rval


class AdditionalValueFilter(Filter):
    """
    Adds a single static value to an options list.

    Type: add_value

    Required Attributes:
        value: value to appear in select list
    Optional Attributes:
        name: Display name to appear in select list (value)
        index: Index of option list to add value (APPEND)
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.value = elem.get("value", None)
        assert self.value is not None, "Required 'value' attribute missing from filter"
        self.name = elem.get("name", None)
        if self.name is None:
            self.name = self.value
        self.index = elem.get("index", None)
        if self.index is not None:
            self.index = int(self.index)

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        rval = list(options)
        add_value = []
        for _ in range(self.dynamic_option.largest_index + 1):
            add_value.append("")
        value_col = self.dynamic_option.columns.get("value", 0)
        name_col = self.dynamic_option.columns.get("name", value_col)
        # Set name first, then value, in case they are the same column
        add_value[name_col] = self.name
        add_value[value_col] = self.value
        if self.index is not None:
            rval.insert(self.index, add_value)
        else:
            rval.append(add_value)
        return rval


class RemoveValueFilter(Filter):
    """
    Removes a value from an options list.

    Type: remove_value

    Required Attributes::

        value: value to remove from select list
            or
        ref: param to refer to
            or
        meta_ref: dataset to refer to
        key: metadata key to compare to

    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.value = elem.get("value", None)
        self.ref_name = elem.get("ref", None)
        self.meta_ref = elem.get("meta_ref", None)
        self.metadata_key = elem.get("key", None)
        assert (
            self.value is not None
            or self.ref_name is not None
            or (self.meta_ref is not None and self.metadata_key is not None)
        ), ValueError("Required 'value', or 'ref', or 'meta_ref' and 'key' attributes missing from filter")
        self.multiple = string_as_bool(elem.get("multiple", "False"))
        self.separator = elem.get("separator", ",")

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        from galaxy.tools.wrappers import DatasetFilenameWrapper

        if trans is not None and trans.workflow_building_mode:
            return options

        def compare_value(option_value, filter_value):
            if isinstance(filter_value, list):
                if self.multiple:
                    option_value = option_value.split(self.separator)
                    for value in filter_value:
                        if value not in option_value:
                            return False
                    return True
                return option_value in filter_value
            if self.multiple:
                return filter_value in option_value.split(self.separator)
            return option_value == filter_value

        value = self.value
        if value is None:
            if self.ref_name is not None:
                value = other_values.get(self.ref_name)
            else:
                data_ref = other_values.get(self.meta_ref)
                if isinstance(data_ref, HistoryDatasetCollectionAssociation):
                    data_ref = data_ref.to_hda_representative()
                if not isinstance(data_ref, (HistoryDatasetAssociation, DatasetFilenameWrapper)):
                    return options  # cannot modify options
                value = data_ref.metadata.get(self.metadata_key, None)
        # Default to the second column (i.e. 1) since this used to work only on options produced by the data_meta filter
        value_col = self.dynamic_option.columns.get("value", 1)
        return [option for option in options if not compare_value(option[value_col], value)]


class SortByColumnFilter(Filter):
    """
    Sorts an options list by a column

    Type: sort_by

    Required Attributes:
        column: column to sort by
    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter"
        self.column = self._parse_column(column)
        self.reverse = string_as_bool(elem.get("reverse_sort_order", "False"))

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        column = self._column_index(self.column)
        if column is None:
            return list(options)
        return sorted(options, key=lambda x: x[column], reverse=self.reverse)


class DataTableFilter(Filter):
    """
    Filters a list of options by entries present in a data table, i.e.
    option[column] needs to be in the specified data table column

    Type: data_table

    Required Attributes:

        - column: column in options to compare with
        - table_name: data table to use
        - data_table_column: data table column to use

    Optional Attributes:

        - keep: Keep options where option[column] is in the data table column (True)
                Discard columns matching value (False)

    """

    def __init__(self, d_option, elem):
        Filter.__init__(self, d_option, elem)
        self.table_name = elem.get("table_name", None)
        assert self.table_name is not None, "Required 'table_name' attribute missing from filter"
        column = elem.get("column", None)
        assert column is not None, "Required 'column' attribute missing from filter"
        self.column = self._parse_column(column)
        self.data_table_column = elem.get("data_table_column", None)
        assert self.data_table_column is not None, "Required 'data_table_column' attribute missing from filter"
        self.keep = string_as_bool(elem.get("keep", "True"))

    def filter_options(self, options, trans: ProvidesHistoryContext, other_values):
        column = self._column_index(self.column)
        if column is None:
            return list(options)
        # get column from data table, by index or column name
        entries = None
        try:
            entries = {f[int(self.data_table_column)] for f in trans.app.tool_data_tables[self.table_name].get_fields()}
        except ValueError:
            pass
        try:
            entries = {
                f[self.data_table_column] for f in trans.app.tool_data_tables[self.table_name].get_named_fields_list()
            }
        except KeyError:
            pass
        if entries is None:
            log.error(f"could not get data from column {self.data_table_column} from data_table {self.table_name}")
            return options

        rval = []
        for o in options:
            if self.keep == (o[column] in entries):
                rval.append(o)
        return rval


filter_types = dict(
    data_meta=DataMetaFilter,
    param_value=ParamValueFilter,
    static_value=StaticValueFilter,
    regexp=ValidatorFilter,
    unique_value=UniqueValueFilter,
    multiple_splitter=MultipleSplitterFilter,
    attribute_value_splitter=AttributeValueSplitterFilter,
    add_value=AdditionalValueFilter,
    remove_value=RemoveValueFilter,
    sort_by=SortByColumnFilter,
    data_table=DataTableFilter,
)


class DynamicOptions:
    """Handles dynamically generated SelectToolParameter options"""

    def __init__(self, elem: Element, tool_param):
        def load_from_parameter(from_parameter, transform_lines=None):
            if is_loading_untrusted_tools():
                # from_parameter walks Galaxy objects and transform_lines is Python
                return []
            obj = self.tool_param
            for field in from_parameter.split("."):
                obj = getattr(obj, field)
            if transform_lines:
                obj = eval(transform_lines, {"self": self, "obj": obj})
            return self.parse_file_fields(obj)

        self.tool_param = tool_param
        self.columns: dict[str, int] = {}
        self.filters = []
        self.file_fields = None
        self.largest_index = 0
        self.dataset_ref_name = None
        # True if the options generation depends on one or more other parameters
        # that are dataset inputs
        self.has_dataset_dependencies = False
        self.validators = []
        self.converter_safe = True

        # Parse the <options> tag
        self.separator = elem.get("separator", "\t")
        self.line_startswith = elem.get("startswith", None)
        data_file = elem.get("from_file", None)
        self.index_file = None
        self.missing_index_file = None
        dataset_file = elem.get("from_dataset", None)
        from_parameter = elem.get("from_parameter", None)
        self.tool_data_table_name = elem.get("from_data_table", None)
        self.from_url_options = parse_from_url_options(elem)
        # Options are defined from a data table loaded by the app
        self._tool_data_table = None
        self.elem = elem
        self.column_elem = elem.find("column")
        # Reading the data table populates self.columns
        if self.tool_data_table_name and self.tool_data_table is None:
            if self.column_elem is not None:
                # Declared columns don't depend on the table
                self.parse_column_definitions(elem)
            log.warning(
                "Tool '%s' (parameter '%s') uses data table '%s', which is not configured on this server; "
                "its options stay empty until the table is configured.",
                self.tool_param.tool.name,
                self.tool_param.name,
                self.tool_data_table_name,
            )

        # Options are defined by parsing tabular text data from a data file
        # on disk, a dataset, or the value of another parameter
        if not self.tool_data_table_name and (
            data_file is not None or dataset_file is not None or from_parameter is not None
        ):
            self.parse_column_definitions(elem)
            if data_file is not None:
                data_file = data_file.strip()
                if not os.path.isabs(data_file):
                    full_path = resolve_tool_data_file(self.tool_param.tool.app.config, data_file)
                    if full_path and os.path.exists(full_path):
                        self.index_file = data_file
                        with open(full_path) as fh:
                            self.file_fields = self.parse_file_fields(fh)
                    else:
                        self.missing_index_file = data_file
            elif dataset_file is not None:
                self.meta_file_key = elem.get("meta_file_key", None)
                self.dataset_ref_name = dataset_file
                self.has_dataset_dependencies = True
                self.converter_safe = False
            elif from_parameter is not None:
                transform_lines = elem.get("transform_lines", None)
                self.file_fields = list(load_from_parameter(from_parameter, transform_lines))

        # Load filters
        for filter_elem in elem.findall("filter"):
            self.filters.append(Filter.from_element(self, filter_elem))

        # Load Validators
        validators = validation.parse_xml_validators(self.tool_param.tool.app, elem)
        if validators:
            self.validators = validators

        if self.dataset_ref_name:
            tool_param.data_ref = self.dataset_ref_name

    @property
    def tool_data_table(self):
        if self.tool_data_table_name:
            # this is needed for the validator unit tests and should not happen in real life
            if self.tool_param.tool is None:
                return None
            tool_data_table = self.tool_param.tool.app.tool_data_tables.get(self.tool_data_table_name, None)
            if tool_data_table:
                # Column definitions are optional, but if provided override those from the table
                if self.column_elem is not None:
                    self.parse_column_definitions(self.elem)
                else:
                    self.columns = tool_data_table.columns
                # Set self.missing_index_file if the index file to
                # which the tool_data_table refers does not exist.
                if tool_data_table.missing_index_file:
                    self.missing_index_file = tool_data_table.missing_index_file
            return tool_data_table
        return None

    @property
    def columns_from_table(self) -> bool:
        return bool(self.tool_data_table_name) and self.column_elem is None

    @property
    def missing_tool_data_table_name(self):
        if not self.tool_data_table:
            return self.tool_data_table_name
        return None

    def parse_column_definitions(self, elem):
        for column_elem in elem.findall("column"):
            name = column_elem.get("name", None)
            assert name is not None, "Required 'name' attribute missing from column def"
            index = column_elem.get("index", None)
            assert index is not None, "Required 'index' attribute missing from column def"
            index = int(index)
            self.columns[name] = index
            if index > self.largest_index:
                self.largest_index = index
        assert "value" in self.columns, "Required 'value' column missing from column def"
        if "name" not in self.columns:
            self.columns["name"] = self.columns["value"]

    def parse_file_fields(self, reader):
        rval = []
        field_count = None
        for line in reader:
            if line.startswith("#") or (self.line_startswith and not line.startswith(self.line_startswith)):
                continue
            line = line.rstrip("\n\r")
            if line:
                fields = line.split(self.separator)
                if self.largest_index < len(fields):
                    if not field_count:
                        field_count = len(fields)
                    elif field_count != len(fields):
                        try:
                            name = reader.name
                        except AttributeError:
                            name = "a configuration file"
                        # Perhaps this should be an error, but even a warning is useful.
                        log.warning(
                            "Inconsistent number of fields (%i vs %i) in %s using separator %r, check line: %r",
                            field_count,
                            len(fields),
                            name,
                            self.separator,
                            line,
                        )
                    rval.append(fields)
        return rval

    def get_dependency_names(self):
        """
        Return the names of parameters these options depend on -- both data
        and other param types.
        """
        rval = []
        if self.dataset_ref_name:
            rval.append(self.dataset_ref_name)
        for filter in self.filters:
            depend = filter.get_dependency_name()
            if depend:
                rval.append(depend)
        if self.from_url_options:
            rval.extend(self.from_url_options.depends_on)
        return rval

    def get_fields(self, trans: ProvidesHistoryContext, other_values):
        if self.dataset_ref_name:
            try:
                datasets = _get_ref_data(other_values, self.dataset_ref_name)
            except KeyError:  # no such dataset
                log.warning(
                    f"Parameter {self.tool_param.name}: could not create dynamic options from_dataset: {self.dataset_ref_name} unknown"
                )
                return []
            except ValueError:  # not a valid dataset
                log.warning(
                    f"Parameter {self.tool_param.name}: could not create dynamic options from_dataset: {self.dataset_ref_name} not a data or collection parameter"
                )
                return []

            options = []
            meta_file_key = self.meta_file_key
            for dataset in datasets:
                if meta_file_key:
                    dataset = getattr(dataset.metadata, meta_file_key, None)
                    if not isinstance(dataset, MetadataFile):
                        log.warning(
                            f"The meta_file_key `{meta_file_key}` was invalid or the referred object was not a valid file type metadata!"
                        )
                        continue
                    if getattr(dataset, "purged", False) or getattr(dataset, "deleted", False):
                        log.warning(f"The metadata file inferred from key `{meta_file_key}` was deleted!")
                        continue
                if not hasattr(dataset, "get_file_name"):
                    continue
                # Ensure parsing dynamic options does not consume more than a megabyte worth memory.
                try:
                    path = dataset.get_file_name()
                    if os.path.getsize(path) < 1048576:
                        with open(path) as fh:
                            options += self.parse_file_fields(fh)
                    else:
                        # Pass just the first megabyte to parse_file_fields.
                        log.warning("Attempting to load options from large file, reading just first megabyte")
                        with open(path) as fh:
                            contents = fh.read(1048576)
                        options += self.parse_file_fields(StringIO(contents))
                except Exception as e:
                    log.warning("Could not read contents from %s: %s", dataset, str(e))
                    continue
        elif self.tool_data_table:
            options = self.tool_data_table.get_fields()
            if trans and trans.user and trans.workflow_building_mode != workflow_building_modes.ENABLED:
                options += self.get_user_options(trans.user)
        elif self.file_fields:
            options = list(self.file_fields)
        else:
            options = []
        for filter in self.filters:
            options = filter.filter_options(options, trans, other_values)
        return options

    @staticmethod
    def to_parameter_options(options):
        rval: list[ParameterOption] = []
        for option in options:
            if isinstance(option, ParameterOption):
                rval.append(option)
            else:
                if len(option) == 1:
                    rval.append(ParameterOption(option[0], option[0]))
                else:
                    rval.append(ParameterOption(*option[:3]))
        return rval

    def get_user_options(self, user: User):
        # stored metadata are key: value pairs, turn into flat lists of correct order
        fields = []
        if self.tool_data_table_name:
            hdas = user.get_user_data_tables(self.tool_data_table_name)
            by_dbkey = {}
            for hda in hdas:
                try:
                    table_entries = self.hda_to_table_entries(hda, self.tool_data_table_name)
                except Exception as e:
                    # This is a bug, `hda_to_table_entries` is not generic enough for certain loc file
                    # structures, such as for the dada2_species, which doesn't have a dbkey column
                    table_entries = {}
                    log.warning("Failed to read data table bundle entries: %s", e)
                by_dbkey.update(table_entries)
            for data_table_entry in by_dbkey.values():
                field_entry = []
                missing_columns = False
                for column_key in self.tool_data_table.columns.keys():
                    if column_key not in data_table_entry:
                        # currrent data table definition (as in self.tool_data_table)
                        # may not match against the data manager bundle.
                        # Breaking here fixes https://github.com/galaxyproject/galaxy/issues/18749.
                        missing_columns = True
                        break
                    field_entry.append(data_table_entry[column_key])
                if not missing_columns:
                    # The HDA must be appended after the columns: get_options()
                    # reads it from ``fields[-1]`` and indexes the other columns
                    # by their declared positions. Prepending shifts every
                    # column by one and leaks the HDA into the option ``value``
                    # (#22674).
                    if hda := data_table_entry.get("__hda__"):
                        field_entry.append(hda)
                    fields.append(field_entry)
        return fields

    @staticmethod
    def hda_to_table_entries(hda, table_name):
        extra_files_path = hda.extra_files_path
        path_headers = get_path_headers(None, table_name)
        entries = hda._metadata["data_tables"][table_name]
        table_entries = {}
        if isinstance(entries, dict):
            # Some data managers record a single entry as a bare dict rather than
            # a one-element list (e.g. motus); iterating that dict would yield its
            # column names. Normalize so both shapes are consumable.
            entries = [entries]
        for entry in entries:
            # Resolved paths and the HDA reference belong only to this read, never
            # to metadata that can be persisted or reused at another location.
            value = entry.copy()
            # Key entries by dbkey when the table has one; otherwise fall back to
            # the ``value`` column so tables without a dbkey column (e.g. motus,
            # dada2_species) are still consumable from a data-manager bundle.
            if entry_key := (value.get("dbkey") or value.get("value")):
                table_entries[entry_key] = value
            for header in path_headers:
                if path := value.get(header):
                    # maybe a hack, should probably pass around dataset or src id combinations ?
                    value[header] = os.path.join(extra_files_path, path)
                    value["__hda__"] = hda
        return table_entries

    def get_option_from_dataset(self, dataset):
        # TODO: we may have to pass the name/id in case there are multiple entries produced by a single dm run
        entries = self.hda_to_table_entries(dataset, self.tool_data_table_name)
        assert len(entries) == 1, "Cannot pass tool data bundle with more than 1 data entry per table"
        return next(iter(entries.values()))

    def get_fields_by_value(self, value, trans: ProvidesHistoryContext, other_values):
        """
        Return a list of fields with column 'value' matching provided value.
        """
        rval = []
        val_index = self.columns["value"]
        for fields in self.get_fields(trans, other_values):
            if fields[val_index] == value:
                rval.append(fields)
        return rval

    def get_field_by_name_for_value(self, field_name, value, trans: ProvidesHistoryContext, other_values):
        """
        Get contents of field by name for specified value.

        Each selected value resolves to a single entry. If multiple entries share a value
        the first one wins; joining their fields would produce invalid values such as
        comma separated paths.
        """
        rval = []
        if isinstance(field_name, int):
            field_index = field_name
        else:
            assert field_name in self.columns, f"Requested '{field_name}' column missing from column def"
            field_index = self.columns[field_name]
        if not isinstance(value, list):
            value = [value]
        for val in value:
            matching_fields = self.get_fields_by_value(val, trans, other_values)
            if not matching_fields:
                continue
            if len(matching_fields) > 1:
                log.warning(
                    "Found %d entries with value '%s' for field '%s', using the first one: %s",
                    len(matching_fields),
                    val,
                    field_name,
                    matching_fields[0],
                )
            rval.append(matching_fields[0][field_index])
        return rval

    def get_options(self, trans: ProvidesHistoryContext, other_values) -> Sequence[ParameterOption]:

        rval: list[ParameterOption] = []

        def to_option(values):
            if len(values) == 2:
                return ParameterOption(str(values[0]), str(values[1]), False)
            else:
                return ParameterOption(str(values[0]), str(values[1]), bool(values[2]))

        if from_url_options := self.from_url_options:
            dependency_values = from_url_dependency_values(from_url_options.depends_on, other_values)
            if dependency_values is None:
                return []
            url_context = from_url_template_context(trans, dependency_values, quote_url_value)
            json_context = from_url_template_context(trans, dependency_values, escape_json_string_value)
            url = fill_template(from_url_options.from_url, url_context)
            request_body = template_or_none(from_url_options.request_body, json_context)
            request_headers = template_or_none(from_url_options.request_headers, json_context)
            cache_key = (url, from_url_options.request_method, request_body, request_headers)
            try:
                data = trans.get_or_set_cache_value(
                    cache_key,
                    lambda: request(
                        url=url,
                        method=from_url_options.request_method,
                        data=json.loads(request_body) if request_body else None,
                        headers=json.loads(request_headers) if request_headers else None,
                        timeout=10,
                    ),
                )
            except Exception as e:
                log.warning("Fetching from url '%s' failed: %s", url, str(e))
                data = None

            if from_url_options.postprocess_expression:
                try:
                    data = do_eval(
                        from_url_options.postprocess_expression,
                        data,
                    )
                except Exception as eval_error:
                    log.warning("Failed to evaluate postprocess_expression: %s", str(eval_error))
                    data = []

            # We only support the very specific ["name", "value", "selected"] format for now.
            rval = [to_option(d) for d in data or []]
        if (
            self.file_fields is not None
            or self.tool_data_table is not None
            or self.dataset_ref_name is not None
            or self.missing_index_file
        ):
            options = self.get_fields(trans, other_values)
            value_col = self.columns["value"]
            name_col = self.columns.get("name", value_col)
            for fields in options:
                name = fields[name_col]
                value = fields[value_col]
                hda = fields[-1] if isinstance(fields[-1], HistoryDatasetAssociation) else None
                rval.append(ParameterOption(name, value, False, dataset=hda))
        else:
            for filter in self.filters:
                rval = filter.filter_options(rval, trans, other_values)
        return self.to_parameter_options(rval)

    def column_spec_to_index(self, column_spec):
        """
        Convert a column specification (as read from the config file), to an
        index. A column specification can just be a number, a column name, or
        a column alias.
        """
        # Name?
        if column_spec in self.columns:
            return self.columns[column_spec]
        # Int?
        try:
            return int(column_spec)
        except ValueError:
            raise ValueError(self._invalid_column_spec_message(column_spec)) from None

    def _invalid_column_spec_message(self, column_spec) -> str:
        where = f"in tool '{self.tool_param.tool.name}' (parameter '{self.tool_param.name}')"
        spec = f"Column specification {column_spec!r} {where}"
        available = sorted(self.columns) if self.columns else "none"
        if self.columns_from_table:
            return (
                f"{spec} is not a column of data table '{self.tool_data_table_name}'; available columns: {available}."
            )
        return f"{spec} is neither a defined <column> name (available: {available}) nor a valid integer index."


REQUEST_METHODS = Literal["GET", "POST"]


@dataclass
class FromUrlOptions:
    from_url: str
    request_method: REQUEST_METHODS
    request_body: str | None
    request_headers: str | None
    postprocess_expression: str | None
    depends_on: list[str]


def strip_or_none(maybe_string: Element | None) -> str | None:
    if maybe_string is not None:
        if maybe_string.text:
            return maybe_string.text.strip()
    return None


def parse_from_url_options(elem: Element) -> FromUrlOptions | None:
    if from_url := elem.get("from_url"):
        request_method = cast(Literal["GET", "POST"], elem.get("request_method", "GET"))
        assert request_method in get_args(REQUEST_METHODS)
        request_headers = strip_or_none(elem.find("request_headers"))
        request_body = strip_or_none(elem.find("request_body"))
        postprocess_expression = strip_or_none(elem.find("postprocess_expression"))
        depends_on = [name.strip() for name in elem.get("depends_on", "").split(",") if name.strip()]
        check_from_url_host_is_static(from_url, depends_on)
        return FromUrlOptions(
            from_url,
            request_method=request_method,
            request_headers=request_headers,
            request_body=request_body,
            postprocess_expression=postprocess_expression,
            depends_on=depends_on,
        )
    return None


def check_from_url_host_is_static(from_url: str, depends_on: list[str]) -> None:
    """Raise if a parameter listed in ``depends_on`` is used before the URL's host is complete.

    Parameter values may only fill the path, query or fragment of ``from_url``.
    Percent-encoding keeps values from adding ``/``, ``?`` or ``#``, so the host is
    complete once the template text before the first parameter placeholder reaches
    one of these after the scheme.
    """
    roots = {name.split(".")[0] for name in depends_on}
    if not roots:
        return
    alternation = "|".join(re.escape(root) for root in roots)
    # Cheetah placeholders: $name, ${name}, $(name) or $[name], where "!" (silent) and
    # "*" or "*<interval>*" (cached) may follow the "$".
    pattern = re.compile(rf"\$!?(?:\*(?:[\d.]+[smhdw]?\*)?)?[{{(\[]?\s*({alternation})\b")
    if match := pattern.search(from_url):
        prefix = from_url[: match.start()]
        after_scheme = prefix.split("://", 1)[-1]
        if not any(delimiter in after_scheme for delimiter in "/?#"):
            raise ValueError(
                f"from_url '{from_url}' uses parameter '{match.group(1)}' in the URL's scheme or host; "
                "parameter values may only be used in the path, query or fragment"
            )


def from_url_dependency_values(depends_on: list[str], other_values) -> dict[str, Any] | None:
    """Look up the value of each parameter in ``depends_on``.

    Names are resolved like the ``ref`` of a ``param_value`` filter, and ``a.b``
    looks up ``b`` inside section, conditional or repeat ``a``. A name inside a
    repeat yields the values of all repeat instances. Returns ``None`` if any
    value is unset, a runtime value, or not a plain scalar or list of scalars.
    """
    values: dict[str, Any] = {}
    for name in depends_on:
        root, *path = name.split(".")
        value = _nested_value(other_values.get(root), path)
        if isinstance(value, list):
            if not value or not all(_is_set_scalar(item) for item in value):
                return None
        elif not _is_set_scalar(value):
            return None
        values[name] = value
    return values


def _nested_value(value: Any, path: list[str]) -> Any:
    if not path:
        return value
    part, *rest = path
    if isinstance(value, dict):
        return _nested_value(value.get(part), rest)
    if isinstance(value, list):
        # Repeat state is a list of instance states; collect the value of every instance.
        collected: list[Any] = []
        for instance in value:
            instance_value = _nested_value(instance, path) if isinstance(instance, dict) else None
            if isinstance(instance_value, list) and instance_value:
                collected.extend(instance_value)
            else:
                # An empty list stays visible as None, so an unset instance is not dropped.
                collected.append(instance_value or None)
        return collected
    return None


def _is_set_scalar(value: Any) -> bool:
    # "." and ".." would be dot segments in a URL path, which clients and servers resolve,
    # moving the request outside the path the tool author wrote.
    return isinstance(value, (str, int, float)) and value not in ("", ".", "..")


def quote_url_value(value: str) -> str:
    return quote(value, safe="")


def escape_json_string_value(value: str) -> str:
    return json.dumps(value)[1:-1]


def from_url_template_context(
    trans: ProvidesHistoryContext, dependency_values: dict[str, Any], encode: Callable[[str], str]
) -> dict[str, Any]:
    """Build the template context for ``from_url``, ``request_body`` and ``request_headers``.

    The context holds the user environment (``__user__``, ``__user_id__``, ...) and the
    encoded value of each parameter in ``depends_on``. Values are strings; multiple
    values are joined with ``,``. Dotted names become nested dictionaries, so
    ``$section.param`` resolves in Cheetah.
    """
    context: dict[str, Any] = User.user_template_environment(trans.user)
    for name, value in dependency_values.items():
        items = value if isinstance(value, list) else [value]
        encoded = ",".join(encode(str(item)) for item in items)
        *parents, leaf = name.split(".")
        target = context
        for parent in parents:
            target = target.setdefault(parent, {})
        target[leaf] = encoded
    return context


def template_or_none(template: str | None, context: dict[str, Any]) -> str | None:
    if template:
        return fill_template(template, context=context)
    return None


def _get_ref_data(other_values, ref_name):
    """
    Return a flat iterable of dataset instances for ``ref_name``.

    - Raises ``KeyError`` if no such element exists.
    - Raises ``ValueError`` if the element (or any member of a list
      element) is not one of the supported types.

    Lists originating from ``multiple="true"`` data inputs may contain
    HDCAs / ``DatasetCollectionElement``s / ``CollectionAdapter``s (see
    ``DataToolParameter.from_json``); those are flattened to their
    dataset instances here so downstream filters can uniformly access
    ``.metadata`` on an HDA.

    TODO: ``DataToolParameter.from_json`` should not wrap
    items that already represent multiple datasets (HDCAs, DCEs of a
    collection) in a list.
    """
    from galaxy.tools.wrappers import (
        DatasetFilenameWrapper,
        DatasetListWrapper,
    )

    single_types = (
        DatasetFilenameWrapper,
        HistoryDatasetAssociation,
        LibraryDatasetDatasetAssociation,
    )

    def _unwrap(item):
        if isinstance(item, single_types):
            return [item]
        if isinstance(item, DatasetCollectionElement):
            return item.dataset_instances
        if isinstance(item, HistoryDatasetCollectionAssociation):
            return item.to_hda_representative(multiple=True)
        if isinstance(item, CollectionAdapter):
            return item.dataset_instances
        raise ValueError

    ref = other_values[ref_name]
    if isinstance(ref, single_types):
        return [ref]
    if isinstance(ref, DatasetCollectionElement):
        return ref.dataset_instances
    if isinstance(ref, HistoryDatasetCollectionAssociation):
        return ref.to_hda_representative(multiple=True)
    if isinstance(ref, CollectionAdapter):
        return ref.dataset_instances
    if isinstance(ref, (list, DatasetListWrapper)):
        flattened: list = []
        for item in ref:
            if item is None:
                continue
            flattened.extend(_unwrap(item))
        return flattened
    if is_runtime_value(ref):
        return []
    raise ValueError
