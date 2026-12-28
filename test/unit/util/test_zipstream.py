import io
import zipfile
from collections.abc import Iterator
from pathlib import Path

from galaxy.util.zipstream import ZipstreamWrapper


def _tree(tmp_path: Path, n: int) -> list[tuple[str, str]]:
    for i in range(n):
        (tmp_path / f"file{i}.txt").write_text(f"content {i}")
    return [(str(tmp_path / f"file{i}.txt"), f"extra/file{i}.txt") for i in range(n)]


def test_write_deferred_streams_before_listing_finishes(tmp_path: Path) -> None:
    paths = _tree(tmp_path, 3)
    listed: list[tuple[str, str]] = []

    def listing() -> Iterator[tuple[str, str]]:
        for pair in paths:
            listed.append(pair)
            yield pair

    archive = ZipstreamWrapper(archive_name="bundle")
    archive.write_deferred(listing())
    assert listed == []
    response = archive.response()
    first = next(response)
    assert first
    assert len(listed) < len(paths)
    data = first + b"".join(response)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.namelist() == [name for _, name in paths]
        assert zf.read("extra/file2.txt") == b"content 2"


def test_write_deferred_with_mod_zip_lists_files_up_front(tmp_path: Path) -> None:
    paths = _tree(tmp_path, 2)
    archive = ZipstreamWrapper(archive_name="bundle", upstream_mod_zip=True)
    archive.write_deferred(iter(paths))
    manifest = b"".join(archive.response()).decode()
    assert "@directory extra" in manifest
    for path, name in paths:
        assert f"{path} {name}" in manifest
