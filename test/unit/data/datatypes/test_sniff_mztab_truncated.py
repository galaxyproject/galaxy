import pytest

from galaxy.datatypes.proteomics import (
    MzTab,
    MzTab2,
)
from galaxy.datatypes.sniff import (
    FilePrefix,
    get_test_fname,
)


@pytest.mark.parametrize("cut_into_line", [0, 1, 2, 3])
@pytest.mark.parametrize(
    "datatype_class, test_file",
    [(MzTab, "test.mztab"), (MzTab2, "test.mztab2")],
)
def test_mztab_sniff_ignores_cut_off_last_line(monkeypatch, tmp_path, datatype_class, test_file, cut_into_line):
    with open(get_test_fname(test_file), "rb") as fh:
        content = fh.read()
    # End the prefix `cut_into_line` bytes into the first SML line, leaving a fragment such as "S" or "SM".
    prefix_size = content.index(b"\nSML\t") + 1 + cut_into_line
    assert prefix_size < len(content)
    path = tmp_path / test_file
    path.write_bytes(content)
    monkeypatch.setattr("galaxy.datatypes.sniff.SNIFF_PREFIX_BYTES", prefix_size)
    assert FilePrefix(str(path)).truncated
    assert datatype_class().sniff(str(path))
