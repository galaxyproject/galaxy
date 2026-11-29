import pytest

from galaxy.datatypes import sniff
from galaxy.datatypes.proteomics import Sdrf
from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.datatypes.sniff import (
    FilePrefix,
    get_test_fname,
)
from .util import MockDataset

SDRF_HEADER = [
    "source name",
    "characteristics[organism]",
    "assay name",
    "technology type",
    "comment[data file]",
    "factor value[phenotype]",
]


def _write_sdrf(path, header, rows=(("Sample 1", "Homo sapiens", "run 1", "proteomic profiling", "1.raw", "normal"),)):
    lines = ["\t".join(header)]
    lines.extend("\t".join(row) for row in rows)
    path.write_text("\n".join(lines) + "\n")
    return path


def _sniff(filename):
    # sniff_prefix is the typed hook, Sdrf.sniff is assembled by the
    # build_sniff_from_prefix decorator
    return Sdrf().sniff_prefix(FilePrefix(filename))


def test_sniff():
    assert _sniff(get_test_fname("test.sdrf.tsv"))


@pytest.mark.parametrize("fname", ["test.peplist", "test.psms", "test.mztab", "sbol.v2.crispr_example.xml"])
def test_sniff_other_formats(fname):
    assert not _sniff(get_test_fname(fname))


def test_sniff_requires_characteristics(tmp_path):
    # `source name` and `comment[data file]` alone are too generic to be SDRF
    path = tmp_path / "generic.tsv"
    _write_sdrf(path, ["source name", "assay name", "comment[data file]"])
    assert not _sniff(str(path))


def test_sniff_is_case_insensitive_and_handles_bom(tmp_path):
    path = tmp_path / "test.sdrf.tsv"
    _write_sdrf(path, ["Source Name", "Characteristics[Organism]", "Comment[Data File]", "Factor Value[phenotype]"])
    assert _sniff(str(path))
    path.write_text("\ufeff" + path.read_text())
    assert _sniff(str(path))


def test_sniff_handles_crlf(tmp_path):
    path = tmp_path / "test.sdrf.tsv"
    path.write_bytes(_write_sdrf(path, SDRF_HEADER).read_text().replace("\n", "\r\n").encode())
    assert _sniff(str(path))


def test_sniff_empty_file(tmp_path):
    path = tmp_path / "empty.sdrf.tsv"
    path.write_text("")
    assert not _sniff(str(path))


def test_set_meta_column_names(tmp_path):
    dataset = MockDataset(id=1)
    dataset.set_file_name(str(_write_sdrf(tmp_path / "test.sdrf.tsv", SDRF_HEADER)))
    Sdrf().set_meta(dataset)  # type: ignore [arg-type]
    assert dataset.metadata.columns == len(SDRF_HEADER)
    assert dataset.metadata.column_names == SDRF_HEADER
    # the header line is part of the leading data lines, as for all tabular types
    assert dataset.metadata.data_lines == 2


def test_registration():
    registry = example_datatype_registry_for_sample()
    sdrf = registry.get_datatype_by_extension("sdrf.tsv")
    tabular = registry.get_datatype_by_extension("tabular")

    assert isinstance(sdrf, Sdrf)
    assert sdrf.edam_format == "format_4050"
    assert registry.edam_formats["sdrf.tsv"] == "format_4050"

    # tools requesting plain tabular input accept SDRF datasets
    assert sdrf.matches_any([tabular])
    direct_match, converted_ext, converted_dataset = registry.find_conversion_destination_for_dataset_by_extensions(
        "sdrf.tsv", [tabular]
    )
    assert direct_match
    assert converted_ext is None
    assert converted_dataset is None

    # SDRF datasets work as inputs of tools asking for tabular, tsv or csv data
    assert sdrf.matches_any([tabular, registry.get_datatype_by_extension("tsv")])


def test_sniffer_takes_precedence_over_tsv():
    registry = example_datatype_registry_for_sample()
    # the SDRF sniffer is registered before the TSV sniffer
    assert sniff.guess_ext(get_test_fname("test.sdrf.tsv"), registry.sniff_order) == "sdrf.tsv"
    # plain tables are still detected as tabular data
    assert sniff.guess_ext(get_test_fname("test.peplist"), registry.sniff_order) == "peplist"
    assert sniff.guess_ext(get_test_fname("1.bed"), registry.sniff_order) == "bed"


@pytest.mark.parametrize(
    "filename, expected_ext",
    [
        ("PXD001819.sdrf.tsv", "sdrf.tsv"),
        ("test.sdrf.tsv", "sdrf.tsv"),
        ("PXD001819.tsv", "tsv"),
    ],
)
def test_infer_from_filename(filename, expected_ext):
    registry = example_datatype_registry_for_sample()
    assert registry.get_datatype_from_filename(filename).file_ext == expected_ext
