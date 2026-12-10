import importlib.util
import os

import pytest

from galaxy.datatypes import sniff
from galaxy.datatypes.upload_util import UploadProblemException
from galaxy.util import galaxy_directory
from galaxy.util.bunch import Bunch

UPLOAD_TOOL_PATH = os.path.join(galaxy_directory(), "tools", "data_source", "upload.py")
URL = "https://user:secret@example.org/missing.bed"
EXPECTED_ERROR = (
    "Unable to fetch https://example.org/missing.bed\n"
    "404 Client Error: Not Found for url: https://example.org/missing.bed"
)


def _load_upload_tool(monkeypatch):
    if not os.path.exists(UPLOAD_TOOL_PATH):
        pytest.skip("legacy upload tool not in this checkout")
    spec = importlib.util.spec_from_file_location("legacy_upload_tool", UPLOAD_TOOL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "get_file_sources", lambda: None)
    return module


@pytest.fixture
def upload_tool(monkeypatch):
    module = _load_upload_tool(monkeypatch)

    def failing_stream_url_to_file(path, **kwargs):
        # Like the HTTPError text of requests, which quotes the requested URL.
        raise OSError(f"404 Client Error: Not Found for url: {path}")

    monkeypatch.setattr(sniff, "stream_url_to_file", failing_stream_url_to_file)
    return module


def test_url_fetch_error_hides_userinfo(upload_tool, tmp_path):
    dataset = Bunch(type="url", path=URL, file_type="auto", dataset_id=1)
    with pytest.raises(UploadProblemException) as exc_info:
        upload_tool.add_file(dataset, None, str(tmp_path / "out.dat"))
    assert str(exc_info.value) == EXPECTED_ERROR


def test_composite_url_fetch_error_hides_userinfo(upload_tool, tmp_path):
    dataset = Bunch(file_type=None, composite_files={}, composite_file_paths={}, primary_file=URL, dataset_id=1)
    with pytest.raises(UploadProblemException) as exc_info:
        upload_tool.add_composite_file(dataset, None, str(tmp_path / "out.dat"), str(tmp_path / "files"))
    assert str(exc_info.value) == EXPECTED_ERROR


@pytest.mark.parametrize(
    "password", ["headtail", "head%40tail", "head@tail", "head:tail", "head'(,tail", "head%20tail", "head%2Ftail"]
)
def test_url_fetch_error_masks_userinfo_fragments(monkeypatch, tmp_path, password):
    # Real stock file sources: without a port, urllib quotes the text after the last ":" as the port.
    upload_tool = _load_upload_tool(monkeypatch)
    dataset = Bunch(type="url", path=f"http://user:{password}@example.org/missing.bed", file_type="auto", dataset_id=1)
    with pytest.raises(UploadProblemException) as exc_info:
        upload_tool.add_file(dataset, None, str(tmp_path / "out.dat"))
    message = str(exc_info.value)
    assert message.startswith("Unable to fetch http://example.org/missing.bed\n")
    assert "nonnumeric port" in message
    assert "head" not in message
    assert "tail" not in message
