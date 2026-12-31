import csv
import json
import tempfile
from typing import (
    Any,
    cast,
)

import pytest

from galaxy.datatypes.interval import (
    Bed,
    Interval,
)
from galaxy.datatypes.tabular import (
    column_index_header_cell,
    CSV,
    GeoCSV,
    MAX_DATA_LINES,
    Pileup,
    Sam,
    Tabular,
    TSV,
)
from galaxy.exceptions import (
    MalformedContents,
    RequestParameterInvalidException,
)
from .util import (
    MockDataset,
    MockMetadata,
)


def _write_delimited(path, datatype, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, dialect=datatype.dialect).writerows(rows)


@pytest.mark.parametrize("datatype", [CSV(), TSV()], ids=["csv", "tsv"])
def test_delimited_display_peek_keeps_header_line_in_rows(tmp_path, datatype):
    # The column index shows the names, and the header line is still shown as a line of the file.
    source = tmp_path / f"input.{datatype.file_ext}"
    _write_delimited(source, datatype, [["name", "value"], ["first", "1"]])
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    datatype.set_meta(dataset)
    cast(Any, dataset.metadata).spec = {}
    cast(Any, dataset).peek = source.read_text()

    html = datatype.display_peek(dataset)

    assert column_index_header_cell("1", "name") in html
    assert "<td>name</td>" in html
    assert "<td>first</td>" in html


@pytest.mark.parametrize("datatype", [CSV(), TSV()], ids=["csv", "tsv"])
@pytest.mark.parametrize(
    "header, rows",
    [
        (["name", "value"], []),
        (["name", "value"], [["first", "1"]]),
        (["name", "value"], [["first", "1"], ["second", "text"]]),
        (["name", "value"], [["first\nnext\rline", "1"], ["second", "2"]]),
        (["name\ncontinued", "value"], [["first", "1"]]),
        (["name\ncontinued", "value"], [["first\nnext", "1"], ["second\nnext", "2"]]),
    ],
    ids=["header_only", "one_row", "two_rows", "multiline_cell", "multiline_header", "multiline_both"],
)
def test_delimited_metadata_counts_logical_records(tmp_path, datatype, header, rows):
    source = tmp_path / f"input.{datatype.file_ext}"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, dialect=datatype.dialect)
        writer.writerow(header)
        writer.writerows(rows)
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    datatype.set_meta(dataset)
    assert dataset.metadata.data_lines == len(rows)
    assert dataset.metadata.comment_lines == 1
    assert dataset.metadata.columns == 2
    assert dataset.metadata.column_names == header
    assert dataset.metadata.delimiter == datatype.dialect.delimiter
    # Type inference remains based on the first data record, not a later one.
    assert dataset.metadata.column_types == (["str", "int"] if rows else [])


@pytest.mark.parametrize("datatype", [CSV(), TSV()], ids=["csv", "tsv"])
def test_delimited_metadata_empty_input(tmp_path, datatype):
    source = tmp_path / f"empty.{datatype.file_ext}"
    source.touch()
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    datatype.set_meta(dataset)
    assert dataset.metadata.data_lines == 0
    assert dataset.metadata.comment_lines == 0
    assert dataset.metadata.column_types == []
    assert dataset.metadata.columns == 0
    assert dataset.metadata.column_names == []


@pytest.mark.parametrize(
    "datatype, content, value",
    [
        (CSV(), 'name,count,score\n"alpha, one",1,1.5\n"say ""hi""",2,2.5\nbeta,,3.5\n', "alpha, one"),
        (TSV(), 'name\tcount\tscore\n"alpha\tone"\t1\t1.5\n"say ""hi"""\t2\t2.5\nbeta\t\t3.5\n', "alpha\tone"),
    ],
    ids=["csv", "tsv"],
)
def test_delimited_dataprovider_parses_quoted_values(tmp_path, datatype, content, value):
    source = tmp_path / f"input.{datatype.file_ext}"
    source.write_text(content)
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    cast(Any, dataset).datatype = datatype
    datatype.set_meta(dataset)
    rows = list(datatype.dataset_column_dataprovider(dataset, indeces=[0, 1, 2]))
    assert rows[1:] == [[value, 1, 1.5], ['say "hi"', 2, 2.5], ["beta", None, 3.5]]


@pytest.mark.parametrize(
    "datatype, content",
    [
        (CSV(), 'name,count\n"first\nnext",1\n\nsecond,2\n'),
        (TSV(), 'name\tcount\n"first\nnext"\t1\n\nsecond\t2\n'),
    ],
    ids=["csv", "tsv"],
)
def test_delimited_dataprovider_keeps_quoted_newlines_in_their_record(tmp_path, datatype, content):
    source = tmp_path / f"input.{datatype.file_ext}"
    source.write_text(content)
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    cast(Any, dataset).datatype = datatype
    datatype.set_meta(dataset)
    rows = list(datatype.dataset_column_dataprovider(dataset, indeces=[0, 1]))
    assert rows == [["name", None], ["first\nnext", 1], ["second", 2]]
    rows = list(datatype.dataset_column_dataprovider(dataset, indeces=[0, 1], offset=1, limit=1))
    assert rows == [["first\nnext", 1]]


@pytest.mark.parametrize("datatype", [CSV(), TSV()], ids=["csv", "tsv"])
def test_delimited_dataprovider_rejects_unclosed_quote(tmp_path, datatype):
    source = tmp_path / f"input.{datatype.file_ext}"
    delimiter = datatype.dialect.delimiter
    source.write_text(f'name{delimiter}count\n"first{delimiter}1\n' + f"row{delimiter}2\n" * 30000)
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    cast(Any, dataset).datatype = datatype
    dataset.metadata = MockMetadata(delimiter=delimiter, column_types=["str", "int"])
    with pytest.raises(MalformedContents, match="CSV reader error - line"):
        list(datatype.dataset_column_dataprovider(dataset, indeces=[0, 1], limit=2))


def test_tabular_dataprovider_ignores_quotes(tmp_path):
    source = tmp_path / "input.tabular"
    source.write_text('"alpha\tone"\t1\n')
    datatype = Tabular()
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    cast(Any, dataset).datatype = datatype
    datatype.set_meta(dataset)  # type: ignore [arg-type]
    rows = list(datatype.dataset_column_dataprovider(dataset, indeces=[0, 1]))  # type: ignore [arg-type]
    assert rows == [['"alpha', 'one"']]


def test_tabular_set_meta_large_file():
    with tempfile.NamedTemporaryFile(mode="w") as test_file:
        for _ in range(MAX_DATA_LINES + 1):
            test_file.write("A\tB\n")
        test_file.flush()
        dataset = MockDataset(id=1)
        dataset.set_file_name(test_file.name)
        Tabular().set_meta(dataset)  # type: ignore [arg-type]
        # data and comment lines are not stored if more than MAX_DATA_LINES
        assert dataset.metadata.data_lines is None
        assert dataset.metadata.comment_lines is None
        assert dataset.metadata.column_types == ["str", "str"]
        assert dataset.metadata.columns == 2
        assert dataset.metadata.delimiter == "\t"
        assert not hasattr(dataset.metadata, "column_names")


def test_tabular_set_meta_empty():
    """
    empty file
    """
    with tempfile.NamedTemporaryFile(mode="w") as test_file:
        test_file.flush()
        dataset = MockDataset(id=1)
        dataset.set_file_name(test_file.name)
        Tabular().set_meta(dataset)  # type: ignore [arg-type]
        # data and comment lines are not stored if more than MAX_DATA_LINES
        assert dataset.metadata.data_lines == 0
        assert dataset.metadata.comment_lines == 0
        assert dataset.metadata.column_types == []
        assert dataset.metadata.columns == 0
        assert dataset.metadata.delimiter == "\t"
        assert not hasattr(dataset.metadata, "column_names")


def test_tabular_set_meta_nearly_empty():
    """
    file just containing a single new line
    - empty lines are treated as comments
    """
    with tempfile.NamedTemporaryFile(mode="w") as test_file:
        test_file.write("\n")
        test_file.flush()
        dataset = MockDataset(id=1)
        dataset.set_file_name(test_file.name)
        Tabular().set_meta(dataset)  # type: ignore [arg-type]
        # data and comment lines are not stored if more than MAX_DATA_LINES
        assert dataset.metadata.data_lines == 0
        assert dataset.metadata.comment_lines == 1
        assert dataset.metadata.column_types == []
        assert dataset.metadata.columns == 0
        assert dataset.metadata.delimiter == "\t"
        assert not hasattr(dataset.metadata, "column_names")


def test_tabular_column_types():
    """
    file containing a single containing only tab characters terminated with a new line character
    - empty lines are treated as comments
    """
    with tempfile.NamedTemporaryFile(mode="w") as test_file:
        # 1st line has special treatment which we want to ignore in this test
        test_file.write("\t\t\t\t\n")
        # note that the 1st column of this line will be detected as None
        # but this is overwritten by the default column type (str) after
        # checking all lines
        test_file.write("\tstr\t23\t42.00\ta,b,c\n")
        test_file.flush()
        dataset = MockDataset(id=1)
        dataset.set_file_name(test_file.name)
        Tabular().set_meta(dataset)  # type: ignore [arg-type]
        # data and comment lines are not stored if more than MAX_DATA_LINES
        assert dataset.metadata.data_lines == 2
        assert dataset.metadata.comment_lines == 0
        assert dataset.metadata.column_types == ["str", "str", "int", "float", "list"]
        assert dataset.metadata.columns == 5
        assert dataset.metadata.delimiter == "\t"
        assert not hasattr(dataset.metadata, "column_names")


def test_tabular_column_types_override():
    """
    check that guessed column types can be improved
    by the types guessed for later lines
    overwriting is only possible in the following order None -> int -> float -> list -> str

    also check that more columns can be added by later lines
    """
    with tempfile.NamedTemporaryFile(mode="w") as test_file:
        # 1st line has special treatment which we want to ignore in this test
        test_file.write("\t\t\t\t\n")
        # note that the first column in detected as None which can be overwritten by int
        test_file.write("\t23\t42.00\ta,b,c\tstr\n")
        test_file.write("23\t42.0\t23,42.0\tstr\t42\tanother column\n")
        test_file.flush()
        dataset = MockDataset(id=1)
        dataset.set_file_name(test_file.name)
        Tabular().set_meta(dataset)  # type: ignore [arg-type]
        # data and comment lines are not stored if more than MAX_DATA_LINES
        assert dataset.metadata.data_lines == 3
        assert dataset.metadata.comment_lines == 0
        assert dataset.metadata.column_types == ["int", "float", "list", "str", "str", "str"]
        assert dataset.metadata.columns == 6
        assert dataset.metadata.delimiter == "\t"
        assert not hasattr(dataset.metadata, "column_names")


def test_tabular_display_peek_header_numbers_columns():
    dataset = MockDataset(id=1)
    dataset_for_peek = cast(Any, dataset)
    metadata = cast(Any, dataset.metadata)
    dataset_for_peek.peek = "question_id\tcurator_name\nensembl-grab-q1\tLG\n"
    metadata.columns = 2
    metadata.delimiter = "\t"
    metadata.column_names = None
    metadata.spec = MockMetadata()

    html = Tabular().display_peek(dataset)  # type: ignore [arg-type]

    assert f"<tr>{column_index_header_cell('1')}{column_index_header_cell('2')}</tr>" in html
    assert "<td>question_id</td>" in html


def test_tabular_display_peek_header_includes_metadata_column_names():
    dataset = MockDataset(id=1)
    dataset_for_peek = cast(Any, dataset)
    metadata = cast(Any, dataset.metadata)
    dataset_for_peek.peek = "FBgn0026562\t43868.5\nFBgn0039155\t735.9\n"
    metadata.columns = 2
    metadata.delimiter = "\t"
    metadata.column_names = ["GeneID", "Base mean"]
    metadata.spec = MockMetadata()

    html = Tabular().display_peek(dataset)  # type: ignore [arg-type]

    assert column_index_header_cell("1", "GeneID") + column_index_header_cell("2", "Base mean") in html
    assert "<td>FBgn0026562</td>" in html


def _dataset_with_metadata(tmp_path, datatype, text):
    source = tmp_path / f"input.{datatype.file_ext}"
    source.write_text(text)
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(source))
    metadata = cast(Any, dataset.metadata)
    metadata.spec = datatype.metadata_spec
    metadata.column_names = datatype.metadata_spec.column_names.no_value
    datatype.set_meta(dataset)
    cast(Any, dataset).peek = text
    return dataset


@pytest.mark.parametrize(
    "datatype, text, metadata_values, column_names",
    [
        (Bed(), "chr1\t100\t200\tfeature\t0\t+\n", {}, ["Chrom", "Start", "End", "Name", "Score", "Strand"]),
        (
            Bed(),
            "chr1\t100\t200\tfeature\t0\t+\n",
            {"column_names": ["Chrom", "Start", "End", "Feature"]},
            ["Chrom", "Start", "End", "Feature", "Score", "Strand"],
        ),
        (
            Pileup(),
            "chr1\t100\tA\t3\t.,.\tIII\n",
            {"chromCol": 1, "startCol": 2, "endCol": 2, "baseCol": 3},
            ["Chrom", "Start", "Base", None, None, None],
        ),
    ],
)
def test_preview_chunk_and_peek_name_the_same_columns(tmp_path, datatype, text, metadata_values, column_names):
    dataset = _dataset_with_metadata(tmp_path, datatype, text)
    metadata = cast(Any, dataset.metadata)
    for name, value in metadata_values.items():
        setattr(metadata, name, value)

    chunk = json.loads(datatype.get_chunk(cast(Any, None), dataset, 0, 1024))
    html = datatype.display_peek(dataset)

    assert chunk["column_names"] == column_names
    peek_cells = "".join(column_index_header_cell(str(i + 1), name) for i, name in enumerate(column_names))
    assert f"<tr>{peek_cells}</tr>" in html


def test_interval_preview_chunk_names_column_parameters(tmp_path):
    interval = Interval()
    dataset = _dataset_with_metadata(tmp_path, interval, "feature\tchr1\t100\t200\t+\n")
    metadata = cast(Any, dataset.metadata)
    metadata.chromCol, metadata.startCol, metadata.endCol, metadata.strandCol = 2, 3, 4, 5

    chunk = json.loads(interval.get_chunk(cast(Any, None), dataset, 0, 1024))

    assert chunk["column_names"] == [None, "Chrom", "Start", "End", "Strand"]


def test_column_index_header_cell_escapes_name():
    assert column_index_header_cell("1") == (
        '<th class="column-index-header" title="Column 1. Galaxy metadata, not part of the file.">'
        '<span class="column-index">'
        '<span class="column-number">1</span></span></th>'
    )
    assert column_index_header_cell("2", 'log2(FC) "<b>') == (
        '<th class="column-index-header" title="Column 2: log2(FC) &#34;&lt;b&gt;. Galaxy metadata, not part of the file.">'
        '<span class="column-index"><span class="column-number">2</span>'
        ' <span class="column-name">log2(FC) &#34;&lt;b&gt;</span></span></th>'
    )


@pytest.mark.parametrize(
    "value, expected",
    [("3", 3), (3, 3), ("0", 0), (" 7 ", 7), (None, None), ("", None), (3.0, 3), (["7"], 7), ([3], 3)],
)
def test_tabular_comment_lines_unwrap_stores_int(value, expected):
    spec = Tabular.metadata_spec["comment_lines"]
    unwrapped = spec.unwrap(value)
    assert unwrapped == expected
    assert type(unwrapped) is type(expected)
    assert spec.unwrap(unwrapped) == expected


@pytest.mark.parametrize("value", ["abc", "2.5", True, False, 3.7, [], ["3", "7"], [True], [3.7], [["7"]]])
def test_tabular_comment_lines_unwrap_rejects_non_integer(value):
    with pytest.raises(RequestParameterInvalidException):
        Tabular.metadata_spec["comment_lines"].unwrap(value)


@pytest.mark.parametrize("stored, expected", [("3", 3), (3, 3), (["7"], 7), (None, None), ("abc", "abc")])
def test_tabular_comment_lines_wrap_converts_stored_strings(stored, expected):
    assert Tabular.metadata_spec["comment_lines"].wrap(stored, None) == expected


def test_geocsv_sniff_quoted_header(tmp_path):
    path = tmp_path / "test.csv"
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, quoting=csv.QUOTE_ALL).writerows([["latitude", "longitude"], ["37.7", "-122.4"]])
    assert GeoCSV().sniff(str(path)) is True


@pytest.mark.parametrize(
    "header, is_geocsv",
    [
        ('"lat", "lon"', True),
        ("lat, lon", True),
        ('"latitude" , "longitude"', True),
        ('"name", "lon"', False),
    ],
)
def test_geocsv_sniff_header_with_spaces(tmp_path, header, is_geocsv):
    path = tmp_path / "test.csv"
    path.write_text(f"{header}\n37.7, -122.4\n")
    assert GeoCSV().sniff(str(path)) is is_geocsv


def test_sam_merge_keeps_first_header_and_all_reads(tmp_path):
    header = "@HD\tVN:1.6\n@SQ\tSN:ref\tLN:100\n"
    reads = [f"read{i}\t0\tref\t{i}\t60\t4M\t*\t0\t0\tACGT\tIIII\n" for i in range(1, 4)]
    split_files = []
    for i, read in enumerate(reads):
        split_file = tmp_path / f"part{i}.sam"
        split_file.write_text(header + read)
        split_files.append(str(split_file))
    output_file = tmp_path / "merged.sam"
    Sam.merge(split_files, str(output_file))
    assert output_file.read_text() == header + "".join(reads)
