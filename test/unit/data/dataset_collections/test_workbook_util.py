import base64
from datetime import (
    date,
    datetime,
    time,
    timedelta,
)
from io import StringIO

import pytest

from galaxy.model.dataset_collections.workbook_util import (
    _sniff_sample,
    cell_value_to_text,
    index_to_excel_column,
    load_workbook_from_base64,
)
from galaxy.util import CHUNK_SIZE
from galaxy.util.resources import resource_path


def test_index_to_excel_column():
    assert index_to_excel_column(0) == "A"
    assert index_to_excel_column(25) == "Z"
    assert index_to_excel_column(26) == "AA"
    assert index_to_excel_column(700) == "ZY"
    assert index_to_excel_column(701) == "ZZ"
    assert index_to_excel_column(702) == "AAA"


def test_load_workbook_from_base64():
    workbook_base64 = resource_path_to_base64("filled_in_workbook_1.xlsx")
    workbook = load_workbook_from_base64(workbook_base64)
    assert workbook is not None

    workbook_base64 = resource_path_to_base64("filled_in_workbook_1.tsv")
    workbook = load_workbook_from_base64(workbook_base64)
    assert workbook is not None


def test_sniff_sample_reads_whole_lines():
    row = "https://example.org/s1_R1.fastq.gz\thttps://example.org/s1_R2.fastq.gz\ts1\n"
    sample = _sniff_sample(StringIO(row * 100))
    assert len(sample) >= 1024
    assert sample == row * (len(sample) // len(row))


def test_sniff_sample_stops_at_an_over_long_line():
    header = "URI\tElement identifier\n"
    sample = _sniff_sample(StringIO(header + "x" * (10 * CHUNK_SIZE) + "\n"))
    assert sample == header + "x" * CHUNK_SIZE


def resource_path_to_base64(resource_name: str) -> str:
    resource_bytes = resource_path("galaxy.model.unittest_utils", resource_name).read_bytes()
    return base64.b64encode(resource_bytes).decode("utf-8")


@pytest.mark.parametrize(
    "value,text",
    [
        (None, None),
        ("", ""),
        ("001", "001"),
        (" padded ", " padded "),
        (1, "1"),
        (0, "0"),
        (-3, "-3"),
        (1.0, "1"),
        (-0.0, "0"),
        (1.5, "1.5"),
        (0.1, "0.1"),
        (1e-07, "1e-07"),
        (12345678901234567890, "12345678901234567890"),
        (9007199254740993.0, "9007199254740992"),
        (9.999e15, "9999000000000000"),
        (1e16, "1e+16"),
        (1e20, "1e+20"),
        (True, "TRUE"),
        (False, "FALSE"),
        (datetime(2026, 1, 15), "2026-01-15"),
        (datetime(2026, 1, 15, 13, 30), "2026-01-15 13:30:00"),
        (date(2026, 1, 15), "2026-01-15"),
        (time(13, 30), "13:30:00"),
        (timedelta(hours=1, minutes=30), "1:30:00"),
        (timedelta(hours=30), "30:00:00"),
        (timedelta(seconds=-5), "-0:00:05"),
        (timedelta(seconds=1, milliseconds=500), "0:00:01.5"),
    ],
)
def test_cell_value_to_text(value, text):
    assert cell_value_to_text(value) == text
