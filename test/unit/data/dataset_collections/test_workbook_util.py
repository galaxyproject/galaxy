import base64
from io import StringIO

from galaxy.model.dataset_collections.workbook_util import (
    _sniff_sample,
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
