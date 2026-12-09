import gzip
import json
import os
import subprocess
import sys

import pytest

from galaxy.datatypes.sequence import (
    _toc_count,
    Fasta,
    FastqSanger,
    FastqSolexa,
    PearsonFasta,
    SequenceSplitLocations,
)
from galaxy.datatypes.sniff import (
    FilePrefix,
    get_test_fname,
)
from galaxy.util import galaxy_directory
from galaxy.util.bunch import Bunch
from .util import (
    get_dataset,
    MockDatasetDataset,
)


@pytest.mark.parametrize(
    "input_file",
    [
        "1.fasta",
        "1.fasta.gz",
    ],
)
def test_fasta_set_meta(input_file):
    b = Fasta()
    with get_dataset("1.fasta") as dataset:
        b.set_meta(dataset=dataset)
        assert dataset.metadata.data_lines == 2
        assert dataset.metadata.sequences == 1


def test_pearson_fasta_set_meta():
    b = PearsonFasta()
    with get_dataset("sequence.pearson_fasta") as dataset:
        b.set_meta(dataset=dataset)
        # the 3 leading ';' lines are not counted
        assert dataset.metadata.data_lines == 5
        assert dataset.metadata.sequences == 2


@pytest.mark.parametrize(
    "content,expected",
    [
        (b";~ fhr: 0.3\n;~ title: t\n>s1 desc\nACGT\n>s2\nGG\n", True),
        (b";LCBO - Prolactin precursor - Bovine\n>LCBO\nMDSKGSSQKGSRLLLLLVVSNLLLCQGVVS\n", True),
        (b"\n;~ a: 1\n\n;~ b: 2\n\n>s1\nACGT\n", True),
        (b";~ a: 1\r\n;~ b: 2\r\n>s1\r\nACGT\r\n", True),
        (b">s1\nACGT\n", False),  # plain FASTA
        (b";~ a: 1\n;~ b: 2\n", False),  # comments only
        (b";~ a: 1\nhello\n>s1\nACGT\n", False),  # text between comments and header
        (b";~ a: 1\n# x\n>s1\nACGT\n", False),
        (b"# x\n;~ a: 1\n>s1\nACGT\n", False),
        (b"  ;~ a: 1\n>s1\nACGT\n", False),  # ';' not in the first column
        (b";~ a: 1\n >s1\nACGT\n", False),  # '>' not in the first column
        (b";~ a: 1\n>s1\n", False),  # header without sequence
        (b";~ a: 1\n>s1\n>s2\nACGT\n", False),
        (b";~ a: 1\n>s1\nGGGAAACCC\n(((...)))\n", False),  # DotBracket
        (b";~ a: 1\n>r1\n40 40 39 38\n", False),  # qual454
        (b";~ a: 1\n>2_15_85_F3\nT2130210130123030023\n", False),  # csfasta
        (b"; zone file\n$TTL 3600\n", False),
    ],
)
def test_pearson_fasta_sniff(tmp_path, content, expected):
    path = tmp_path / "input"
    path.write_bytes(content)
    assert PearsonFasta().sniff_prefix(FilePrefix(str(path))) is expected


@pytest.mark.parametrize(
    "fastq_type,input_file",
    [
        [FastqSanger, "1.fastqsanger"],
        [FastqSanger, "1.fastqsanger.gz"],
        [FastqSanger, "1.fastqsanger.bz2"],
        [FastqSolexa, "1.fastqssolexa"],
    ],
)
def test_fastqsanger_set_meta(fastq_type, input_file):
    b = fastq_type()
    with get_dataset("1.fastqsanger") as dataset:
        dataset.dataset = MockDatasetDataset(dataset.get_file_name())
        b.set_meta(dataset=dataset)
        assert dataset.metadata.data_lines == 8
        assert dataset.metadata.sequences == 2


class _SplitDataset:
    """The shared dataset mocks don't implement get_converted_files_by_type(), needed by the FQTOC path."""

    def __init__(self, file_name, sequences=None, fqtoc=None):
        self.file_name = file_name
        self.metadata = Bunch(sequences=sequences)
        self.copied_from_library_dataset_dataset_association = None
        self.fqtoc = fqtoc

    def get_file_name(self):
        return self.file_name

    def get_converted_files_by_type(self, type):
        return self.fqtoc if type == "fqtoc" else None


def _split_and_extract(tmp_path, input_dataset, split_size, split_mode="number_of_parts"):
    part_dirs = []

    def new_dir():
        part_dir = tmp_path / f"task_{len(part_dirs)}"
        part_dir.mkdir()
        part_dirs.append(part_dir)
        return str(part_dir)

    FastqSanger.split([input_dataset], new_dir, {"split_mode": split_mode, "split_size": split_size})
    name = os.path.basename(input_dataset.get_file_name())
    output = []
    for part_dir in part_dirs:
        with open(part_dir / f"split_info_{name}.json") as f:
            FastqSanger.process_split_file(json.load(f))
        part_path = part_dir / name
        if name.endswith(".gz"):
            with gzip.open(part_path, "rt") as gz:
                output.append(gz.read())
        else:
            output.append(part_path.read_text())
    return output


READS = [f"@read{i}\nACGT\n+\nIIII\n" for i in range(10)]


@pytest.mark.parametrize("sequences_metadata", [10, None])
@pytest.mark.parametrize("parts", [3, 4, 12])
def test_fastq_split_number_of_parts_keeps_every_read(tmp_path, sequences_metadata, parts):
    input_file = tmp_path / "input.fastqsanger"
    input_file.write_text("".join(READS))
    output = _split_and_extract(tmp_path, _SplitDataset(str(input_file), sequences=sequences_metadata), parts)
    assert len(output) == min(parts, len(READS))
    assert "".join(output) == "".join(READS)


@pytest.mark.parametrize("legacy_float_count", [False, True])
@pytest.mark.parametrize("parts", [1, 4])
def test_fastq_split_with_fqtoc(tmp_path, legacy_float_count, parts):
    input_file = tmp_path / "input.fastqsanger"
    input_file.write_text("".join(READS))
    toc_file = tmp_path / "input.fqtoc"
    if legacy_float_count:
        # what fastq_to_fqtoc.py used to write
        end = input_file.stat().st_size
        toc_file.write_text(f'{{"sections" : [{{"start":"0","end":"{end}","sequences":"10.0"}}]}}\n')
    else:
        converter = os.path.join(galaxy_directory(), "lib/galaxy/datatypes/converters/fastq_to_fqtoc.py")
        subprocess.check_call([sys.executable, converter, str(input_file), str(toc_file)])
        with open(toc_file) as f:
            section = json.load(f)["sections"][0]
        assert isinstance(section["sequences"], int)
    toc = _SplitDataset(str(toc_file))
    output = _split_and_extract(tmp_path, _SplitDataset(str(input_file), sequences=10, fqtoc=toc), parts)
    assert len(output) == parts
    assert "".join(output) == "".join(READS)


@pytest.mark.parametrize("parts", [1, 2, 4])
def test_fastq_split_with_fqtoc_compressed(tmp_path, parts):
    member1 = gzip.compress("".join(READS[:5]).encode())
    member2 = gzip.compress("".join(READS[5:]).encode())
    input_file = tmp_path / "input.fastqsanger.gz"
    input_file.write_bytes(member1 + member2)
    toc_file = tmp_path / "input.fqtoc"
    toc_file.write_text(
        json.dumps(
            {
                "sections": [
                    {"start": 0, "end": len(member1), "sequences": 5},
                    {"start": len(member1), "end": len(member1) + len(member2), "sequences": 5},
                ]
            }
        )
    )
    toc = _SplitDataset(str(toc_file))
    output = _split_and_extract(tmp_path, _SplitDataset(str(input_file), sequences=10, fqtoc=toc), parts)
    assert len(output) == parts
    assert "".join(output) == "".join(READS)


@pytest.mark.parametrize("reads,expected_parts", [(READS, 3), ([], 1)])
def test_fastq_split_to_size(tmp_path, reads, expected_parts):
    input_file = tmp_path / "input.fastqsanger"
    input_file.write_text("".join(reads))
    output = _split_and_extract(
        tmp_path, _SplitDataset(str(input_file), sequences=len(reads)), 4, split_mode="to_size"
    )
    assert len(output) == expected_parts
    assert "".join(output) == "".join(reads)


@pytest.mark.parametrize("value,expected", [(10, 10), ("10", 10), ("10.0", 10)])
def test_toc_count(value, expected):
    assert _toc_count(value) == expected


def test_fqtoc_sniffer(tmp_path):
    fqtoc = tmp_path / "test.fqtoc"
    fqtoc.write_text(json.dumps({"sections": [{"start": "0", "end": "40", "sequences": "10"}]}))
    assert SequenceSplitLocations().sniff(str(fqtoc))
    assert not SequenceSplitLocations().sniff(get_test_fname("1.fastqsanger"))
