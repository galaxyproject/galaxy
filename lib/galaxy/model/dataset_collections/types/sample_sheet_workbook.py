from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from typing import (
    Any,
    cast,
    Literal,
    Protocol,
    TYPE_CHECKING,
    TypeGuard,
    Union,
)

from openpyxl import Workbook
from openpyxl.styles.protection import Protection
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import (
    BaseModel,
    Field,
)

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model.dataset_collections.rule_target_columns import (
    column_titles_to_headers,
    HeaderColumn,
    InferredColumnMapping,
    ParsedColumn,
)
from galaxy.model.dataset_collections.rule_target_models import (
    ColumnTarget,
    COMMON_COLUMN_TARGETS,
    RuleBuilderMappingTargetKey,
    target_model_by_type,
)
from galaxy.model.dataset_collections.workbook_util import (
    add_extra_column_help_as_new_sheet,
    add_instructions_to_sheet,
    Base64StringT,
    cell_value_to_text,
    ContentTypeMessage,
    CsvDialectInferenceMessage,
    ExtraColumnsHelpConfiguration,
    format_cell_as_text,
    format_column_as_text,
    freeze_header_row,
    HasHelp,
    HelpConfiguration,
    index_to_excel_column,
    load_workbook_from_base64,
    make_headers_bold,
    parse_format_messages,
    read_data_rows,
    ReadOnlyWorkbook,
    set_column_width,
)
from galaxy.tool_util_models.sample_sheet import SampleSheetColumnValueT
from galaxy.util import (
    string_as_bool,
    string_as_bool_or_none,
)
from .sample_sheet_util import SampleSheetColumnDefinitionModel

if TYPE_CHECKING:
    from galaxy.model import (
        DatasetCollection,
        DatasetCollectionElement,
    )


class DatasetCollectionElementLike(Protocol):
    id: int
    element_identifier: str


class DatasetCollectionLike(Protocol):
    id: int
    collection_type: str
    elements: list[DatasetCollectionElementLike]


# mypy doesn't recognize "str" and "Mapped[str]" as compatible type signatures,
# is there a better way to interface out these model objects?
AnyDatasetCollectionElement = Union["DatasetCollectionElement", DatasetCollectionElementLike]
AnyDatasetCollection = Union["DatasetCollection", DatasetCollectionLike]


DEFAULT_TITLE = "Sample Sheet for Galaxy"
URI_HELP = "The URL/URI for the target file."

PrefixRowValuesT = list[list[SampleSheetColumnValueT]]
InternalSampleSheetColumnValueT = Union[SampleSheetColumnValueT, "ModelObjectPrefixValue"]
InternalPrefixRowValuesT = list[list[InternalSampleSheetColumnValueT]]

CreateTitleField = Field(
    DEFAULT_TITLE,
    title="Title of the workbook to generate",
    description="A short title to give the workbook.",
)

ColumnDefinitionsField: list[SampleSheetColumnDefinitionModel] = Field(
    ...,
    title="Column Descriptions",
    description="A description of the columns expected in the workbook after the first columns described by 'prefix_columns_type'",
)

WorkbookContentField: Base64StringT = Field(
    ...,
    title="Workbook Content (Base 64 encoded)",
    description="The workbook content (the contents of the xlsx file) that have been base64 encoded.",
)
PrefixRowsField: PrefixRowValuesT | None = Field(
    None,
    title="Prefix sample sheet values",
    description="An area to pre-populate URIs, etc...",
)

SampleSheetCollectionType = Literal[
    "sample_sheet", "sample_sheet:paired", "sample_sheet:paired_or_unpaired", "sample_sheet:record"
]

ParsedRow = dict[str, SampleSheetColumnValueT]
ParsedRows = list[ParsedRow]

AnyLogMessage = InferredColumnMapping | ContentTypeMessage | CsvDialectInferenceMessage

SampleSheetParseLog = list[AnyLogMessage]


class ParsedWorkbook(BaseModel):
    rows: ParsedRows
    # extra columns contained in the supplied workbook that have relevant Galaxy metadata
    # maybe should be thought of as "suffix_columns" since they are after the prefix columns
    # and user-defined columns.
    extra_columns: list[ParsedColumn]
    parse_log: SampleSheetParseLog


class CreateWorkbookRequest(BaseModel):
    title: str = CreateTitleField
    collection_type: SampleSheetCollectionType
    prefix_columns_type: Literal["URI"] = "URI"
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField
    prefix_values: PrefixRowValuesT | None = None


@dataclass
class CreateWorkbookRequestForCollection:
    title: str
    dataset_collection: AnyDatasetCollection
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField


class CreateWorkbook(BaseModel):
    title: str = CreateTitleField
    collection_type: SampleSheetCollectionType
    prefix_columns_type: Literal["URI", "ModelObjects"] = "URI"
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField
    prefix_values: InternalPrefixRowValuesT | None = None


@dataclass
class CreateWorkbookForCollection:
    title: str
    dataset_collection: AnyDatasetCollection
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField


class ParseWorkbook(BaseModel):
    collection_type: SampleSheetCollectionType
    prefix_columns_type: Literal["URI", "ModelObjects"] = "URI"
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField
    content: str = WorkbookContentField


@dataclass
class ParseWorkbookForCollection:
    dataset_collection: AnyDatasetCollection
    column_definitions: list[SampleSheetColumnDefinitionModel] = ColumnDefinitionsField
    content: str = WorkbookContentField


AnyParseWorkbook = ParseWorkbook | ParseWorkbookForCollection


INSTRUCTIONS = [
    "Use this spreadsheet to describe your samples. For each sample (i.e. each file), ensure all the labeled columns are specified and correct.",
    "If you're using Google Sheets, data validation will be applied automatically - just make sure no cell values have a red mark indicating they are invalid.",
    "If you're using Microsft Excel, it is best to run data validation after you've completed filling out this sheet. This can be done by clicking on 'Data' > 'Data Validation' > 'Circle Invalid Data'.",
    "Once data entry is complete, drop this file back into Galaxy to finish creating a sample sheet collection for your inputs.",
]

# the first columns are very different based on what we're creating here, TODO write instructions
# for each collection type
INSTRUCTIONS_BY_COLLECTION_TYPE: dict[SampleSheetCollectionType, list[str]] = cast(
    dict[SampleSheetCollectionType, list[str]],
    {
        "sample_sheet": INSTRUCTIONS,
        "sample_sheet:paired": INSTRUCTIONS,
        "sample_sheet:paired_or_unpaired": INSTRUCTIONS,
        "sample_sheet:record": INSTRUCTIONS,
    },
)

EXTRA_COLUMN_INSTRUCTIONS = [
    "Extra metadata for the uploaded datasets can be specified by just adding columns with special headers to the sheet.",
    "These columns must be added *AFTER* the columns defined in the sample sheet.",
    "The list of column metadata type appears in this sheet and example column names are provided.",
]


def parse_workbook(payload: ParseWorkbook) -> ParsedWorkbook:
    workbook: ReadOnlyWorkbook = load_workbook_from_base64(payload.content)
    parse_log: SampleSheetParseLog = []
    parse_log.extend(parse_format_messages(workbook))
    extra_columns, inferred_columns_log = _read_extra_column_headers(workbook, payload)
    parse_log.extend(inferred_columns_log)
    rows = _load_row_data(workbook, payload, inferred_columns_log)
    _match_rows_to_column_types(workbook, rows, payload)
    return ParsedWorkbook(
        rows=rows,
        extra_columns=[c.parsed_column for c in extra_columns],
        parse_log=parse_log,
    )


def _match_rows_to_column_types(workbook: ReadOnlyWorkbook, rows: ParsedRows, payload: AnyParseWorkbook) -> None:
    """Give both kinds of workbook the same row values for the same sheet.

    An Excel file holds typed cells, so the cells of its text columns are turned
    into text. Those are the URI and element identifier columns, the extra
    metadata columns and the ``string`` and ``element_identifier`` columns, so a
    sample named ``1`` is the same identifier from an Excel file as from a text
    file. The cells of ``int``, ``float`` and ``boolean`` columns are read by
    ``_typed_column_value``. Empty cells are not made to agree: they stay ``None``
    from an Excel file, and from a text file they are ``""``, or false in a
    required ``boolean`` column.

    Boolean text that is neither true nor false stays text in an Excel file, for
    validation to report, and is false in a text file.
    """
    boolean_from_text = _boolean_from_excel_text if workbook.typed else _boolean_from_text_file_text
    typed_columns = {c.name: c for c in payload.column_definitions if not _is_text_column(c)}
    for row in rows:
        for column_name, value in row.items():
            column_definition = typed_columns.get(column_name)
            if column_definition is None:
                row[column_name] = cell_value_to_text(value)
            else:
                row[column_name] = _typed_column_value(value, column_definition, boolean_from_text)


_NUMBER_COLUMN_TYPES = ("int", "float")
_TYPED_COLUMN_TYPES = (*_NUMBER_COLUMN_TYPES, "boolean")


def _is_text_column(column_definition: SampleSheetColumnDefinitionModel) -> bool:
    return column_definition.type not in _TYPED_COLUMN_TYPES


def _is_cell_of_column_type(value: Any, column_type: str) -> TypeGuard[int | float | bool]:
    """Whether an Excel file stored ``value`` as a number for a number column or a boolean for a boolean column."""
    # A boolean is an ``int`` to Python but not to a sample sheet.
    if isinstance(value, bool):
        return column_type == "boolean"
    return column_type in _NUMBER_COLUMN_TYPES and isinstance(value, (int, float))


def _typed_column_value(
    value: Any,
    column_definition: SampleSheetColumnDefinitionModel,
    boolean_from_text: Callable[[str, bool], bool | None],
) -> SampleSheetColumnValueT:
    """Return the value of a cell in an ``int``, ``float`` or ``boolean`` column.

    A number in a number column or a boolean in a ``boolean`` column of an Excel
    file is returned as it is, for validation to check, except that a whole
    float in an ``int`` column becomes an integer. Anything else is text, or is
    turned into it, and then into the column's type: that is every cell of a
    text file, a number stored as text in an Excel file, and a 1 or 0 in a
    ``boolean`` column of an Excel file. Text that is not of the column's type,
    such as a date or a boolean in a number column, is returned as text so
    validation can report it. So is ``NaN`` or an infinite number, which JSON
    would turn into ``null``.
    """
    column_type = column_definition.type
    if column_type == "int" and isinstance(value, float) and value.is_integer():
        # A whole number that the Excel file stored as a float, such as 3.0.
        return int(value)
    if _is_cell_of_column_type(value, column_type):
        return value
    text = cell_value_to_text(value)
    if not text and column_definition.optional:
        return text
    try:
        if column_type == "int":
            return int(text or "")
        elif column_type == "float":
            number = float(text or "")
            return number if isfinite(number) else text
        else:
            return boolean_from_text(text or "", column_definition.optional)
    except ValueError:
        # TODO: capture this and log it.
        return text


def _boolean_from_text_file_text(text: str, optional: bool) -> bool | None:
    """Read a boolean cell of a text file, where any text that is not true or none is false.

    It is not made to agree with ``_boolean_from_excel_text``, so that sheets which
    load keep loading: a 1 in an optional column is false here.
    """
    boolean: bool | None = string_as_bool_or_none(text) if optional else string_as_bool(text)
    return boolean


_TRUE_TEXT = ("true", "yes", "on", "1")
_FALSE_TEXT = ("false", "no", "off", "0")
_NONE_TEXT = ("none", "null")


def _boolean_from_excel_text(text: str, optional: bool) -> bool | None:
    """Read a boolean cell of an Excel file that holds text or a number, raising ``ValueError`` for other text."""
    normalized_text = text.strip().lower()
    if normalized_text in _TRUE_TEXT:
        return True
    if normalized_text in _FALSE_TEXT:
        return False
    if optional and normalized_text in _NONE_TEXT:
        return None
    raise ValueError(f"Not a boolean: {text}")


def _read_extra_column_headers(
    workbook: ReadOnlyWorkbook, payload: AnyParseWorkbook
) -> tuple[list[HeaderColumn], list[InferredColumnMapping]]:
    required_prefix_columns = prefix_columns(payload)
    required_column_names = [c.name for c in required_prefix_columns] + [c.name for c in payload.column_definitions]
    num_required_columns = len(required_column_names)
    column_titles = workbook.column_titles()
    extra_headers = column_titles[num_required_columns:]
    return column_titles_to_headers(extra_headers, column_offset=num_required_columns)


def parse_workbook_for_collection(payload: ParseWorkbookForCollection) -> ParsedWorkbook:
    workbook = load_workbook_from_base64(payload.content)
    parse_log: SampleSheetParseLog = []
    parse_log.extend(parse_format_messages(workbook))
    rows = _load_row_data(workbook, payload, [])
    _match_rows_to_column_types(workbook, rows, payload)
    return ParsedWorkbook(rows=rows, extra_columns=[], parse_log=parse_log)


# a base64 version of this so we can do short get URLs with real links in the API.
def generate_workbook_from_request(payload: CreateWorkbookRequest) -> Workbook:
    column_definitions = payload.column_definitions

    prefix_values = None
    if payload.prefix_values:
        prefix_values = payload.prefix_values

    create_object = CreateWorkbook(
        collection_type=payload.collection_type,
        title=payload.title,
        prefix_columns_type=payload.prefix_columns_type,
        prefix_values=prefix_values,
        column_definitions=column_definitions,
    )
    return generate_workbook(create_object)


def generate_workbook_from_request_for_collection(payload: CreateWorkbookRequestForCollection) -> Workbook:
    column_definitions = payload.column_definitions
    create_object = CreateWorkbookForCollection(
        title=payload.title,
        dataset_collection=payload.dataset_collection,
        column_definitions=column_definitions,
    )
    return generate_workbook_for_collection(create_object)


class ModelObjectPrefixValue(BaseModel):
    model_class: Literal["DatasetCollectionElement"]
    element_id: int
    element_identifier: str

    @staticmethod
    def from_dataset_collection_element(dce: AnyDatasetCollectionElement) -> "ModelObjectPrefixValue":
        return ModelObjectPrefixValue(
            model_class="DatasetCollectionElement",
            element_id=dce.id,
            element_identifier=dce.element_identifier,
        )


def generate_workbook(payload: CreateWorkbook) -> Workbook:
    prefix_column_types = payload.prefix_columns_type
    collection_type = payload.collection_type
    instructions = INSTRUCTIONS_BY_COLLECTION_TYPE[collection_type]

    # Create a workbook and select the active worksheet
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = payload.title

    column_definitions = payload.column_definitions
    the_prefix_columns = prefix_columns(payload)
    num_initial_columns = len(the_prefix_columns)
    headers: list[HasHelp] = [c.has_help for c in the_prefix_columns] + [
        HasHelp(cd.name, cd.description or "") for cd in column_definitions
    ]
    worksheet.append([h.title for h in headers])
    make_headers_bold(worksheet, headers)

    for index, header in enumerate(headers):
        if "URI" in header.title:
            width = 80
        else:
            width = 20
        set_column_width(worksheet, index, width)

    text_column_indexes = list(range(num_initial_columns)) + [
        num_initial_columns + index
        for index, column_definition in enumerate(column_definitions)
        if _is_text_column(column_definition)
    ]
    for index in text_column_indexes:
        format_column_as_text(worksheet, index)

    _add_prefix_column_validations(payload, worksheet)
    freeze_header_row(worksheet)

    for index, column_definition in enumerate(column_definitions):
        validation: DataValidation | None = None
        if column_definition.type == "int":
            validation = DataValidation(type="whole", allow_blank=True)
            # TODO: operator="between", formula1="1", formula2="1000"
        elif column_definition.type == "float":
            validation = DataValidation(type="decimal", allow_blank=True)
            # TODO: operator="between", formula1="1", formula2="1000"
        elif column_definition.type == "boolean":
            column_str = index_to_excel_column(index + num_initial_columns)
            validation = DataValidation(
                type="custom",
                formula1=f"OR({column_str}2=TRUE, {column_str}2=FALSE)",
                showDropDown=False,
                allow_blank=True,
            )

            dropdown_validation = DataValidation(
                type="list", formula1='"TRUE,FALSE"', showDropDown=False, allow_blank=True
            )
            _add_validation(index_to_excel_column(index + num_initial_columns), dropdown_validation, worksheet)
        elif column_definition.restrictions:
            list_as_formula = ",".join([str(r) for r in column_definition.restrictions])
            validation = DataValidation(
                type="list", formula1=f'"{list_as_formula}"', showDropDown=False, allow_blank=True
            )
            validation.prompt = "Please select from the list"

        if validation:
            validation.error = "Invalid input"
            validation.errorTitle = "Error"
            validation.promptTitle = column_definition.name
            _add_validation(index_to_excel_column(index + num_initial_columns), validation, worksheet)

    help_configuration = HelpConfiguration(
        instructions=instructions,
        columns=headers,
        text_width=50,
        column_width=50,
    )
    add_instructions_to_sheet(
        worksheet,
        help_configuration,
    )

    prefix_rows = payload.prefix_values or []
    prefix_rows_offset = 2  # header + 1-index-ed data structure
    for row_index, row in enumerate(prefix_rows):
        for column_index, col_value in enumerate(row):
            if isinstance(col_value, ModelObjectPrefixValue):
                col_value = col_value.element_identifier
            cell = worksheet.cell(row=row_index + prefix_rows_offset, column=column_index + 1, value=col_value)
            if column_index in text_column_indexes:
                format_cell_as_text(cell)

    if prefix_column_types == "ModelObjects":
        model_object_prefix_values = cast(list[ModelObjectPrefixValue], payload.prefix_values)
        _lock_sheet_for_existing_collection(worksheet, model_object_prefix_values, column_definitions)

        # Add another worksheet - is this what caused "corruption"?
        # additional_worksheet = workbook.create_sheet(title="Internal Galaxy Tracking (do not edit)")

    if prefix_column_types != "ModelObjects":
        extra_column_configuration = ExtraColumnsHelpConfiguration(
            EXTRA_COLUMN_INSTRUCTIONS, text_width=50, column_targets=COMMON_COLUMN_TARGETS
        )
        add_extra_column_help_as_new_sheet(workbook, extra_column_configuration)
    return workbook


def generate_workbook_for_collection(payload: CreateWorkbookForCollection) -> Workbook:
    input_collection_type = payload.dataset_collection.collection_type
    sample_sheet_collection_type = _list_to_sample_sheet_collection_type(input_collection_type)

    prefix_values: list[list[ModelObjectPrefixValue]] = []
    for element in payload.dataset_collection.elements:
        prefix_values.append([ModelObjectPrefixValue.from_dataset_collection_element(element)])

    create_workbook = CreateWorkbook(
        title=payload.title,
        collection_type=sample_sheet_collection_type,
        prefix_columns_type="ModelObjects",
        column_definitions=payload.column_definitions,
        prefix_values=prefix_values,
    )
    return generate_workbook(create_workbook)


@dataclass
class FetchPrefixColumn:
    type: RuleBuilderMappingTargetKey
    title: str  # user facing
    # e.g. for paired data will have two columns of URIs, record types maybe have any number
    # and after dataset hash may have multiples of those also
    type_index: int

    @property
    def name(self):
        if self.type_index == 0:
            return self.type
        else:
            return f"{self.type}_{self.type_index}"

    @property
    def help(self) -> str:
        column_target = _prefix_column_to_column_target(self)
        return column_target.help if column_target.help else ""

    @property
    def has_help(self):
        return HasHelp(title=self.title, help=self.title)


def prefix_columns(payload: CreateWorkbook | AnyParseWorkbook) -> list[FetchPrefixColumn]:
    if isinstance(payload, (CreateWorkbook, ParseWorkbook)):
        collection_type = payload.collection_type
        columns_type = payload.prefix_columns_type
    elif isinstance(payload, ParseWorkbookForCollection):
        list_collection_type = payload.dataset_collection.collection_type
        collection_type = _list_to_sample_sheet_collection_type(list_collection_type)
        columns_type = "ModelObjects"

    def uri_column(column_title: str, type_index: int = 0) -> FetchPrefixColumn:
        return FetchPrefixColumn(
            type="url",
            title=column_title,
            type_index=type_index,
        )

    def element_identifier_column() -> FetchPrefixColumn:
        return FetchPrefixColumn(
            type="list_identifiers",
            title="Element identifier",
            type_index=0,
        )

    if columns_type == "URI":
        if collection_type == "sample_sheet":
            columns = [uri_column("URI"), element_identifier_column()]
        elif collection_type == "sample_sheet:paired":
            columns = [uri_column("URI 1 (forward)"), uri_column("URI 2 (reverse)", 1), element_identifier_column()]
        elif collection_type == "sample_sheet:paired_or_unpaired":
            columns = [
                uri_column("URI 1 (forward if paired)"),
                uri_column("URI 2 (optional - reverse if paired)", 1),
                element_identifier_column(),
            ]
        else:
            raise NotImplementedError()
    elif columns_type == "ModelObjects":
        columns = [
            # override help?
            # "Element identifier of existing Galaxy collection, do not edit this value."
            FetchPrefixColumn(type="list_identifiers", title="Element Identifier", type_index=0)
        ]
    else:
        raise NotImplementedError("Unknown and unimplemented columns type encountered {columns_type}")
    return columns


def prefix_column_names(payload: CreateWorkbook | AnyParseWorkbook) -> list[str]:
    return [c.title for c in prefix_columns(payload)]


def prefix_column_counts(payload: CreateWorkbook) -> int:
    return len(prefix_columns(payload))


def _add_prefix_column_validations(payload: CreateWorkbook, worksheet: Worksheet):
    prefix_column_types = payload.prefix_columns_type
    if prefix_column_types == "URI":
        for i in range(prefix_column_counts(payload)):
            # Add data validation for "URI" column
            # We cannot assume http/https since drs, gxfiles, etc... are all fine
            uri_validation = DataValidation(type="custom", formula1='=ISNUMBER(FIND("://", E2))', allow_blank=True)
            uri_validation.error = "Invalid URI"
            uri_validation.errorTitle = "Error"
            uri_validation.showErrorMessage = True
            _add_validation(index_to_excel_column(i), uri_validation, worksheet)
    elif prefix_column_types == "ModelObjects":
        # these should be locked identifiers, no need to validate?
        # excel online prevents editing these but Google Sheets allows.
        pass
    else:
        raise NotImplementedError("Unknown and unimplemented columns type encountered {columns_type}")


def _lock_sheet_for_existing_collection(
    worksheet: Worksheet,
    prefix_values: list[ModelObjectPrefixValue],
    column_definitions: list[SampleSheetColumnDefinitionModel],
) -> None:
    worksheet.protection.sheet = True
    for column_prefix_index in range(len(column_definitions)):
        for row_prefix_index in range(len(prefix_values)):
            sheet_column_prefix_index = column_prefix_index + 1  # advance one column for the element identifier
            sheet_row_prefix_index = row_prefix_index + 1  # advance one column for column headers
            # advance one more for 1-based indices in format
            cell = worksheet.cell(sheet_row_prefix_index + 1, sheet_column_prefix_index + 1)
            cell.protection = Protection(locked=False)
            if _is_text_column(column_definitions[column_prefix_index]):
                format_cell_as_text(cell)


def _add_validation(column: str, data_validation: DataValidation, worksheet: Worksheet):
    worksheet.add_data_validation(data_validation)
    data_validation.add(f"{column}2:{column}1048576")


def _load_row_data(
    workbook: ReadOnlyWorkbook, payload: AnyParseWorkbook, extra_columns: list[InferredColumnMapping]
) -> ParsedRows:
    rows: ParsedRows = []

    the_prefix_columns = prefix_columns(payload)
    column_names = [c.name for c in the_prefix_columns] + [c.name for c in payload.column_definitions]
    # Extra columns keep their own position, so a column with an unrecognized title
    # between them is skipped instead of shifting the values of the columns after it.
    column_names_by_index = dict(enumerate(column_names))
    for extra_column in extra_columns:
        column_names_by_index[extra_column.column_index] = extra_column.parsed_column.name
    data_rows = read_data_rows(
        workbook,
        max(column_names_by_index) + 1,
        identifying_column_indexes=range(len(column_names)),
        required_column_index=0,
        required_column_title=the_prefix_columns[0].title,
    )
    for row in data_rows:
        parsed_row: ParsedRow = {}
        for column_index, column_name in column_names_by_index.items():
            if column_index < len(row):
                parsed_row[column_name] = row[column_index]
        rows.append(parsed_row)
    return rows


SAMPLE_SHEET_COLLECTION_TYPES: set[SampleSheetCollectionType] = {
    "sample_sheet",
    "sample_sheet:paired",
    "sample_sheet:paired_or_unpaired",
    "sample_sheet:record",
}


def _list_to_sample_sheet_collection_type(input_collection_type: str) -> SampleSheetCollectionType:
    """Convert list collection types to corresponding sample_sheet collection types.

    Converts list types to sample_sheet types (e.g., list:paired -> sample_sheet:paired).
    Passes through existing sample_sheet types unchanged.
    """
    # Pass through existing sample_sheet types unchanged
    if input_collection_type in SAMPLE_SHEET_COLLECTION_TYPES:
        return input_collection_type

    # Convert list types to sample_sheet types
    if input_collection_type == "list":
        return "sample_sheet"
    elif input_collection_type == "list:paired":
        return "sample_sheet:paired"
    elif input_collection_type == "list:paired_or_unpaired":
        return "sample_sheet:paired_or_unpaired"
    elif input_collection_type == "list:record":
        raise NotImplementedError("Work in progress, this has not been implemented yet")
    else:
        raise RequestParameterInvalidException(
            f"Invalid collection type for sample sheet workbook generation {input_collection_type}"
        )


def _sample_sheet_to_list_collection_type(input_collection_type: str) -> str:
    """Convert sample_sheet collection types to corresponding list collection types.

    Converts sample_sheet types to list types (e.g., sample_sheet:paired -> list:paired).
    """
    if input_collection_type == "sample_sheet":
        return "list"
    elif input_collection_type == "sample_sheet:paired":
        return "list:paired"
    elif input_collection_type == "sample_sheet:paired_or_unpaired":
        return "list:paired_or_unpaired"
    elif input_collection_type == "sample_sheet:record":
        return "list:record"
    else:
        raise RequestParameterInvalidException(
            f"Invalid collection type for sample sheet conversion: {input_collection_type}"
        )


def _prefix_column_to_column_target(column_header: FetchPrefixColumn) -> ColumnTarget:
    return target_model_by_type(column_header.type)
