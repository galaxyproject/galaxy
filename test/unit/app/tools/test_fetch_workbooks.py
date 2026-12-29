import base64
import os
from datetime import (
    datetime,
    time,
    timedelta,
)

import pytest
from openpyxl import Workbook

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model.dataset_collections import workbook_util
from galaxy.model.dataset_collections.auto_identifiers import FillIdentifiers
from galaxy.model.dataset_collections.rule_target_columns import column_titles_to_headers
from galaxy.model.dataset_collections.rule_target_models import target_models
from galaxy.model.dataset_collections.workbook_util import (
    read_column_header_titles,
    workbook_to_bytes,
)
from galaxy.tools.fetch.workbooks import (
    _infer_fetch_workbook_collection_type,
    _validate_parsed_column_headers,
    DEFAULT_WORKBOOK_TITLE,
    EXCEPTION_NO_URIS_FOUND,
    EXCEPTION_TOO_MANY_URI_COLUMNS,
    FetchWorkbookType,
    generate,
    GenerateFetchWorkbookRequest,
    parse,
    ParsedFetchWorkbook,
    ParseFetchWorkbook,
)
from galaxy.util.resources import resource_path

WRITE_TEST_WORKBOOKS = False


def test_fetch_datasets_workbook():
    request = GenerateFetchWorkbookRequest()
    workbook = generate(request)
    assert workbook
    worksheet = workbook.active
    assert worksheet.title == DEFAULT_WORKBOOK_TITLE
    assert worksheet.cell(1, 1).value == "URI"

    header_titles = read_column_header_titles(worksheet)
    assert header_titles == ["URI", "Name"]

    if WRITE_TEST_WORKBOOKS:
        path = "~/fetch_workbook.xlsx"
        expanded_path = os.path.expanduser(path)
        workbook.save(expanded_path)


def test_fetch_list_workbook():
    request = GenerateFetchWorkbookRequest(
        type="collection",
        collection_type="list",
    )
    workbook = generate(request)
    assert workbook
    worksheet = workbook.active

    header_titles = read_column_header_titles(worksheet)
    assert header_titles == ["URI", "List Identifier"]


def test_fetch_multiple_lists_workbook():
    request = GenerateFetchWorkbookRequest(
        type="collections",
        collection_type="list",
    )
    workbook = generate(request)
    assert workbook
    worksheet = workbook.active

    header_titles = read_column_header_titles(worksheet)
    assert header_titles == ["URI", "List Identifier", "Collection Name"]


def test_fetch_list_paired_workbook():
    request = GenerateFetchWorkbookRequest(
        type="collection",
        collection_type="list:paired",
    )
    workbook = generate(request)
    assert workbook
    worksheet = workbook.active

    header_titles = read_column_header_titles(worksheet)
    assert header_titles == ["URI 1 (Forward)", "URI 2 (Reverse)", "List Identifier"]

    if WRITE_TEST_WORKBOOKS:
        path = "~/fetch_workbook_paired.xlsx"
        expanded_path = os.path.expanduser(path)
        workbook.save(expanded_path)


def test_fetch_list_paired_or_unpaired_workbook():
    request = GenerateFetchWorkbookRequest(
        type="collection",
        collection_type="list:paired_or_unpaired",
    )
    workbook = generate(request)
    assert workbook
    worksheet = workbook.active

    header_titles = read_column_header_titles(worksheet)
    assert header_titles == ["URI 1 (Forward)", "URI 2 (Optional/Reverse)", "List Identifier"]


def test_parse_datasets():
    content = unittest_file_to_base64("fetch_workbook.xlsx")
    parse_request = ParseFetchWorkbook(
        content=content,
    )
    parsed = parse(parse_request)
    assert_is_simple_example_parsed(parsed)


def assert_is_simple_example_parsed(parsed: ParsedFetchWorkbook):
    assert len(parsed.rows) == 1
    row0 = parsed.rows[0]
    assert row0["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
    assert row0["name"] == "4.bed"

    assert len(parsed.columns) == 2


def test_parse_datasets_csv():
    content = unittest_file_to_base64("fetch_workbook.csv")
    parse_request = ParseFetchWorkbook(
        content=content,
    )
    parsed = parse(parse_request)
    assert_is_simple_example_parsed(parsed)


def test_parse_datasets_tsv():
    content = unittest_file_to_base64("fetch_workbook.tsv")
    parse_request = ParseFetchWorkbook(
        content=content,
    )
    parsed = parse(parse_request)
    assert_is_simple_example_parsed(parsed)


def test_parse_skips_columns_with_unrecognized_titles():
    tsv = "\n".join(
        [
            "Notes\tURI\tSample notes\tGenome",
            "first\thttps://example.org/a.fastq.gz\tlow coverage\thg38",
            "second\thttps://example.org/b.fastq.gz\t\tmm10",
        ]
    )
    parse_request = ParseFetchWorkbook(content=base64.b64encode(tsv.encode("utf-8")).decode("utf-8"))
    parsed = parse(parse_request)
    assert [column.type for column in parsed.columns] == ["url", "dbkey"]
    assert parsed.rows == [
        {"url": "https://example.org/a.fastq.gz", "dbkey": "hg38"},
        {"url": "https://example.org/b.fastq.gz", "dbkey": "mm10"},
    ]


def _xlsx_base64(workbook: Workbook) -> str:
    return base64.b64encode(workbook_to_bytes(workbook).getvalue()).decode("utf-8")


def _text_base64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("utf-8")


def _write_rows(workbook: Workbook, rows: list[list], first_row: int) -> None:
    """Write ``rows`` into the sheet from ``first_row`` down - a None overwrites what the cell held."""
    for row_index, row in enumerate(rows, start=first_row):
        for column_index, value in enumerate(row, start=1):
            workbook.active.cell(row=row_index, column=column_index).value = value


def _generated_list_workbook(rows: list[list[str]]) -> Workbook:
    """A generated list workbook, filled in from row 2 on - its instructions sit beside rows 3 to 16."""
    workbook = generate(GenerateFetchWorkbookRequest(type="collection", collection_type="list"))
    _write_rows(workbook, rows, first_row=2)
    return workbook


def test_parse_generated_workbook_without_data_has_no_rows():
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(_generated_list_workbook([]))))
    assert parsed.rows == []


def test_parse_generated_workbook_reads_rows_beside_instructions():
    data = [[f"https://example.org/{i}.fastq.gz", f"sample{i}"] for i in range(4)]
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(_generated_list_workbook(data))))
    assert parsed.rows == [{"url": url, "list_identifiers": identifier} for url, identifier in data]


def test_parse_ignores_trailing_blank_rows():
    tsv = "URI\tName\nhttps://example.org/a.bed\ta\n\n\t\n"
    parsed = parse(ParseFetchWorkbook(content=_text_base64(tsv)))
    assert parsed.rows == [{"url": "https://example.org/a.bed", "name": "a"}]


def _fetch_workbook_base64(rows: list[list[str | None]], workbook_format: str) -> str:
    """``rows``, header row first, as an xlsx or tsv fetch workbook - None is an empty cell."""
    if workbook_format == "tsv":
        return _text_base64("".join("\t".join(cell or "" for cell in row) + "\n" for row in rows))
    workbook = Workbook()
    _write_rows(workbook, rows, first_row=1)
    return _xlsx_base64(workbook)


@pytest.mark.parametrize("workbook_format", ["xlsx", "tsv"])
def test_parse_skips_blank_rows(workbook_format: str):
    rows: list[list[str | None]] = [
        ["URI", "List Identifier"],
        ["https://example.org/a.fastq.gz", "a"],
        [None, None],
        ["https://example.org/b.fastq.gz", "b"],
        [None, "  "],
        [None, None],
        ["https://example.org/c.fastq.gz", "c"],
    ]
    parsed = parse(ParseFetchWorkbook(content=_fetch_workbook_base64(rows, workbook_format)))
    assert [row["list_identifiers"] for row in parsed.rows] == ["a", "b", "c"]


@pytest.mark.parametrize("blank_line", ["", "   ", "\r"])
def test_parse_skips_blank_lines_in_text_workbook(blank_line: str):
    tsv = f"URI\tName\nhttps://example.org/a.bed\ta\n{blank_line}\nhttps://example.org/b.bed\tb\n"
    parsed = parse(ParseFetchWorkbook(content=_text_base64(tsv)))
    assert [row["name"] for row in parsed.rows] == ["a", "b"]


@pytest.mark.parametrize("blank_line", ["", "\n"])
@pytest.mark.parametrize(
    "short_line",
    ["https://example.org/x_1.fastq.gz", "https://example.org/x_1.fastq.gz\thttps://example.org/x_2.fastq.gz"],
)
def test_parse_paired_text_workbook_reads_line_shorter_than_header(blank_line: str, short_line: str):
    # The pairs fill the sample the delimiter is detected from, so the short line cannot upset that.
    tsv = "URI 1 (Forward)\tURI 2 (Reverse)\tList Identifier\tMD5 Sum 1 (Forward)\tMD5 Sum 2 (Reverse)\n"
    tsv += "".join(
        f"https://example.org/{i}_1.fastq.gz\thttps://example.org/{i}_2.fastq.gz\tsample{i}\t{i:032x}\t{i:032x}\n"
        for i in range(40)
    )
    tsv += f"{blank_line}{short_line}\n"
    parsed = parse(ParseFetchWorkbook(content=_text_base64(tsv)))
    assert len(parsed.rows) == 82
    assert parsed.rows[1]["hash_md5"] == f"{0:032x}"
    short_cells = short_line.split("\t")
    reverse_url = short_cells[1] if len(short_cells) > 1 else None
    # A pair with no identifier is named after what its two links share.
    identifier = "x" if reverse_url else None
    # Every row holds every column, as the rule builder expects - the cells the line lacks are None.
    assert parsed.rows[-2:] == [
        {"url": short_cells[0], "paired_identifier": "1", "list_identifiers": identifier, "hash_md5": None},
        {"url": reverse_url, "paired_identifier": "2", "list_identifiers": identifier, "hash_md5": None},
    ]


@pytest.mark.parametrize("blank_line", ["", "\n"])
def test_parse_text_workbook_reads_line_shorter_than_header(blank_line: str):
    tsv = "URI\tList Identifier\tGenome\n"
    tsv += "".join(f"https://example.org/{i}.fastq.gz\tsample{i}\thg38\n" for i in range(40))
    tsv += f"{blank_line}https://example.org/x.fastq.gz\n"
    parsed = parse(ParseFetchWorkbook(content=_text_base64(tsv)))
    assert len(parsed.rows) == 41
    assert parsed.rows[-1] == {"url": "https://example.org/x.fastq.gz", "list_identifiers": None, "dbkey": None}


@pytest.mark.parametrize("workbook_format", ["xlsx", "tsv"])
@pytest.mark.parametrize("identifying_column_title", ["List Identifier", "Name"])
def test_parse_rejects_row_with_values_but_no_uri(workbook_format: str, identifying_column_title: str):
    rows: list[list[str | None]] = [
        ["URI", identifying_column_title],
        ["https://example.org/a.fastq.gz", "a"],
        [None, "b"],
        ["https://example.org/c.fastq.gz", "c"],
    ]
    with pytest.raises(RequestParameterInvalidException) as exception_info:
        parse(ParseFetchWorkbook(content=_fetch_workbook_base64(rows, workbook_format)))
    assert str(exception_info.value).startswith('Row 3 has values but nothing in the "URI" column.')


@pytest.mark.parametrize("workbook_format", ["xlsx", "tsv"])
def test_parse_reports_every_row_with_values_but_no_uri(workbook_format: str):
    # The blank third row is skipped but still counted, so the rows are numbered as the sheet shows them.
    rows: list[list[str | None]] = [["URI 1 (Forward)", "URI 2 (Reverse)", "List Identifier"]]
    rows += [[None, f"https://example.org/{i}_2.fastq.gz", f"sample{i}"] for i in range(12)]
    rows.insert(2, [None, None, None])
    with pytest.raises(RequestParameterInvalidException) as exception_info:
        parse(ParseFetchWorkbook(content=_fetch_workbook_base64(rows, workbook_format)))
    assert str(exception_info.value).startswith(
        'Rows 2, 4, 5, 6, 7, 8, 9, 10, 11, 12 and 2 more have values but nothing in the "URI 1 (Forward)" column.'
    )


def test_parse_generated_workbook_skips_blank_rows_beside_instructions():
    data = [["https://example.org/a.fastq.gz", "a"], [], [], ["https://example.org/d.fastq.gz", "d"]]
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(_generated_list_workbook(data))))
    assert [row["list_identifiers"] for row in parsed.rows] == ["a", "d"]


def test_parse_generated_workbook_with_added_columns_over_instructions():
    # Columns C and D are added metadata; the instructions' labels are left in D below the data.
    workbook = _generated_list_workbook(
        [
            ["https://example.org/a.fastq.gz", "a", "hg38", "first"],
            ["https://example.org/b.fastq.gz", "b", "mm10", "second"],
        ]
    )
    workbook.active.cell(row=1, column=3, value="Genome")
    workbook.active.cell(row=1, column=4, value="Name")
    assert workbook.active.cell(row=4, column=4).value == "> 1."
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(workbook)))
    assert parsed.rows == [
        {"url": "https://example.org/a.fastq.gz", "list_identifiers": "a", "dbkey": "hg38", "name": "first"},
        {"url": "https://example.org/b.fastq.gz", "list_identifiers": "b", "dbkey": "mm10", "name": "second"},
    ]


@pytest.mark.parametrize(
    "workbook_type, added_titles",
    [
        ("collection", ["Genome", "Collection Name"]),
        ("datasets", ["Genome", "List Identifier"]),
        # Two identifying columns, over the labels and over the text beside them.
        ("collection", ["Genome", "Collection Name", "Paired Identifier"]),
        ("collection", ["Notes", "Collection Name"]),
    ],
)
def test_parse_generated_workbook_with_added_identifying_columns_over_instructions(
    workbook_type: FetchWorkbookType, added_titles: list[str]
):
    workbook = generate(GenerateFetchWorkbookRequest(type=workbook_type, collection_type="list"))
    for column, title in enumerate(added_titles, start=3):
        workbook.active.cell(row=1, column=column, value=title)
    filled_in = ["x"] * len(added_titles)
    _write_rows(workbook, [[f"https://example.org/{i}.fastq.gz", i, *filled_in] for i in "ab"], first_row=2)
    assert workbook.active.cell(row=4, column=4).value == "> 1."
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(workbook)))
    assert [row["url"] for row in parsed.rows] == ["https://example.org/a.fastq.gz", "https://example.org/b.fastq.gz"]


def test_parse_rejects_row_with_identifier_but_no_uri_beside_instructions():
    workbook = _generated_list_workbook([["https://example.org/a.fastq.gz", "a"], [], ["", "c"]])
    workbook.active.cell(row=1, column=3, value="Genome")
    workbook.active.cell(row=1, column=4, value="Collection Name")
    assert workbook.active.cell(row=4, column=4).value == "> 1."
    with pytest.raises(RequestParameterInvalidException) as exception_info:
        parse(ParseFetchWorkbook(content=_xlsx_base64(workbook)))
    assert str(exception_info.value).startswith('Row 4 has values but nothing in the "URI" column.')


def test_parse_ignores_formatted_cell_far_below_the_data():
    workbook = Workbook()
    workbook.active.append(["URI", "Name"])
    workbook.active.append(["https://example.org/a.bed", "a"])
    workbook.active.cell(row=100_000, column=1).number_format = "0.00"
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(workbook)))
    assert [row["name"] for row in parsed.rows] == ["a"]


def test_parse_reads_xlsx_row_far_below_the_data():
    workbook = Workbook()
    workbook.active.append(["URI", "Name"])
    workbook.active.append(["https://example.org/a.bed", "a"])
    _write_rows(workbook, [["https://example.org/z.bed", "z"]], first_row=100_000)
    parsed = parse(ParseFetchWorkbook(content=_xlsx_base64(workbook)))
    assert [row["name"] for row in parsed.rows] == ["a", "z"]
    # The rows between are not visited, or a single cell at the bottom of a sheet would make it slow to read.
    numbered_rows = workbook_util.load_workbook_from_base64(_xlsx_base64(workbook)).iter_numbered_rows([0, 1])
    assert [row_number for row_number, _ in numbered_rows] == [1, 2, 100_000]


def test_parse_reads_text_row_after_many_empty_lines():
    tsv = "URI\tName\nhttps://example.org/a.bed\ta\n" + "\n" * 5000 + "https://example.org/z.bed\tz\n"
    parsed = parse(ParseFetchWorkbook(content=_text_base64(tsv)))
    assert [row["name"] for row in parsed.rows] == ["a", "z"]


def test_parse_xlsx_with_many_unrecognized_columns_between_recognized_ones():
    unrecognized: list[str | None] = [f"note {i}" for i in range(60)]
    blank: list[str | None] = [None] * 60
    rows: list[list[str | None]] = [
        ["URI", *unrecognized, "Name"],
        ["https://example.org/a.bed", *blank, "a"],
        [None, *unrecognized, None],
        ["https://example.org/b.bed", *unrecognized, "b"],
        ["https://example.org/c.bed", *blank, None],
    ]
    parsed = parse(ParseFetchWorkbook(content=_fetch_workbook_base64(rows, "xlsx")))
    assert [column.type for column in parsed.columns] == ["url", "name"]
    assert parsed.rows == [
        {"url": "https://example.org/a.bed", "name": "a"},
        {"url": "https://example.org/b.bed", "name": "b"},
        {"url": "https://example.org/c.bed", "name": None},
    ]


def test_parse_paired_list():
    # workbook has URI 1 and URI 2 columns - make sure they are broken out and have a paired_indicator column
    # for the rule builder.
    content = unittest_file_to_base64("fetch_workbook_paired.xlsx")
    parse_request = ParseFetchWorkbook(
        content=content,
    )
    parsed = parse(parse_request)
    assert len(parsed.rows) == 2
    row0 = parsed.rows[0]
    assert row0["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed"
    assert row0["list_identifiers"] == "sample1"
    assert row0["paired_identifier"] == "1"

    row1 = parsed.rows[1]
    assert row1["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
    assert row1["list_identifiers"] == "sample1"
    assert row1["paired_identifier"] == "2"

    assert len(parsed.columns) == 3


def test_parsed_paired_with_hashes():
    content = unittest_file_to_base64("fetch_workbook_paired_with_hashes.xlsx")
    parse_request = ParseFetchWorkbook(
        content=content,
    )
    parsed = parse(parse_request)
    assert len(parsed.rows) == 2

    row0 = parsed.rows[0]
    assert row0["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
    assert row0["list_identifiers"] == "sample1"
    assert row0["paired_identifier"] == "1"
    assert row0["list_identifiers"] == "sample1"
    assert row0["hash_md5"] == "37b59762b59fff860460522d271bc111"
    assert (
        row0["hash_sha512"]
        == "b83327251deae7e8c865948573d325a6657eaef10b274ba98d8ba6835f073f787c5621a4a9afd6db894f87bbd4299770f062369a3a39dea8b0263860559ff939"
    )

    row1 = parsed.rows[1]
    assert row1["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/1.bed"
    assert row1["list_identifiers"] == "sample1"
    assert row1["paired_identifier"] == "2"
    assert row1["hash_md5"] == "29e9dd693af0a946e67cd1861b987d13"
    assert (
        row1["hash_sha512"]
        == "9be59f9dc30bc2b35016dc45f5726a249baef2cdee2eb840665d3cdf4d0a0539c50eea1aa96bfd84f3a619782fc9321e5817e005a8a30c318d45c6759c9601bd"
    )


def test_parsed_list_with_auto_identifiers():
    content = unittest_file_to_base64("fetch_workbook_list_without_ids_example.xlsx")
    parse_request = ParseFetchWorkbook(
        content=content, fill_identifiers=FillIdentifiers(fill_inner_list_identifiers=True)
    )
    parsed = parse(parse_request)
    assert len(parsed.rows) == 2
    row0 = parsed.rows[0]
    assert row0["url"] == "https://ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000770/DRR000770.fastq.gz"
    assert row0["list_identifiers"] == "DRR000770"
    row1 = parsed.rows[1]
    assert row1["url"] == "https://ftp.sra.ebi.ac.uk/vol1/fastq/DRR000/DRR000771/DRR000771.fastq.gz"
    assert row1["list_identifiers"] == "DRR000771"


def test_parsed_list_of_pairs_with_auto_identifiers():
    content = unittest_file_to_base64("fetch_workbook_list_pairs_without_ids_example.xlsx")
    parse_request = ParseFetchWorkbook(
        content=content, fill_identifiers=FillIdentifiers(fill_inner_list_identifiers=True)
    )
    parsed = parse(parse_request)
    assert len(parsed.rows) == 4
    row0 = parsed.rows[0]
    assert row0["url"] == "https://ftp.sra.ebi.ac.uk/vol1/fastq/DRR039/DRR039919/DRR039919_1.fastq.gz"
    assert row0["list_identifiers"] == "DRR039919"


def test_read_column_headers_from_titles():
    # datasets...
    column_headers = column_titles_to_headers(["URI", "Name", "Genome"])[0]
    assert len(column_headers) == 3
    assert column_headers[0].type == "url"
    assert column_headers[0].title == "URI"
    assert column_headers[1].type == "name"
    assert column_headers[1].title == "Name"
    assert column_headers[2].type == "dbkey"
    assert column_headers[2].title == "Genome"

    # simple list...
    column_headers = column_titles_to_headers(["URI", "List Identifier"])[0]
    assert len(column_headers) == 2
    assert column_headers[0].type == "url"
    assert column_headers[0].title == "URI"
    assert column_headers[1].type == "list_identifiers"
    assert column_headers[1].title == "List Identifier"

    # paired list with list two URIs per row....
    column_headers = column_titles_to_headers(["URI 1 (Forward)", "URI 2 (Reverse)", "List Identifier"])[0]
    assert len(column_headers) == 3
    assert column_headers[0].type == "url"
    assert column_headers[0].title == "URI 1 (Forward)"
    assert column_headers[0].type_index == 0

    assert column_headers[1].type == "url"
    assert column_headers[1].title == "URI 2 (Reverse)"
    assert column_headers[1].type_index == 1

    assert column_headers[2].type == "list_identifiers"
    assert column_headers[2].title == "List Identifier"

    # paired list with paired identifier as a row...
    column_headers = column_titles_to_headers(["URI", "List Identifier", "Paired Identifier"])[0]
    assert len(column_headers) == 3
    assert column_headers[0].type == "url"
    assert column_headers[0].title == "URI"
    assert column_headers[0].type_index == 0

    assert column_headers[2].type == "paired_identifier"
    assert column_headers[2].title == "Paired Identifier"
    assert column_headers[2].type_index == 0

    # nested list
    column_headers = column_titles_to_headers(["URI", "Outer List Identifier", "Inner List Identifier"])[0]

    assert len(column_headers) == 3
    assert column_headers[0].type == "url"
    assert column_headers[0].title == "URI"
    assert column_headers[0].type_index == 0

    assert column_headers[1].type == "list_identifiers"
    assert column_headers[1].title == "Outer List Identifier"
    assert column_headers[1].type_index == 0

    assert column_headers[2].type == "list_identifiers"
    assert column_headers[2].title == "Inner List Identifier"
    assert column_headers[2].type_index == 1


def test_infer_fetch_workbook_collection_type():
    column_headers = column_titles_to_headers(["URI", "List Identifier", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list"

    column_headers = column_titles_to_headers(["URI", "List Identifier 1", "List Identifier 2", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:list"

    column_headers = column_titles_to_headers(["URI", "List Identifier", "Paired Identifier", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:paired"

    # probably more usable - two URI style list:paired
    column_headers = column_titles_to_headers(["URI 1", "URI 2", "List Identifier", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:paired"

    column_headers = column_titles_to_headers(
        ["URI", "List Identifier 1", "List Identifier 2", "Paired Identifier", "Genome"]
    )[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:list:paired"

    column_headers = column_titles_to_headers(["URI 1", "URI 2", "List Identifier 1", "List Identifier 2", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:list:paired"

    # paired/unpaired sheets
    column_headers = column_titles_to_headers(["URI 1", "URI 2 (Optional)", "List Identifier", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:paired_or_unpaired"

    # paired/unpaired sheets
    column_headers = column_titles_to_headers(["URI", "List Identifier", "Paired Identifier (Optional)", "Genome"])[0]
    collection_type = _infer_fetch_workbook_collection_type(column_headers)[0]
    assert collection_type == "list:paired_or_unpaired"


def test_column_target_model_parsing():
    target_models()


def test_validate_parsed_column_headers():
    headers = column_titles_to_headers(["URI 1", "URI 2", "URI 3"])[0]
    with pytest.raises(RequestParameterInvalidException) as exception_info:
        _validate_parsed_column_headers(headers)
    assert EXCEPTION_TOO_MANY_URI_COLUMNS in str(exception_info.value)

    headers = column_titles_to_headers(["Name", "Paired Indicator"])[0]
    with pytest.raises(RequestParameterInvalidException) as exception_info:
        _validate_parsed_column_headers(headers)
    assert EXCEPTION_NO_URIS_FOUND in str(exception_info.value)


def unittest_file_to_base64(filename: str) -> str:
    path = resource_path("galaxy.app_unittest_utils", filename)
    example_as_bytes = path.read_bytes()
    content_base64 = base64.b64encode(example_as_bytes).decode("utf-8")
    return content_base64


# Excel cells holding numbers, dates and booleans


def _typed_cells_workbook_base64(rows: list[list]) -> str:
    workbook = Workbook()
    worksheet = workbook.active
    for row in rows:
        worksheet.append(row)
    return base64.b64encode(workbook_to_bytes(workbook).getvalue()).decode("utf-8")


def _parse_typed_cells(rows: list[list]) -> ParsedFetchWorkbook:
    return parse(ParseFetchWorkbook(content=_typed_cells_workbook_base64(rows)))


def test_parse_tsv_numeric_list_identifiers():
    tsv = "URI\tList Identifier\nhttps://example.org/a.fastq.gz\t1\nhttps://example.org/b.fastq.gz\t2\n"
    parsed = parse(ParseFetchWorkbook(content=base64.b64encode(tsv.encode("utf-8")).decode("utf-8")))
    assert [row["list_identifiers"] for row in parsed.rows] == ["1", "2"]


@pytest.mark.parametrize(
    "title,column,cell,text",
    [
        ("Name", "name", 1, "1"),
        ("List Identifier", "list_identifiers", 1.5, "1.5"),
        ("List Identifier", "list_identifiers", datetime(2026, 1, 15), "2026-01-15"),
        ("List Identifier", "list_identifiers", True, "TRUE"),
        ("Genome", "dbkey", 38, "38"),
    ],
)
def test_parse_xlsx_typed_cell_is_read_as_text(title, column, cell, text):
    parsed = _parse_typed_cells([["URI", title], ["https://example.org/a.fastq.gz", cell]])
    assert parsed.rows == [{"url": "https://example.org/a.fastq.gz", column: text}]


def test_parse_xlsx_numeric_identifiers_of_paired_data():
    parsed = _parse_typed_cells(
        [
            ["URI 1", "URI 2", "List Identifier"],
            ["https://example.org/1_R1.fastq.gz", "https://example.org/1_R2.fastq.gz", 1],
        ]
    )
    assert [row["list_identifiers"] for row in parsed.rows] == ["1", "1"]


def test_parse_xlsx_identifier_of_zero_is_read_with_the_rows_around_it():
    rows = [[f"https://example.org/{name}.fastq.gz", name] for name in (1, 0, False, 2)]
    parsed = _parse_typed_cells([["URI", "List Identifier"]] + rows)
    assert [row["list_identifiers"] for row in parsed.rows] == ["1", "0", "FALSE", "2"]


def test_parse_xlsx_empty_cell_stays_empty():
    parsed = _parse_typed_cells([["URI", "List Identifier", "Genome"], ["https://example.org/a.fastq.gz", "s1", None]])
    assert parsed.rows == [{"url": "https://example.org/a.fastq.gz", "list_identifiers": "s1", "dbkey": None}]


def test_parse_xlsx_numeric_column_title_is_an_unrecognized_column():
    parsed = _parse_typed_cells([["URI", 2024, "Genome"], ["https://example.org/a.fastq.gz", 5, "hg38"]])
    assert parsed.rows == [{"url": "https://example.org/a.fastq.gz", "dbkey": "hg38"}]


@pytest.mark.parametrize(
    "cell,text",
    [
        (0, "0"),
        (-3, "-3"),
        (0.1, "0.1"),
        (1e-07, "1e-07"),
        (1e16, "1e+16"),
        (False, "FALSE"),
        (datetime(2026, 1, 15, 13, 30), "2026-01-15 13:30:00"),
        (time(13, 30), "13:30:00"),
        (timedelta(hours=1, minutes=30), "1:30:00"),
        (timedelta(hours=30), "30:00:00"),
        (timedelta(seconds=-5), "-0:00:05"),
        (timedelta(seconds=1, milliseconds=500), "0:00:01.5"),
    ],
)
def test_parse_xlsx_list_identifier_text(cell, text):
    parsed = _parse_typed_cells([["URI", "List Identifier"], ["https://example.org/a.fastq.gz", cell]])
    assert parsed.rows == [{"url": "https://example.org/a.fastq.gz", "list_identifiers": text}]


# openpyxl writes a whole number as its digits and reads those back as an integer. Excel
# stores a large one with an exponent and other programs with a decimal point, and both
# are read as a float, so the stored text of the cell is set here.
@pytest.mark.parametrize(
    "stored_number,text",
    [
        ("1E+15", "1000000000000000"),
        ("9.007199254740993E+15", "9007199254740992"),
        ("9.999E+15", "9999000000000000"),
        ("1.0", "1"),
        ("-0.0", "0"),
    ],
)
def test_parse_xlsx_whole_number_stored_as_a_float_has_no_decimal_point(stored_number, text):
    rows = _parse_stored_number(stored_number)
    assert rows == [{"url": "https://example.org/a.fastq.gz", "list_identifiers": text}]


@pytest.mark.parametrize(
    "stored_number,text",
    [
        ("1.2000000000000002", "1.2"),
        ("0.30000000000000004", "0.3"),
        ("0.123456789012345", "0.123456789012345"),
        ("9.9999999999999995E-8", "1e-07"),
        ("1E+16", "1e+16"),
    ],
)
def test_parse_xlsx_float_has_the_15_digits_excel_shows(stored_number, text):
    rows = _parse_stored_number(stored_number)
    assert rows == [{"url": "https://example.org/a.fastq.gz", "list_identifiers": text}]


def _parse_stored_number(stored_number: str) -> list[dict[str, str | None]]:
    """Parse a fetch workbook whose one list identifier is a number stored as this text."""
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["URI", "List Identifier"])
    worksheet.append(["https://example.org/a.fastq.gz", 0])
    worksheet.cell(2, 2)._value = stored_number
    content = base64.b64encode(workbook_to_bytes(workbook).getvalue()).decode("utf-8")
    return parse(ParseFetchWorkbook(content=content)).rows


def test_generated_workbook_columns_are_formatted_as_text():
    workbook = generate(GenerateFetchWorkbookRequest(type="collection", collection_type="list"))
    worksheet = workbook.active
    assert read_column_header_titles(worksheet) == ["URI", "List Identifier"]
    assert [worksheet.column_dimensions[column].number_format for column in "AB"] == ["@", "@"]
