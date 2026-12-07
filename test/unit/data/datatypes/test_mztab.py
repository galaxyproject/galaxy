from galaxy.datatypes.proteomics import (
    MzTab,
    MzTab2,
)
from galaxy.datatypes.sniff import (
    FilePrefix,
    get_test_fname,
)

MZTAB2_0 = "COM\tsource example\nMTD\tmzTab-version\t2.0.0-M\nMTD\tmzTab-ID\tTEST-1\n"
MZTAB1 = (
    "MTD\tmzTab-version\t1.0 rc5\nMTD\tmzTab-mode\tSummary\nMTD\tmzTab-type\tIdentification\n"
    "MTD\tdescription\tTest\n"
)


def _write(tmp_path, content, name="test.mztab", encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(content.encode(encoding))
    return str(path)


def test_sniff_mztab2_with_bom(tmp_path):
    path = _write(tmp_path, "\ufeff" + MZTAB2_0)
    assert MzTab2().sniff_prefix(FilePrefix(path)) is True
    assert MzTab().sniff_prefix(FilePrefix(path)) is False


def test_sniff_mztab1_with_bom(tmp_path):
    path = _write(tmp_path, "\ufeff" + MZTAB1)
    assert MzTab().sniff_prefix(FilePrefix(path)) is True
    assert MzTab2().sniff_prefix(FilePrefix(path)) is False


def test_sniff_mztab2_crlf(tmp_path):
    path = _write(tmp_path, MZTAB2_0.replace("\n", "\r\n"))
    assert MzTab2().sniff_prefix(FilePrefix(path)) is True


def test_sniff_mztab2_existing_file():
    assert MzTab2().sniff_prefix(FilePrefix(get_test_fname("test.mztab2"))) is True
