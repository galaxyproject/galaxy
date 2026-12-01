import gzip
import os
import tempfile

import pytest

from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.datatypes.sniff import (
    convert_newlines,
    convert_newlines_sep2tabs,
    convert_sep2tabs,
    FilePrefix,
    get_test_fname,
    handle_composite_file,
    handle_uploaded_dataset_file_internal,
)
from galaxy.util import galaxy_directory


def assert_converts_to_1234_convert_sep2tabs(content, expected="1\t2\n3\t4\n"):
    with tempfile.NamedTemporaryFile(delete=False, mode="w") as tf:
        tf.write(content)
    rval = convert_newlines_sep2tabs(tf.name, tmp_prefix="gxtest", tmp_dir=tempfile.gettempdir())
    assert expected == open(tf.name).read()
    assert rval[0:2] == (2, None), rval


def assert_converts_to_1234_convert(content, block_size=1024):
    with tempfile.NamedTemporaryFile(delete=False, mode="w") as tf:
        tf.write(content)
    rval = convert_newlines(tf.name, tmp_prefix="gxtest", tmp_dir=tempfile.gettempdir(), block_size=block_size)
    actual_contents = open(tf.name).read()
    assert "1 2\n3 4\n" == actual_contents, actual_contents
    assert rval[0:2] == (2, None), f"rval != {rval} for {content}"


def assert_converts_to_1234_convert_sep2tabs_only(content: bytes, expected: bytes):
    with tempfile.NamedTemporaryFile(delete=False, mode="wb") as tf:
        tf.write(content)
    convert_sep2tabs(tf.name, tmp_prefix="gxtest", tmp_dir=tempfile.gettempdir())
    assert expected == open(tf.name, "rb").read()


@pytest.mark.parametrize(
    "source,block_size",
    [
        ("1 2\r3 4", None),
        ("1 2\n3 4", None),
        ("1 2\r\n3 4", None),
        ("1 2\r3 4\r", None),
        ("1 2\n3 4\n", None),
        ("1 2\r\n3 4\r\n", None),
        ("1 2\r3 4", 2),
        ("1 2\n3 4", 2),
        ("1 2\r\n3 4", 2),
        ("1 2\r3 4\r", 2),
        ("1 2\n3 4\n", 2),
        ("1 2\r\n3 4\r\n", 2),
        ("1 2\r3 4", 3),
        ("1 2\n3 4", 3),
        ("1 2\r\n3 4", 3),
        ("1 2\r3 4\r", 3),
        ("1 2\n3 4\n", 3),
        ("1 2\r\n3 4\r\n", 3),
    ],
)
def test_convert_newlines(source, block_size):
    # Verify ends with newline - with or without that on inputs - for any of
    # \r \\n or \\r\\n newlines.
    if block_size:
        assert_converts_to_1234_convert(source, block_size)
    else:
        assert_converts_to_1234_convert(source)


def test_convert_newlines_non_utf():
    fname = get_test_fname("dosimzml")
    rval = convert_newlines(fname, tmp_prefix="gxtest", tmp_dir=tempfile.gettempdir(), in_place=False)
    new_file = rval[1]
    assert new_file
    assert open(new_file, "rb").read() == open(get_test_fname("1imzml"), "rb").read()


@pytest.mark.parametrize(
    "source,expected",
    [
        ("1 2\n3 4\n", None),
        ("1    2\n3    4\n", None),
        ("1\t2\n3\t4\n", None),
        ("1\t2\r3\t4\r", None),
        ("1\t2\r\n3\t4\r\n", None),
        ("1    2\r\n3       4\r\n", None),
        ("1 2     \n3 4 \n", "1\t2\t\n3\t4\t\n"),
    ],
)
def test_convert_sep2tabs(source, expected):
    if expected:
        assert_converts_to_1234_convert_sep2tabs(source, expected=expected)
    else:
        assert_converts_to_1234_convert_sep2tabs(source)


def test_convert_sep2tabs_only():
    assert_converts_to_1234_convert_sep2tabs_only(b"1 2\r3 4", b"1\t2\r3\t4")
    assert_converts_to_1234_convert_sep2tabs_only(b"1 2\n3 4", b"1\t2\n3\t4")
    assert_converts_to_1234_convert_sep2tabs_only(b"1    2\n3    4", b"1\t2\n3\t4")


def test_infer_from_filename():
    datatypes_registry = example_datatype_registry_for_sample()
    assert datatypes_registry.get_datatype_from_filename("mycool.fa").file_ext == "fasta"
    assert datatypes_registry.get_datatype_from_filename("mycool.fasta").file_ext == "fasta"
    assert datatypes_registry.get_datatype_from_filename("mycool.fasta.gz").file_ext == "fasta.gz"
    assert datatypes_registry.get_datatype_from_filename("mycool.fa.gz").file_ext == "fasta.gz"
    assert datatypes_registry.get_datatype_from_filename("mycool.fq").file_ext == "fastqsanger"
    assert datatypes_registry.get_datatype_from_filename("mycool.fq.gz").file_ext == "fastqsanger.gz"
    assert datatypes_registry.get_datatype_from_filename("mycool.fastq").file_ext == "fastqsanger"


@pytest.mark.parametrize(
    "contents,uploaded_file_name,expected_ext",
    [
        # Nothing recognized the content, so the file name decides.
        (b"\x00\x01\x02\x03", "sample.dmnd", "dmnd"),
        (b"caf\xe9 junk\n\xff\xfe", "sample.fa", "fasta"),
        # A name with no datatype leaves the sniffed extension alone.
        (b"\x00\x01\x02\x03", "sample.no_such_datatype", "binary"),
        (b"caf\xe9 junk\n\xff\xfe", "no_such_datatype", "data"),
        (b"\x00\x01\x02\x03", None, "binary"),
        # A name that maps to a datatype whose `file_ext` is not a registered extension (the `tar`
        # extension maps to CompressedArchive with `file_ext` `compressed_archive`, which no dataset
        # can have) leaves the extension alone; `handle_upload` resolves those from the name itself.
        (b"\x00\x01\x02\x03", "testdir.tar", "binary"),
        # Recognized content wins over the file name.
        (b">seq\nACGT\n", "sample.dmnd", "fasta"),
        (b"1\t2\n3\t4\n", "sample.fa", "tabular"),
    ],
)
def test_upload_infers_extension_from_file_name_only_when_sniffing_is_inconclusive(
    tmp_path, contents, uploaded_file_name, expected_ext
):
    path = tmp_path / "upload"
    path.write_bytes(contents)
    response = handle_uploaded_dataset_file_internal(
        FilePrefix(str(path)),
        example_datatype_registry_for_sample(),
        tmp_dir=str(tmp_path),
        uploaded_file_name=uploaded_file_name,
    )
    assert response.ext == expected_ext


def test_upload_does_not_infer_extension_from_file_name_of_explicit_type(tmp_path):
    path = tmp_path / "upload"
    path.write_bytes(b"\x00\x01\x02\x03")
    response = handle_uploaded_dataset_file_internal(
        FilePrefix(str(path)),
        example_datatype_registry_for_sample(),
        ext="data",
        tmp_dir=str(tmp_path),
        uploaded_file_name="sample.dmnd",
    )
    assert response.ext == "data"


@pytest.mark.parametrize(
    "auto_decompress,expected_ext",
    [
        # Decompressed content must not get a compressed datatype.
        (True, "fasta"),
        # Content that is still compressed keeps the compression suffix.
        (False, "fasta.gz"),
    ],
)
def test_upload_infers_extension_from_file_name_of_compressed_upload(tmp_path, auto_decompress, expected_ext):
    path = tmp_path / "upload.gz"
    path.write_bytes(gzip.compress(b"\x00\x01\x02\x03"))
    response = handle_uploaded_dataset_file_internal(
        FilePrefix(str(path), auto_decompress=auto_decompress),
        example_datatype_registry_for_sample(),
        tmp_dir=str(tmp_path),
        uploaded_file_name="sample.fa.gz",
    )
    assert response.ext == expected_ext


def test_file_prefix_detects_mime_type_of_compressed_file(tmp_path):
    path = tmp_path / "sample.txt.gz"
    with gzip.open(path, "wt") as fh:
        fh.write("1\t2\n3\t4\n")

    file_prefix = FilePrefix(str(path))

    assert file_prefix.compressed_format == "gzip"
    assert file_prefix.compressed_mime_type == "application/gzip"
    assert file_prefix.compressed_encoding == "binary"
    assert file_prefix.mime_type == "text/plain"
    assert file_prefix.encoding == "us-ascii"


def test_file_prefix_of_tar_misdetected_as_zip():
    # zipfile.is_zipfile is fooled by a stray zip end record; sniffing must still read the file raw.
    file_prefix = FilePrefix(os.path.join(galaxy_directory(), "test-data", "tar_with_stray_zip_end_record.tar"))

    assert file_prefix.compressed_format is None
    assert file_prefix.mime_type == "application/x-tar"


def test_handle_composite_file_stages_legitimate_name(tmp_path):
    extra_files = tmp_path / "extra"
    extra_files.mkdir()
    src = tmp_path / "source.txt"
    src.write_text("content\n")
    handle_composite_file(None, src, extra_files, "composite", True, extra_files, "gxtest_", {})
    assert (extra_files / "composite").read_text() == "content\n"
    assert not src.exists()


@pytest.mark.parametrize("path_kind", ["relative", "deep_relative", "absolute", "empty"])
def test_handle_composite_file_rejects_escaping_name(tmp_path, path_kind):
    depth = 40 if path_kind == "deep_relative" else 2
    extra_files = tmp_path.joinpath(*(["nested"] * depth))
    extra_files.mkdir(parents=True)
    escaped_path = tmp_path / "escaped.txt"
    if path_kind == "absolute":
        name = str(escaped_path)
    elif path_kind == "empty":
        name = ""
    else:
        name = os.path.relpath(escaped_path, extra_files)
    src = tmp_path / "source.txt"
    src.write_text("content\n")
    with pytest.raises(ValueError, match="Invalid composite file name"):
        handle_composite_file(None, src, extra_files, name, True, extra_files, "gxtest_", {})
    assert not escaped_path.exists()
    assert list(extra_files.iterdir()) == []
    assert src.read_text() == "content\n"


@pytest.mark.parametrize(
    "contents,expected,converted",
    [
        (b"a\tb\r\nc\td\r\n", b"a\tb\nc\td\n", True),
        (b"\x89HDF\r\n\x1a\n\x00\x00\r\x00", b"\x89HDF\r\n\x1a\n\x00\x00\r\x00", False),
    ],
)
def test_upload_converts_newlines_of_text_only(tmp_path, contents, expected, converted):
    path = tmp_path / "upload"
    path.write_bytes(contents)
    response = handle_uploaded_dataset_file_internal(
        FilePrefix(str(path)),
        example_datatype_registry_for_sample(),
        ext="data",
        tmp_dir=str(tmp_path),
        convert_to_posix_lines=True,
    )
    assert response.converted_newlines is converted
    with open(response.converted_path, "rb") as f:
        assert f.read() == expected
