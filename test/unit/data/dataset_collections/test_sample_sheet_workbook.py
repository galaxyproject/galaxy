import base64
import os

import pytest
from openpyxl import Workbook

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.model import (
    DatasetCollection,
    DatasetCollectionElement,
)
from galaxy.model.dataset_collections import workbook_util
from galaxy.model.dataset_collections.types.sample_sheet_util import (
    SampleSheetColumnDefinitionsModel,
)
from galaxy.model.dataset_collections.types.sample_sheet_workbook import (
    _list_to_sample_sheet_collection_type,
    CreateWorkbook,
    CreateWorkbookRequest,
    CreateWorkbookRequestForCollection,
    DEFAULT_TITLE,
    generate_workbook,
    generate_workbook_from_request,
    generate_workbook_from_request_for_collection,
    parse_workbook,
    parse_workbook_for_collection,
    ParseWorkbook,
    ParseWorkbookForCollection,
    SAMPLE_SHEET_COLLECTION_TYPES,
)
from galaxy.model.dataset_collections.workbook_util import workbook_to_bytes
from galaxy.util.resources import resource_path

# Test configuration
WRITE_TEST_WORKBOOKS = False

# Test data
TEST_DATA = [
    ["https://zenodo.org/records/3263975/files/DRR000770.fastqsanger.gz", "DRR000770", 1, "treatment1", False],
    ["https://zenodo.org/records/3263975/files/DRR000771.fastqsanger.gz", "DRR000771", 2, "treatment1", False],
    ["https://zenodo.org/records/3263975/files/DRR000772.fastqsanger.gz", "DRR000772", 1, "none", True],
    ["https://zenodo.org/records/3263975/files/DRR000773.fastqsanger.gz", "DRR000773", 1, "treatment2", False],
    ["https://zenodo.org/records/3263975/files/DRR000774.fastqsanger.gz", "DRR000774", 2, "treatment3", False],
    [
        "https://zenodo.org/records/3263975/files/DRR000775.fastqsanger.gz",
        "DRR000775",
        "badnumber",
        "treatment2",
        False,
    ],
    ["https://zenodo.org/records/3263975/files/DRR000776.fastqsanger.gz", "DRR000776", 2, "wrongtreament", False],
    ["https://zenodo.org/records/3263975/files/DRR000777.fastqsanger.gz", "DRR000777", 3, "treatment2", "badbool"],
]
TEST_COLUMN_DEFINITIONS_1 = [
    {
        "name": "replicate number",
        "type": "int",
        "description": "The replicate number of this sample.",
        "default_value": 0,
        "optional": False,
    },
    {
        "name": "treatment",
        "type": "string",
        "restrictions": ["treatment1", "treatment2", "none"],
        "description": "The treatment code for this sample.",
        "default_value": "none",
        "optional": False,
    },
    {
        "name": "is control?",
        "type": "boolean",
        "description": "Was this sample a control? If TRUE, please ensure treatment is set to none.",
        "default_value": True,
        "optional": False,
    },
]


# Helper functions
def _make_collection(collection_type: str, element_identifiers: list[str]) -> DatasetCollection:
    """Create a real DatasetCollection with DatasetCollectionElements."""
    collection = DatasetCollection(collection_type=collection_type)
    for i, identifier in enumerate(element_identifiers):
        DatasetCollectionElement(
            id=i + 1,
            collection=collection,
            element=DatasetCollectionElement.UNINITIALIZED_ELEMENT,
            element_index=i,
            element_identifier=identifier,
        )
    return collection


def _column_definitions_as_models():
    return SampleSheetColumnDefinitionsModel.model_validate(TEST_COLUMN_DEFINITIONS_1).root


def _unittest_file_to_base64(filename: str) -> str:
    path = resource_path("galaxy.model.unittest_utils", filename)
    example_as_bytes = path.read_bytes()
    content_base64 = base64.b64encode(example_as_bytes).decode("utf-8")
    return content_base64


def _xlsx_base64(workbook: Workbook) -> str:
    return base64.b64encode(workbook_to_bytes(workbook).getvalue()).decode("utf-8")


def _write_rows(workbook: Workbook, rows: list[list], first_row: int) -> None:
    """Write ``rows`` into the sheet from ``first_row`` down - a None overwrites what the cell held."""
    for row_index, row in enumerate(rows, start=first_row):
        for column_index, value in enumerate(row, start=1):
            workbook.active.cell(row=row_index, column=column_index).value = value


def _workbook_base64(rows: list[list[str]], workbook_format: str) -> str:
    """``rows``, header row first, as an xlsx or tsv workbook - an empty string is an empty cell."""
    if workbook_format == "tsv":
        return base64.b64encode("\n".join("\t".join(row) for row in rows).encode("utf-8")).decode("utf-8")
    workbook = Workbook()
    _write_rows(workbook, [[cell or None for cell in row] for row in rows], first_row=1)
    return _xlsx_base64(workbook)


def _generated_workbook(rows: list[list]) -> Workbook:
    """A generated sample sheet workbook, filled in from row 2 on - its instructions sit beside rows 3 to 25."""
    create = CreateWorkbookRequest(collection_type="sample_sheet", column_definitions=TEST_COLUMN_DEFINITIONS_1)
    workbook = generate_workbook_from_request(create)
    _write_rows(workbook, rows, first_row=2)
    return workbook


def _parse_payload(content_base64: str) -> ParseWorkbook:
    return ParseWorkbook(
        collection_type="sample_sheet",
        column_definitions=TEST_COLUMN_DEFINITIONS_1,
        content=content_base64,
    )


def _parse_for_collection_payload(collection: DatasetCollection, rows: list[list]) -> ParseWorkbookForCollection:
    """A workbook generated for ``collection`` with its rows below the header replaced by ``rows``."""
    column_definitions = _column_definitions_as_models()
    create = CreateWorkbookRequestForCollection(
        title=DEFAULT_TITLE, dataset_collection=collection, column_definitions=column_definitions
    )
    workbook = generate_workbook_from_request_for_collection(create)
    for row_index in range(2, 2 + max(len(rows), len(collection.elements))):
        workbook.active.cell(row=row_index, column=1).value = None
    _write_rows(workbook, rows, first_row=2)
    return ParseWorkbookForCollection(
        column_definitions=column_definitions, dataset_collection=collection, content=_xlsx_base64(workbook)
    )


class TestWorkbookGeneration:
    """Tests for workbook generation functions."""

    def test_generate_without_seed_data(self):
        create = CreateWorkbook.model_validate(
            {"collection_type": "sample_sheet", "column_definitions": TEST_COLUMN_DEFINITIONS_1}
        )
        workbook = generate_workbook(create)
        if WRITE_TEST_WORKBOOKS:
            for index, row in enumerate(TEST_DATA):
                for col, column in enumerate(row):
                    workbook.active.cell(row=index + 2, column=col + 1, value=column)

            path = "~/test_workbook.xlsx"
            expanded_path = os.path.expanduser(path)
            workbook.save(expanded_path)

    def test_generate_from_request_without_seed_data(self):
        column_definition = TEST_COLUMN_DEFINITIONS_1
        create = CreateWorkbookRequest(collection_type="sample_sheet", column_definitions=column_definition)
        workbook = generate_workbook_from_request(create)
        if WRITE_TEST_WORKBOOKS:
            for index, row in enumerate(TEST_DATA):
                for col, column in enumerate(row):
                    workbook.active.cell(row=index + 2, column=col + 1, value=column)

            path = "~/test_workbook_from_base64.xlsx"
            expanded_path = os.path.expanduser(path)
            workbook.save(expanded_path)

    def test_generate_with_seed_data(self):
        create = CreateWorkbook.model_validate(
            {
                "collection_type": "sample_sheet",
                "column_definitions": TEST_COLUMN_DEFINITIONS_1,
                "prefix_values": [
                    ["https://zenodo.org/records/3263975/files/DRR000770.fastqsanger.gz", "DRR000770"],
                    ["https://zenodo.org/records/3263975/files/DRR000771.fastqsanger.gz", "DRR000770"],
                ],
            }
        )
        workbook = generate_workbook(create)
        if WRITE_TEST_WORKBOOKS:
            path = "~/test_workbook_seeded.xlsx"
            expanded_path = os.path.expanduser(path)
            workbook.save(expanded_path)

    def test_generate_with_seed_data_paired(self):
        create = CreateWorkbook.model_validate(
            {
                "collection_type": "sample_sheet:paired",
                "column_definitions": TEST_COLUMN_DEFINITIONS_1,
                "prefix_values": [
                    [
                        "https://zenodo.org/record/3554549/files/SRR1799908_forward.fastq",
                        "https://zenodo.org/record/3554549/files/SRR1799908_reverse.fastq",
                        "SRR1799908",
                    ],
                ],
            }
        )
        workbook = generate_workbook(create)
        if WRITE_TEST_WORKBOOKS:
            path = "~/test_workbook_seeded_paired.xlsx"
            expanded_path = os.path.expanduser(path)
            workbook.save(expanded_path)

    def test_generate_from_list_collection(self):
        column_definitions = _column_definitions_as_models()
        collection = _make_collection("list", ["sample1"])
        create = CreateWorkbookRequestForCollection(
            title=DEFAULT_TITLE,
            dataset_collection=collection,
            column_definitions=column_definitions,
        )
        workbook = generate_workbook_from_request_for_collection(create)
        if WRITE_TEST_WORKBOOKS:
            path = "~/test_workbook_seeded_from_collection.xlsx"
            expanded_path = os.path.expanduser(path)
            workbook.save(expanded_path)

    def test_generate_from_sample_sheet_collection(self):
        """Test generating workbook from existing sample_sheet collection (issue #21542)."""
        column_definitions = _column_definitions_as_models()
        collection = _make_collection("sample_sheet", ["sample1", "sample2"])
        create = CreateWorkbookRequestForCollection(
            title=DEFAULT_TITLE,
            dataset_collection=collection,
            column_definitions=column_definitions,
        )
        workbook = generate_workbook_from_request_for_collection(create)
        sheet = workbook.active
        assert sheet.title == DEFAULT_TITLE
        assert sheet["A1"].value == "Element Identifier"
        assert sheet["A2"].value == "sample1"
        assert sheet["A3"].value == "sample2"
        assert sheet["A4"].value is None

    def test_generate_from_sample_sheet_paired_collection(self):
        """Test generating workbook from existing sample_sheet:paired collection (issue #21542)."""
        column_definitions = _column_definitions_as_models()
        collection = _make_collection("sample_sheet:paired", ["paired_sample1"])
        create = CreateWorkbookRequestForCollection(
            title=DEFAULT_TITLE,
            dataset_collection=collection,
            column_definitions=column_definitions,
        )
        workbook = generate_workbook_from_request_for_collection(create)
        sheet = workbook.active
        assert sheet.title == DEFAULT_TITLE
        assert sheet["A1"].value == "Element Identifier"
        assert sheet["A2"].value == "paired_sample1"
        assert sheet["A3"].value is None


class TestWorkbookParsing:
    """Tests for workbook parsing functions."""

    def test_parse_xlsx(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_1.xlsx")
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=content_base64,
        )
        result = parse_workbook(parse_payload)
        rows = result.rows
        assert rows
        first_row = result.rows[0]
        assert first_row["url"] == "https://zenodo.org/records/3263975/files/DRR000770.fastqsanger.gz"
        assert first_row["replicate number"] == 1
        assert first_row["treatment"] == "treatment1"
        assert first_row["is control?"] is False
        second_row = result.rows[1]
        assert second_row["replicate number"] == 2
        assert second_row["treatment"] == "treatment1"

    def test_parse_tsv(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_1.tsv")
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=content_base64,
        )
        result = parse_workbook(parse_payload)
        rows = result.rows
        assert rows
        first_row = result.rows[0]
        assert first_row["url"] == "https://zenodo.org/records/3263975/files/DRR000770.fastqsanger.gz"
        assert first_row["replicate number"] == 1
        assert first_row["treatment"] == "treatment1"
        assert first_row["is control?"] is False
        second_row = result.rows[1]
        assert second_row["replicate number"] == 2
        assert second_row["treatment"] == "treatment1"

    def test_parse_with_dbkey_column(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_1_with_dbkey.xlsx")
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=content_base64,
        )
        result = parse_workbook(parse_payload)
        rows = result.rows
        assert rows
        first_row = result.rows[0]
        assert first_row["url"] == "https://zenodo.org/records/3263975/files/DRR000770.fastqsanger.gz"
        assert first_row["replicate number"] == 1
        assert first_row["treatment"] == "treatment1"
        assert first_row["is control?"] is False
        assert result.extra_columns[0].type == "dbkey"
        assert first_row["dbkey"] == "hg18"

    def test_parse_paired(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_paired.xlsx")
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet:paired",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=content_base64,
        )
        result = parse_workbook(parse_payload)
        rows = result.rows
        assert rows
        assert result.rows[0]["url"] == "https://zenodo.org/record/3554549/files/SRR1799908_forward.fastq"
        assert result.rows[0]["url_1"] == "https://zenodo.org/record/3554549/files/SRR1799908_reverse.fastq"
        assert result.rows[0]["replicate number"] == 1
        assert result.rows[0]["treatment"] == "treatment1"
        assert result.rows[0]["is control?"] is False

    def test_parse_paired_or_unpaired(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_paired_or_unpaired.xlsx")
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet:paired_or_unpaired",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=content_base64,
        )
        result = parse_workbook(parse_payload)
        rows = result.rows
        assert rows
        assert result.rows[0]["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
        assert result.rows[0]["url_1"] is None
        assert result.rows[0]["replicate number"] == 1
        assert result.rows[0]["treatment"] == "treatment1"
        assert result.rows[0]["is control?"] is False

        assert result.rows[1]["url"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
        assert result.rows[1]["url_1"] == "https://raw.githubusercontent.com/galaxyproject/galaxy/dev/test-data/4.bed"
        assert result.rows[1]["replicate number"] == 2
        assert result.rows[1]["treatment"] == "treatment2"
        assert result.rows[1]["is control?"] is True

    def test_parse_paired_tsv_longer_than_sniff_sample(self):
        header = [
            "URI 1 (forward)",
            "URI 2 (reverse)",
            "Element identifier",
            "replicate number",
            "treatment",
            "is control?",
        ]
        rows = [
            [
                f"https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR123/00{i}/SRR12345{i:02d}/SRR12345{i:02d}_1.fastq.gz",
                f"https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR123/00{i}/SRR12345{i:02d}/SRR12345{i:02d}_2.fastq.gz",
                f"SRR12345{i:02d}",
                str(i),
                "treatment1",
                "false",
            ]
            for i in range(1, 21)
        ]
        tsv = "\n".join("\t".join(row) for row in [header, *rows])
        assert len(tsv) > 1024
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet:paired",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=base64.b64encode(tsv.encode("utf-8")).decode("utf-8"),
        )
        result = parse_workbook(parse_payload)
        assert len(result.rows) == 20
        assert result.rows[19]["url_1"] == rows[19][1]
        assert result.rows[19]["list_identifiers"] == "SRR1234520"
        assert result.rows[19]["replicate number"] == 20

    def test_parse_extra_columns_after_unrecognized_column(self):
        tsv = "\n".join(
            [
                "URI\tElement identifier\treplicate number\ttreatment\tis control?\tNotes\tdbkey",
                "https://example.org/s1.fastq.gz\ts1\t1\ttreatment1\tfalse\tlow coverage\thg38",
            ]
        )
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=TEST_COLUMN_DEFINITIONS_1,
            content=base64.b64encode(tsv.encode("utf-8")).decode("utf-8"),
        )
        result = parse_workbook(parse_payload)
        assert [column.type for column in result.extra_columns] == ["dbkey"]
        assert result.rows[0]["dbkey"] == "hg38"
        assert result.rows[0]["is control?"] is False

    @pytest.mark.parametrize("workbook_format", ["xlsx", "tsv"])
    def test_parse_extra_column_after_many_unrecognized_columns(self, workbook_format: str):
        unrecognized = [f"note {i}" for i in range(60)]
        blank = [""] * 60
        rows = [
            ["URI", "Element identifier", "replicate number", "treatment", "is control?", *unrecognized, "dbkey"],
            ["https://example.org/s1.fastq.gz", "s1", "1", "treatment1", "false", *unrecognized, "hg38"],
            ["", "", "", "", "", *unrecognized, ""],
            ["https://example.org/s2.fastq.gz", "s2", "2", "none", "true", *blank, "mm10"],
        ]
        result = parse_workbook(_parse_payload(_workbook_base64(rows, workbook_format)))
        assert [column.type for column in result.extra_columns] == ["dbkey"]
        assert [(row["list_identifiers"], row["treatment"], row["dbkey"]) for row in result.rows] == [
            ("s1", "treatment1", "hg38"),
            ("s2", "none", "mm10"),
        ]

    def test_parse_creates_no_cells_for_the_empty_positions_of_a_wide_xlsx_sheet(self, monkeypatch):
        width = 400
        titles = ["URI", "Element identifier", "replicate number", "treatment", "is control?"]
        workbook = Workbook()
        workbook.active.append([*titles, *[f"note {i}" for i in range(width - len(titles) - 1)], "dbkey"])
        for i in range(50):
            workbook.active.append([f"https://example.org/s{i}.fastq.gz", f"s{i}", 1, "none", True])
        loaded: list[workbook_util.ExcelReadOnlyWorkbook] = []

        def load(content: str) -> workbook_util.ExcelReadOnlyWorkbook:
            workbook = workbook_util.load_workbook_from_base64(content)
            assert isinstance(workbook, workbook_util.ExcelReadOnlyWorkbook)
            loaded.append(workbook)
            return workbook

        monkeypatch.setattr(
            "galaxy.model.dataset_collections.types.sample_sheet_workbook.load_workbook_from_base64", load
        )
        result = parse_workbook(_parse_payload(_xlsx_base64(workbook)))
        assert len(result.rows) == 50
        assert result.rows[0]["dbkey"] is None
        # Reading the titles looks at one cell past the last title.
        assert len(loaded[0]._workbook.active._cells) <= width + 50 * len(titles) + 1

    def test_parse_from_collection(self):
        content_base64 = _unittest_file_to_base64("filled_in_workbook_from_collection.xlsx")
        collection = _make_collection("list", ["sample1"])
        parse_payload = ParseWorkbookForCollection(
            column_definitions=_column_definitions_as_models(),
            dataset_collection=collection,
            content=content_base64,
        )
        result = parse_workbook_for_collection(parse_payload)
        rows = result.rows
        assert rows

    def test_parse_tsv_with_quoted_text_in_last_column(self):
        column_definitions = [{"name": "notes", "type": "string", "optional": True}]
        tsv = 'URI\tElement identifier\tnotes\nhttps://example.org/a.fq\ta\tsay "hi"\nhttps://example.org/b.fq\tb\tok\n'
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=column_definitions,
            content=base64.b64encode(tsv.encode("utf-8")).decode("utf-8"),
        )
        result = parse_workbook(parse_payload)
        assert result.rows == [
            {"url": "https://example.org/a.fq", "list_identifiers": "a", "notes": 'say "hi"'},
            {"url": "https://example.org/b.fq", "list_identifiers": "b", "notes": "ok"},
        ]

    def test_parse_semicolon_csv(self):
        column_definitions = [{"name": "notes", "type": "string", "optional": True}]
        csv = "URI;Element identifier;notes\nhttps://example.org/a.fq;a;first\nhttps://example.org/b.fq;b;second\n"
        parse_payload = ParseWorkbook(
            collection_type="sample_sheet",
            column_definitions=column_definitions,
            content=base64.b64encode(csv.encode("utf-8")).decode("utf-8"),
        )
        result = parse_workbook(parse_payload)
        assert [row["notes"] for row in result.rows] == ["first", "second"]

    def test_parse_generated_workbook_without_data_has_no_rows(self):
        result = parse_workbook(_parse_payload(_xlsx_base64(_generated_workbook([]))))
        assert result.rows == []

    def test_parse_generated_workbook_reads_rows_beside_instructions(self):
        data = TEST_DATA[:5]
        result = parse_workbook(_parse_payload(_xlsx_base64(_generated_workbook(data))))
        assert [row["url"] for row in result.rows] == [row[0] for row in data]
        assert [row["is control?"] for row in result.rows] == [row[4] for row in data]

    def test_parse_ignores_trailing_rows_of_empty_cells(self):
        tsv = "URI\tElement identifier\treplicate number\ttreatment\tis control?\nhttps://example.org/a.fq\ta\t1\tnone\tTRUE\n\t\t\t\t\n"
        result = parse_workbook(_parse_payload(base64.b64encode(tsv.encode("utf-8")).decode("utf-8")))
        assert [row["list_identifiers"] for row in result.rows] == ["a"]

    def test_parse_xlsx_skips_blank_rows(self):
        workbook = _generated_workbook([TEST_DATA[0], [], TEST_DATA[1], [], [], TEST_DATA[2]])
        result = parse_workbook(_parse_payload(_xlsx_base64(workbook)))
        assert [row["list_identifiers"] for row in result.rows] == ["DRR000770", "DRR000771", "DRR000772"]

    def test_parse_tsv_skips_blank_rows(self):
        tsv = (
            "URI\tElement identifier\treplicate number\ttreatment\tis control?\n"
            "https://example.org/a.fq\ta\t1\tnone\tTRUE\n"
            "\n"
            "\t\t\t\t\n"
            "https://example.org/b.fq\tb\t2\tnone\tFALSE\n"
        )
        result = parse_workbook(_parse_payload(base64.b64encode(tsv.encode("utf-8")).decode("utf-8")))
        assert [row["list_identifiers"] for row in result.rows] == ["a", "b"]

    def test_parse_generated_workbook_with_added_columns_over_instructions(self):
        # Columns F and G are added metadata; the instructions' labels are left in G below the data.
        workbook = _generated_workbook([row + ["hg38", "note"] for row in TEST_DATA[:2]])
        workbook.active.cell(row=1, column=6, value="Genome")
        workbook.active.cell(row=1, column=7, value="Info")
        assert workbook.active.cell(row=4, column=7).value == "> 1."
        result = parse_workbook(_parse_payload(_xlsx_base64(workbook)))
        assert [(row["list_identifiers"], row["dbkey"], row["info"]) for row in result.rows] == [
            ("DRR000770", "hg38", "note"),
            ("DRR000771", "hg38", "note"),
        ]

    def test_parse_rejects_row_with_values_but_no_uri(self):
        workbook = _generated_workbook([TEST_DATA[0], [None, "DRR000771", 0, None, False], TEST_DATA[2]])
        with pytest.raises(RequestParameterInvalidException) as exception_info:
            parse_workbook(_parse_payload(_xlsx_base64(workbook)))
        assert str(exception_info.value).startswith('Row 3 has values but nothing in the "URI" column.')

    def test_parse_rejects_row_holding_only_zero_and_false(self):
        # 0 and FALSE are answers a user typed, so the row is not a blank one to skip.
        workbook = _generated_workbook([TEST_DATA[0], [None, None, 0, None, False]])
        with pytest.raises(RequestParameterInvalidException) as exception_info:
            parse_workbook(_parse_payload(_xlsx_base64(workbook)))
        assert str(exception_info.value).startswith('Row 3 has values but nothing in the "URI" column.')

    def test_parse_for_collection_skips_blank_rows(self):
        collection = _make_collection("list", ["sample1", "sample2"])
        result = parse_workbook_for_collection(
            _parse_for_collection_payload(
                collection, [["sample1", 1, "treatment1", True], [], ["sample2", 2, "treatment2", False]]
            )
        )
        assert [(row["list_identifiers"], row["treatment"]) for row in result.rows] == [
            ("sample1", "treatment1"),
            ("sample2", "treatment2"),
        ]

    def test_parse_for_collection_rejects_row_with_values_but_no_element_identifier(self):
        collection = _make_collection("list", ["sample1", "sample2"])
        payload = _parse_for_collection_payload(collection, [["sample1", 1, "none", True], [None, 2, "none", False]])
        with pytest.raises(RequestParameterInvalidException) as exception_info:
            parse_workbook_for_collection(payload)
        assert str(exception_info.value).startswith('Row 3 has values but nothing in the "Element Identifier" column.')


class TestListToSampleSheetCollectionType:
    """Tests for _list_to_sample_sheet_collection_type() function."""

    def test_converts_list_types(self):
        """Test conversion of list types to sample_sheet types."""
        assert _list_to_sample_sheet_collection_type("list") == "sample_sheet"
        assert _list_to_sample_sheet_collection_type("list:paired") == "sample_sheet:paired"
        assert _list_to_sample_sheet_collection_type("list:paired_or_unpaired") == "sample_sheet:paired_or_unpaired"

    def test_passthrough_sample_sheet_types(self):
        """Test that sample_sheet types pass through unchanged (issue #21542 fix)."""
        assert _list_to_sample_sheet_collection_type("sample_sheet") == "sample_sheet"
        assert _list_to_sample_sheet_collection_type("sample_sheet:paired") == "sample_sheet:paired"
        assert (
            _list_to_sample_sheet_collection_type("sample_sheet:paired_or_unpaired")
            == "sample_sheet:paired_or_unpaired"
        )
        assert _list_to_sample_sheet_collection_type("sample_sheet:record") == "sample_sheet:record"

    def test_all_sample_sheet_types_passthrough(self):
        """Test all types in SAMPLE_SHEET_COLLECTION_TYPES pass through."""
        for collection_type in SAMPLE_SHEET_COLLECTION_TYPES:
            result = _list_to_sample_sheet_collection_type(collection_type)
            assert result == collection_type

    def test_invalid_type_raises_exception(self):
        """Test that invalid types raise RequestParameterInvalidException."""
        with pytest.raises(RequestParameterInvalidException):
            _list_to_sample_sheet_collection_type("invalid_type")

        with pytest.raises(RequestParameterInvalidException):
            _list_to_sample_sheet_collection_type("paired")

        with pytest.raises(RequestParameterInvalidException):
            _list_to_sample_sheet_collection_type("")

    def test_list_record_raises_not_implemented(self):
        """Test that list:record raises NotImplementedError (WIP)."""
        with pytest.raises(NotImplementedError):
            _list_to_sample_sheet_collection_type("list:record")
