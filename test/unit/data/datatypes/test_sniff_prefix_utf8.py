import gzip

import pytest

from galaxy.datatypes import sniff
from galaxy.datatypes.registry import example_datatype_registry_for_sample

UTF8_SPLIT_PADDING = b"id\tname\tnote\n" * 4
UTF8_SPLIT_CHARS = ["é", "€", "😀"]  # 2, 3 and 4 bytes in UTF-8


def _write_split_char_file(path, char, split_at, gzipped=False):
    # Content is padding + char + a tail line, so a prefix of len(padding) + split_at bytes cuts inside char.
    content = UTF8_SPLIT_PADDING + char.encode("utf-8") + b"\tname\tnote\n" + UTF8_SPLIT_PADDING
    if gzipped:
        with gzip.open(path, "wb") as fh:
            fh.write(content)
    else:
        path.write_bytes(content)
    return len(UTF8_SPLIT_PADDING) + split_at


@pytest.mark.parametrize("gzipped", [False, True])
@pytest.mark.parametrize("char", UTF8_SPLIT_CHARS)
def test_file_prefix_finishes_char_split_by_cut(tmp_path, monkeypatch, char, gzipped):
    for split_at in range(1, len(char.encode("utf-8"))):
        path = tmp_path / f"split_{split_at}.dat"
        monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", _write_split_char_file(path, char, split_at, gzipped))
        prefix = sniff.FilePrefix(str(path))
        assert prefix.truncated
        assert prefix.non_utf8_error is None
        assert prefix.contents_header == UTF8_SPLIT_PADDING.decode() + char
        # magic still sees exactly the bytes that were read up to the cut
        assert len(prefix.contents_header_bytes) == sniff.SNIFF_PREFIX_BYTES


@pytest.mark.parametrize("char", UTF8_SPLIT_CHARS)
def test_guess_ext_with_char_split_by_cut(tmp_path, monkeypatch, char):
    datatypes_registry = example_datatype_registry_for_sample()
    for split_at in range(1, len(char.encode("utf-8"))):
        path = tmp_path / f"split_{split_at}.dat"
        monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", _write_split_char_file(path, char, split_at))
        assert sniff.guess_ext(str(path), datatypes_registry.sniff_order) in ("txt", "tabular")


def test_file_prefix_invalid_byte_inside_prefix_still_errors(tmp_path, monkeypatch):
    path = tmp_path / "invalid.dat"
    path.write_bytes(UTF8_SPLIT_PADDING + b"\xff" + UTF8_SPLIT_PADDING * 2)
    monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", len(UTF8_SPLIT_PADDING) + 6)
    prefix = sniff.FilePrefix(str(path))
    assert prefix.truncated
    assert prefix.non_utf8_error is not None


def test_file_prefix_lone_latin1_byte_at_cut_still_errors(tmp_path, monkeypatch):
    path = tmp_path / "latin1.dat"
    path.write_bytes(UTF8_SPLIT_PADDING + b"\xe9" + b"abc\n" + UTF8_SPLIT_PADDING)
    monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", len(UTF8_SPLIT_PADDING) + 1)
    prefix = sniff.FilePrefix(str(path))
    assert prefix.truncated
    assert prefix.non_utf8_error is not None


def test_file_prefix_exactly_prefix_length_unchanged(tmp_path, monkeypatch):
    path = tmp_path / "exact.dat"
    content = UTF8_SPLIT_PADDING + "é\n".encode()
    path.write_bytes(content)
    monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", len(content))
    prefix = sniff.FilePrefix(str(path))
    assert prefix.truncated
    assert prefix.non_utf8_error is None
    assert prefix.contents_header == content.decode()


def test_file_prefix_exactly_prefix_length_ending_in_lead_byte_still_errors(tmp_path, monkeypatch):
    path = tmp_path / "lead_byte.dat"
    content = UTF8_SPLIT_PADDING + b"\xc3"
    path.write_bytes(content)
    monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", len(content))
    prefix = sniff.FilePrefix(str(path))
    assert prefix.truncated
    assert prefix.non_utf8_error is not None


def test_file_prefix_corrupt_gzip_trailer_at_cut_keeps_decode_error(tmp_path, monkeypatch):
    path = tmp_path / "no_trailer.dat.gz"
    content = UTF8_SPLIT_PADDING + b"\xc3"
    # Dropping the 8-byte CRC/size trailer makes any read past the content raise EOFError.
    path.write_bytes(gzip.compress(content)[:-8])
    monkeypatch.setattr(sniff, "SNIFF_PREFIX_BYTES", len(content))
    prefix = sniff.FilePrefix(str(path))
    assert prefix.truncated
    assert isinstance(prefix.non_utf8_error, UnicodeDecodeError)
