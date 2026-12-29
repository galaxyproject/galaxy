"""Shared code for working with workbook data.

Module was developed for sample sheet work but extracted for reuse with fetch
workbooks.
"""

import base64
from collections.abc import (
    Collection,
    Generator,
    Iterator,
    Mapping,
)
from csv import (
    Dialect,
    reader,
    Sniffer,
)
from dataclasses import dataclass
from datetime import (
    date,
    datetime,
    time,
    timedelta,
)
from io import (
    BytesIO,
    StringIO,
)
from textwrap import wrap
from typing import (
    Any,
    Literal,
    Protocol,
)

from openpyxl import (
    load_workbook,
    Workbook,
)
from openpyxl.cell.cell import Cell
from openpyxl.styles import Font
from openpyxl.styles.numbers import FORMAT_TEXT
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model.dataset_collections.rule_target_models import (
    ColumnTarget,
)
from galaxy.util import (
    CHUNK_SIZE,
    iter_start_of_line,
)

Base64StringT = str


def freeze_header_row(worksheet: Worksheet) -> None:
    worksheet.freeze_panes = "A2"


def make_headers_bold(worksheet: Worksheet, headers: list) -> None:
    for index in range(len(headers)):
        make_bold(worksheet, 1, index)


def make_bold(worksheet: Worksheet, row: int, column: int):
    """Make the target cell bold in the specified worksheet."""
    bold_font = Font(bold=True)
    worksheet[f"{index_to_excel_column(column)}{row}"].font = bold_font


def index_to_excel_column(index: int) -> str:
    """Converts a numeric index (0-based) into an Excel column label."""
    if index < 0:
        raise ValueError("Index must be 0 or greater")

    column_label = ""
    while index >= 0:
        column_label = chr(index % 26 + 65) + column_label
        index = index // 26 - 1  # Move to the next "digit" in base-26, adjusting for zero-based indexing

    return column_label


def uri_data_validation(column: str) -> DataValidation:
    # Add data validation for "URI" column
    # We cannot assume http/https since drs, gxfiles, etc... are all fine
    uri_validation = DataValidation(type="custom", formula1=f'=ISNUMBER(FIND("://", {column}2))', allow_blank=True)
    uri_validation.error = "Invalid URI"
    uri_validation.errorTitle = "Error"
    uri_validation.showErrorMessage = True
    return uri_validation


def add_column_validation(column: str, data_validation: DataValidation, worksheet: Worksheet):
    data_validation.add(f"{column}2:{column}1048576")
    worksheet.add_data_validation(data_validation)


def set_column_width(worksheet: Worksheet, column_index: int, width: int):
    worksheet.column_dimensions[index_to_excel_column(column_index)].width = width


def format_column_as_text(worksheet: Worksheet, column_index: int) -> None:
    """Have spreadsheet programs keep what is typed in this column as text.

    Without it a sample named ``001`` is stored as the number 1 and ``1-2`` as a
    date. The format is set on the column, not on its cells, so the sheet gains
    no rows. A cell that is written or styled on its own does not take the
    column's format and needs ``format_cell_as_text``.
    """
    worksheet.column_dimensions[index_to_excel_column(column_index)].number_format = FORMAT_TEXT


def format_cell_as_text(cell: Cell) -> None:
    cell.number_format = FORMAT_TEXT


KnownContentTypes = Literal[
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/csv",
    "text/tab-separated-values",
    "text/plain",
]


class ReadOnlyWorkbook(Protocol):
    typed: bool
    content_type: KnownContentTypes

    def column_titles(self) -> list[str]:
        """Return the column titles from the first (or only) worksheet."""

    def iter_rows(self, num_columns: int) -> Generator[tuple[Any, ...], None, None]:
        """Iterate over the rows in the first (or only) worksheet, returning tuples of values."""

    def iter_numbered_rows(self, num_columns: int) -> Iterator[tuple[int, tuple[Any, ...]]]:
        """Iterate over the rows as ``iter_rows`` does, each with its row number counted from 1.

        Rows holding no values may be left out.
        """
        return enumerate(self.iter_rows(num_columns), start=1)


class ExcelReadOnlyWorkbook(ReadOnlyWorkbook):
    """A protocol for a read-only workbook, used to ensure compatibility with load_workbook."""

    typed: bool = True
    content_type: Literal["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"] = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    def __init__(self, workbook: Workbook):
        """Initialize the read-only workbook."""
        self._workbook = workbook

    def column_titles(self) -> list[str]:
        """Return the column titles from the first worksheet."""
        return read_column_header_titles(self._workbook.active)

    def iter_rows(self, num_columns: int) -> Generator[tuple[Any, ...], None, None]:
        """Iterate over the rows in the first worksheet, returning tuples of values."""
        return self._workbook.active.iter_rows(max_col=num_columns, values_only=True)

    def iter_numbered_rows(self, num_columns: int) -> Iterator[tuple[int, tuple[Any, ...]]]:
        """Iterate over the rows holding a value in the first ``num_columns`` columns of the first worksheet.

        This reads the cells the worksheet already holds. ``iter_rows`` visits every row
        up to the last formatted one and creates a cell for each position on the way, so
        a nearly empty sheet with one cell far down is expensive to read through it.
        """
        values_by_row: dict[int, dict[int, Any]] = {}
        for (row_number, column_number), cell in self._workbook.active._cells.items():
            if column_number <= num_columns and cell.value is not None:
                values_by_row.setdefault(row_number, {})[column_number] = cell.value
        for row_number in sorted(values_by_row):
            values = values_by_row[row_number]
            yield row_number, tuple(values.get(column_number) for column_number in range(1, num_columns + 1))


class CsvDialect(BaseModel):
    delimiter: str
    quote_character: str | None
    double_quote: bool
    skip_initial_space: bool
    line_terminator: str
    escape_character: str | None

    @staticmethod
    def from_csv_dialect(dialect: type[Dialect]) -> "CsvDialect":
        """Create a CsvDialect from a csv.Sniffer dialect."""
        return CsvDialect(
            delimiter=dialect.delimiter,
            quote_character=dialect.quotechar,
            double_quote=dialect.doublequote,
            skip_initial_space=dialect.skipinitialspace,
            line_terminator=dialect.lineterminator,
            escape_character=dialect.escapechar,
        )


class ContentTypeMessage(BaseModel):
    message: str
    content_type: str


class CsvDialectInferenceMessage(BaseModel):
    message: str
    dialect: CsvDialect


SNIFF_SAMPLE_SIZE = 1024
# Spaces and quotes inside cells must not be taken for a delimiter.
SNIFF_DELIMITERS = "\t,;"


def _sniff_sample(file_like: StringIO) -> str:
    """Return whole lines from the start of ``file_like`` adding up to at least ``SNIFF_SAMPLE_SIZE`` characters.

    The sniffer only accepts a delimiter that every sampled line contains equally often,
    so the sample must not end in a partial line. A line is read up to ``CHUNK_SIZE``
    characters; a longer line ends the sample there. Blank lines are left out, since a
    line of only spaces holds no delimiter at all.
    """
    lines: list[str] = []
    size = 0
    for line in iter_start_of_line(file_like, CHUNK_SIZE):
        if line.strip():
            lines.append(line)
            size += len(line)
        if size >= SNIFF_SAMPLE_SIZE or not line.endswith("\n"):
            break
    return "".join(lines)


class CsvReaderReadOnlyWorkbook(ReadOnlyWorkbook):
    typed: bool = False
    content_type: KnownContentTypes

    def __init__(self, file_like: StringIO):
        """Initialize the read-only workbook."""
        self._file_like = file_like

        dialect = Sniffer().sniff(_sniff_sample(self._file_like), delimiters=SNIFF_DELIMITERS)
        self._file_like.seek(0)
        self._dialect = dialect
        if self._dialect.delimiter == "\t":
            self.content_type = "text/tab-separated-values"
        elif self._dialect.delimiter == ",":
            self.content_type = "text/csv"
        else:
            self.content_type = "text/plain"

    @property
    def dialect(self) -> CsvDialect:
        """Return the CSV dialect used by this workbook."""
        return CsvDialect.from_csv_dialect(self._dialect)

    def column_titles(self) -> list[str]:
        titles = next(reader(self._file_like, self._dialect))
        self._file_like.seek(0)  # Reset the file pointer after reading
        return titles

    def iter_rows(self, num_columns: int) -> Generator[tuple[Any, ...], None, None]:
        """Iterate over the rows in the CSV file, returning tuples of values."""
        csv_reader = reader(self._file_like, self._dialect)
        for row in csv_reader:
            if len(row) > num_columns:
                row = row[:num_columns]
            yield tuple(row)


def parse_format_messages(
    workbook: ReadOnlyWorkbook,
) -> list[ContentTypeMessage | CsvDialectInferenceMessage]:
    """Parse and return client-facing messages about parsing the target workbook."""
    messages: list[ContentTypeMessage | CsvDialectInferenceMessage] = []

    if isinstance(workbook, ExcelReadOnlyWorkbook):
        excel_content_type = workbook.content_type
        messages.append(
            ContentTypeMessage(
                message=f"This appears to be a xlsx workbook with content type {excel_content_type}.",
                content_type=workbook.content_type,
            )
        )
    elif isinstance(workbook, CsvReaderReadOnlyWorkbook):
        csv_content_type = workbook.content_type
        messages.append(
            ContentTypeMessage(
                message=f"This appears to be text workbook with content type {csv_content_type}.",
                content_type=workbook.content_type,
            )
        )
        # TODO: place CSV parsing parameters into the message in the future.
        messages.append(
            CsvDialectInferenceMessage(
                message="CSV parsing parameters we're inferred for this workbook.", dialect=workbook.dialect
            )
        )

    return messages


def load_workbook_from_base64(content: str) -> ReadOnlyWorkbook:
    decoded_content = base64.b64decode(content)
    file_like = BytesIO(decoded_content)
    is_excel = file_like.read(4) == b"\x50\x4b\x03\x04"
    workbook: ReadOnlyWorkbook
    file_like.seek(0)
    if is_excel:
        try:
            workbook = ExcelReadOnlyWorkbook(load_workbook(file_like, data_only=True))
        except Exception as e:
            extra_message = str(e)
            raise RequestParameterInvalidException(
                f"The provided content is not a valid Excel file (or at least not one Galaxy knows how to parse). Please check the content and try again. The underlying error was [{extra_message}]"
            )
    else:
        try:
            tabular = decoded_content.decode("utf-8")
            file_like_as_utf8 = StringIO(tabular)
            workbook = CsvReaderReadOnlyWorkbook(file_like_as_utf8)
        except Exception as e:
            extra_message = str(e)
            raise RequestParameterInvalidException(
                f"The provided content is not a parsable as a valid CSV or TSV (or at least not one Galaxy knows how to parse). Please check the content and try again. The underlying error was [{extra_message}]"
            )
    return workbook


# A whole float from here up is written with an exponent, which is also how Excel shows it.
_FIRST_EXPONENT_FLOAT = 1e16


def cell_value_to_text(value: Any) -> str | None:
    """Return the text for a cell that is read as text, whatever type the workbook gave it.

    Excel stores numbers, dates and booleans as typed values, so a sample named
    ``1`` arrives as an integer. Text files only ever hold text. This gives both
    the same result for the same sheet, except where the sheet formats a number or
    date: a cell shown as ``50%`` gives ``0.5``, and an exported text file has ``50%``.

    - an empty cell stays ``None`` and text is returned unchanged,
    - a whole number becomes its digits (``1`` and ``1.0`` both give ``"1"``),
      except that a float of 1e16 or more keeps its exponent (``1e+16``),
    - other floats keep 15 significant digits, the most Excel shows, so a computed
      ``1.2000000000000002`` gives ``1.2``,
    - booleans become ``TRUE`` or ``FALSE``, as Excel shows them,
    - dates and times read ``2026-01-15`` and ``2026-01-15 13:30:00``, with the
      time left off a date at midnight,
    - durations use hours, minutes and seconds (``30:00:00``), as Excel shows them.

    How a number or date was formatted in the sheet is not kept, so leading
    zeros and locale date formats cannot be restored here.
    """
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float) and value.is_integer() and abs(value) < _FIRST_EXPONENT_FLOAT:
        return str(int(value))
    if isinstance(value, float):
        return format(value, ".15g")
    if isinstance(value, datetime):
        if value.time() == time.min:
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return _duration_to_text(value)
    return str(value)


def _duration_to_text(duration: timedelta) -> str:
    sign = "-" if duration < timedelta(0) else ""
    minutes, seconds = divmod(abs(duration).total_seconds(), 60)
    hours, minutes = divmod(int(minutes), 60)
    seconds_text = f"{seconds:02.0f}" if seconds.is_integer() else f"{seconds:09.6f}".rstrip("0")
    return f"{sign}{hours}:{minutes:02d}:{seconds_text}"


def workbook_to_bytes(workbook: "Workbook") -> BytesIO:
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    return output


@dataclass
class HasHelp:
    title: str
    help: str


@dataclass
class HelpConfiguration:
    instructions: list[str]
    columns: list[HasHelp]
    text_width: int
    column_width: int
    help_row_start: int = 3


@dataclass
class ExtraColumnsHelpConfiguration:
    instructions: list[str]
    text_width: int
    column_targets: list[ColumnTarget]


def wrap_instructions(instruction: str, help_width: int) -> list[str]:
    return wrap(instruction, width=help_width)


def add_extra_column_help_as_new_sheet(workbook: Workbook, extra_columns_help: ExtraColumnsHelpConfiguration) -> None:
    worksheet = workbook.create_sheet(title="Supplying Extra Metadata")
    worksheet.cell(row=1, column=1, value="Metadata")
    worksheet.cell(row=1, column=2, value="Description")
    worksheet.cell(row=1, column=3, value="Example Column Names")
    make_bold(worksheet, 1, 0)
    make_bold(worksheet, 1, 1)
    make_bold(worksheet, 1, 2)

    set_column_width(worksheet, 0, 40)
    set_column_width(worksheet, 1, 140)
    set_column_width(worksheet, 2, 40)

    current_row = 2
    for column_target in extra_columns_help.column_targets:
        worksheet.cell(row=current_row, column=1, value=column_target.label)
        worksheet.cell(row=current_row, column=2, value=column_target.help)
        worksheet.cell(row=current_row, column=3, value=column_target.example_column_names_as_str)
        current_row += 1

    help_label_index = 6
    current_row = 2
    worksheet.cell(row=current_row, column=help_label_index, value="Instructions")
    make_bold(worksheet, current_row, help_label_index - 1)
    current_row += 1
    write_instructions_to_sheet(
        worksheet, extra_columns_help.instructions, current_row, help_label_index, extra_columns_help.text_width
    )


def add_instructions_to_sheet(worksheet: Worksheet, help_configuration: HelpConfiguration):
    columns = help_configuration.columns
    num_columns = len(columns)
    help_label_index = num_columns + 2
    # why is the width not +1
    set_column_width(worksheet, help_label_index, help_configuration.column_width)

    help_start_row = help_configuration.help_row_start
    current_row = help_start_row

    worksheet.cell(row=current_row, column=help_label_index, value="Instructions")
    make_bold(worksheet, current_row, help_label_index - 1)

    current_row += 1

    current_row = write_instructions_to_sheet(
        worksheet, help_configuration.instructions, current_row, help_label_index, help_configuration.text_width
    )

    current_row += 2
    worksheet.cell(row=current_row, column=help_label_index, value="Columns")
    make_bold(worksheet, current_row, help_label_index - 1)
    current_row += 1

    for column in columns:
        worksheet.cell(row=current_row, column=help_label_index, value=column.title)
        worksheet.cell(row=current_row, column=help_label_index + 1, value=column.help)
        current_row += 1


def instruction_texts(help_configuration: HelpConfiguration) -> set[str]:
    """Return the text of every cell ``add_instructions_to_sheet`` writes."""
    worksheet = Workbook().active
    add_instructions_to_sheet(worksheet, help_configuration)
    return {value for row in worksheet.iter_rows(values_only=True) for value in row if value}


def write_instructions_to_sheet(
    worksheet: Worksheet, instructions: list[str], start_row: int, help_label_index: int, help_width: int
) -> int:
    current_row = start_row

    for instruction_index, instruction in enumerate(instructions):
        worksheet.cell(row=current_row, column=help_label_index, value=f"> {instruction_index + 1}.")
        instruction_lines = wrap_instructions(instruction, help_width)
        for line in instruction_lines:
            worksheet.cell(row=current_row, column=help_label_index + 1, value=line)
            current_row += 1

    return current_row


def read_column_header_titles(worksheet: Worksheet) -> list[str]:
    """Read the first row of the worksheet and return a list of these column titles."""
    index = 1
    titles: list[str] = []
    while True:
        title = cell_value_to_text(worksheet.cell(1, index).value)
        if not title:
            break
        titles.append(title)
        index += 1
    return titles


MAX_ROW_NUMBERS_IN_EXCEPTION = 10


def _is_empty_cell(row: tuple[Any, ...], column_index: int) -> bool:
    """Whether ``row`` holds nothing at ``column_index``. 0 and False are values, whitespace is not."""
    if column_index >= len(row):
        return True
    value = row[column_index]
    return value is None or (isinstance(value, str) and not value.strip())


def _is_blank_row(row: tuple[Any, ...], sorted_column_indexes: list[int], ignored_texts: Collection[str]) -> bool:
    """Whether ``row`` holds nothing but ``ignored_texts`` in the columns, looking no further than the row is long."""
    for column_index in sorted_column_indexes:
        if column_index >= len(row):
            break
        if not _is_empty_cell(row, column_index) and row[column_index] not in ignored_texts:
            return False
    return True


def read_data_rows(
    workbook: ReadOnlyWorkbook,
    column_names_by_index: Mapping[int, str],
    *,
    identifying_column_indexes: Collection[int],
    required_column_index: int,
    required_column_title: str,
    ignored_texts: Collection[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Return the rows below the header row that hold data, each as its values by column name.

    ``column_names_by_index`` names the columns to keep by their position counted from 0,
    and they must include the identifying and required columns. A row shorter than a
    column leaves that name out and an empty Excel cell is None.

    A row with ``required_column_index`` filled in holds data. Of the other rows, only
    the cells in ``identifying_column_indexes`` decide whether one is blank. Callers
    leave out the columns users add for extra metadata, because the instructions a
    generated workbook carries beside its own columns sit under them. An added column
    can be an identifying one too, so a cell holding exactly one of ``ignored_texts``
    counts as empty here. A row with no identifying cell filled in is blank and skipped
    wherever it is. A row with some filled in is rejected rather than dropped, and all
    such rows are reported together by their row number in the sheet.
    """
    rows: list[dict[str, Any]] = []
    incomplete_row_numbers: list[int] = []
    sorted_identifying_column_indexes = sorted(identifying_column_indexes)
    for row_number, row in workbook.iter_numbered_rows(max(column_names_by_index) + 1):
        if row_number == 1:  # skip column headers
            continue
        if not _is_empty_cell(row, required_column_index):
            rows.append(
                {
                    column_name: row[column_index]
                    for column_index, column_name in column_names_by_index.items()
                    if column_index < len(row)
                }
            )
        elif not _is_blank_row(row, sorted_identifying_column_indexes, ignored_texts):
            incomplete_row_numbers.append(row_number)
    if incomplete_row_numbers:
        raise RequestParameterInvalidException(_incomplete_rows_message(incomplete_row_numbers, required_column_title))
    return rows


def _incomplete_rows_message(row_numbers: list[int], required_column_title: str) -> str:
    listed = [str(row_number) for row_number in row_numbers[:MAX_ROW_NUMBERS_IN_EXCEPTION]]
    if len(row_numbers) > len(listed):
        listed.append(f"{len(row_numbers) - len(listed)} more")
    if len(listed) > 1:
        which_rows = f"Rows {', '.join(listed[:-1])} and {listed[-1]} have"
    else:
        which_rows = f"Row {listed[0]} has"
    return f'{which_rows} values but nothing in the "{required_column_title}" column. Fill in that column or clear the other cells.'
