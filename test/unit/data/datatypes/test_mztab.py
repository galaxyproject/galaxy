import pytest

from galaxy import util
from galaxy.datatypes import sniff
from galaxy.datatypes.proteomics import (
    MzTab,
    MzTab2,
)
from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.datatypes.sniff import (
    FilePrefix,
    get_test_fname,
)
from .util import (
    MockDataset,
    MockDatasetDataset,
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


def test_sniff_mztab2_1_example():
    assert MzTab2().sniff_prefix(FilePrefix(get_test_fname("test_2_1.mztab2"))) is True
    assert MzTab().sniff_prefix(FilePrefix(get_test_fname("test_2_1.mztab2"))) is False


def test_sniff_mztab2_skips_comments_and_blank_lines(tmp_path):
    path = _write(tmp_path, "COM\tfirst\nCOM\n\n" + MZTAB2_0.replace("2.0.0-M", "2.1.0-M"))
    assert MzTab2().sniff_prefix(FilePrefix(path)) is True


def test_sniffer_order():
    registry = example_datatype_registry_for_sample()
    assert sniff.guess_ext(get_test_fname("test_2_1.mztab2"), registry.sniff_order) == "mztab2"
    assert sniff.guess_ext(get_test_fname("test.mztab2"), registry.sniff_order) == "mztab2"
    assert sniff.guess_ext(get_test_fname("test.mztab"), registry.sniff_order) == "mztab"


def _dataset(path):
    dataset = MockDataset(1)
    dataset.set_file_name(path)
    dataset.dataset = MockDatasetDataset(path)
    return dataset


def _set_meta(path):
    dataset = _dataset(path)
    MzTab2().set_meta(dataset)
    return dataset


def test_set_meta_declared_profile():
    dataset = _set_meta(get_test_fname("test_2_1.mztab2"))
    assert dataset.metadata.mztab2_version == "2.1.0-M"
    assert dataset.metadata.mztab2_profile == "M+F+E"
    assert dataset.metadata.data_lines > 0


def test_set_meta_inferred_profile_2_0():
    dataset = _set_meta(get_test_fname("test.mztab2"))
    assert dataset.metadata.mztab2_version == "2.0.0-M"
    assert dataset.metadata.mztab2_profile == "M+S+F+E"


def test_set_meta_inferred_profile_metadata_only(tmp_path):
    assert _set_meta(_write(tmp_path, MZTAB2_0, name="x.mztab2")).metadata.mztab2_profile == "M"


TABLES = {"SMH": "SML", "SFH": "SMF", "SEH": "SME"}


def _tables(*headers, rows=True):
    out = ""
    for header in headers:
        out += f"\n{header}\tID\n"
        if rows:
            out += f"{TABLES[header]}\t1\n"
    return out


@pytest.mark.parametrize(
    "headers, expected",
    [
        (["SMH"], "M+S"),
        (["SFH"], "M+F"),
        (["SFH", "SEH"], "M+F+E"),
        (["SMH", "SFH", "SEH"], "M+S+F+E"),
        # accepted when inferred: 2.0 writers produce it
        (["SMH", "SFH"], "M+S+F"),
    ],
)
@pytest.mark.parametrize("rows", [True, False])
def test_set_meta_infers_profile_from_tables(tmp_path, headers, expected, rows):
    path = _write(tmp_path, MZTAB2_0 + _tables(*headers, rows=rows), name="x.mztab2")
    assert _set_meta(path).metadata.mztab2_profile == expected


def test_infer_profile_repeated_headers_do_not_grow_profile():
    lines = ["SMH\tSML_ID\n"] * 10_000 + ["SFH\tSMF_ID\n"] * 10_000
    assert MzTab2._infer_profile(lines) == "M+S+F"


def test_infer_profile_uses_canonical_order():
    assert MzTab2._infer_profile(["SFH\tSMF_ID", "SMH\tSML_ID", "SEH\tSME_ID"]) == "M+S+F+E"


def test_set_meta_repeated_table_headers(tmp_path):
    path = _write(tmp_path, MZTAB2_0 + "SMH\tID\n" * 5_000, name="x.mztab2")
    assert _set_meta(path).metadata.mztab2_profile == "M+S"


def test_set_meta_unknown_combination_has_no_profile(tmp_path):
    # SME without SMF is not an mzTab-M profile
    path = _write(tmp_path, MZTAB2_0 + _tables("SEH"), name="x.mztab2")
    assert _set_meta(path).metadata.mztab2_profile is None


def test_set_meta_unknown_declared_profile(tmp_path):
    content = MZTAB2_0.replace("MTD\tmzTab-ID\tTEST-1\n", "MTD\tmzTab-ID\tTEST-1\nMTD\tmzTab-profile\tX+Y\n")
    dataset = _set_meta(_write(tmp_path, content, name="x.mztab2"))
    assert dataset.metadata.mztab2_profile is None
    assert dataset.metadata.mztab2_version == "2.0.0-M"


def test_set_meta_with_bom_and_crlf(tmp_path):
    path = _write(tmp_path, "\ufeff" + MZTAB2_0.replace("\n", "\r\n"), name="x.mztab2")
    dataset = _set_meta(path)
    assert dataset.metadata.mztab2_version == "2.0.0-M"
    assert dataset.metadata.mztab2_profile == "M"


def test_set_meta_long_line_before_tables(tmp_path, monkeypatch):
    widths = []
    iter_start_of_line = util.iter_start_of_line

    def spy(fh, chunk_size=None):
        widths.append(chunk_size)
        return iter_start_of_line(fh, chunk_size)

    monkeypatch.setattr(util, "iter_start_of_line", spy)
    path = _write(tmp_path, MZTAB2_0 + "COM\t" + "x" * 3_000_000 + "\n" + _tables("SMH", "SFH"), name="x.mztab2")
    assert _set_meta(path).metadata.mztab2_profile == "M+S+F"
    # header and profile scans both bound the line length they read
    assert widths == [1024, 1024]


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0", "2.0.0-P", "x" * 1000, ""])
def test_set_meta_ignores_malformed_version(tmp_path, version):
    dataset = _set_meta(_write(tmp_path, MZTAB2_0.replace("2.0.0-M", version), name="x.mztab2"))
    assert dataset.metadata.mztab2_version is None


def test_set_meta_non_utf8_bytes(tmp_path):
    path = tmp_path / "x.mztab2"
    path.write_bytes(MZTAB2_0.encode() + b"MTD\ttitle\tcaf\xe9\n")
    dataset = _set_meta(str(path))
    assert dataset.metadata.mztab2_version == "2.0.0-M"


def test_set_meta_without_version_has_no_profile(tmp_path):
    # not an mzTab-M file: no version, so the tables are not scanned for a profile
    dataset = _set_meta(_write(tmp_path, "MTD\ttitle\tx\n" + _tables("SMH"), name="x.mztab2"))
    assert dataset.metadata.mztab2_version is None
    assert dataset.metadata.mztab2_profile is None


def _validate(path):
    return MzTab2().validate(_dataset(path))


@pytest.mark.parametrize("fname", ["test.mztab2", "test_2_1.mztab2"])
def test_validate_examples(fname):
    assert _validate(get_test_fname(fname)).state == "ok"


def test_validate_bom_crlf_and_leading_comments(tmp_path):
    content = "\ufeffCOM\tnote\r\n\r\n" + MZTAB2_0.replace("\n", "\r\n")
    assert _validate(_write(tmp_path, content, name="x.mztab2")).state == "ok"


def test_validate_non_utf8_bytes(tmp_path):
    path = tmp_path / "x.mztab2"
    path.write_bytes(MZTAB2_0.encode() + b"MTD\ttitle\tcaf\xe9\n")
    assert _validate(str(path)).state == "ok"


@pytest.mark.parametrize("version", ["2.0.0-M", "2.0.1-M", "2.1.0-M", "2.1.12-M"])
def test_validate_supported_versions(tmp_path, version):
    path = _write(tmp_path, MZTAB2_0.replace("2.0.0-M", version), name="x.mztab2")
    assert _validate(path).state == "ok"


@pytest.mark.parametrize("version", ["1.0.0", "2.0.0", "2.0.0-P", "2.2.0-M", "3.0.0-M", ""])
def test_validate_unsupported_version(tmp_path, version):
    path = _write(tmp_path, MZTAB2_0.replace("2.0.0-M", version), name="x.mztab2")
    result = _validate(path)
    assert result.state == "invalid"
    assert "mzTab-version" in result.message


def test_validate_message_caps_echoed_version(tmp_path):
    path = _write(tmp_path, MZTAB2_0.replace("2.0.0-M", "x" * 1000), name="x.mztab2")
    result = _validate(path)
    assert result.state == "invalid"
    assert "x" * 64 in result.message
    assert "x" * 65 not in result.message


@pytest.mark.parametrize(
    "content, expected",
    [
        ("MTD\ttitle\tx\n", "mzTab-version"),
        ("", "mzTab-version"),
        ("MTD\tmzTab-version\t2.0.0-M\n", "mzTab-ID"),
        ("MTD\tmzTab-version\t2.0.0-M\nMTD\ttitle\tx\nMTD\tmzTab-ID\tid\n", "mzTab-ID"),
        ("MTD\tmzTab-ID\tid\nMTD\tmzTab-version\t2.0.0-M\n", "mzTab-version"),
    ],
)
def test_validate_header_fields(tmp_path, content, expected):
    result = _validate(_write(tmp_path, content, name="x.mztab2"))
    assert result.state == "invalid"
    assert expected in result.message


def test_validate_does_not_judge_profile(tmp_path):
    # the profile list is still draft: unknown or discouraged values are not errors
    content = MZTAB2_0 + "MTD\tmzTab-profile\tM+S+F\n"
    assert _validate(_write(tmp_path, content, name="x.mztab2")).state == "ok"


def test_header_values_ignore_trailing_tabs(tmp_path):
    content = MZTAB2_0.replace("2.0.0-M\n", "2.0.0-M\t\t\t\n").replace("TEST-1\n", "TEST-1\t\t\t\n")
    path = _write(tmp_path, content, name="x.mztab2")
    assert _validate(path).state == "ok"
    dataset = _set_meta(path)
    assert dataset.metadata.mztab2_version == "2.0.0-M"
