import importlib.util
import os

import pytest

from galaxy.datatypes import sniff
from galaxy.datatypes.upload_util import UploadProblemException
from galaxy.util import galaxy_directory
from galaxy.util.bunch import Bunch

UPLOAD_TOOL_PATH = os.path.join(galaxy_directory(), "tools", "data_source", "upload.py")
URL = "https://user:secret@example.org/missing.bed"


@pytest.fixture
def upload_tool(monkeypatch):
    if not os.path.exists(UPLOAD_TOOL_PATH):
        pytest.skip("legacy upload tool not in this checkout")
    spec = importlib.util.spec_from_file_location("legacy_upload_tool", UPLOAD_TOOL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def failing_stream_url_to_file(path, **kwargs):
        raise OSError("Connection refused")

    monkeypatch.setattr(sniff, "stream_url_to_file", failing_stream_url_to_file)
    monkeypatch.setattr(module, "get_file_sources", lambda: None)
    return module


def test_url_fetch_error_hides_userinfo(upload_tool, tmp_path):
    dataset = Bunch(type="url", path=URL, file_type="auto", dataset_id=1)
    with pytest.raises(UploadProblemException) as exc_info:
        upload_tool.add_file(dataset, None, str(tmp_path / "out.dat"))
    assert str(exc_info.value) == "Unable to fetch https://example.org/missing.bed\nConnection refused"


def test_composite_url_fetch_error_hides_userinfo(upload_tool, tmp_path):
    dataset = Bunch(file_type=None, composite_files={}, composite_file_paths={}, primary_file=URL, dataset_id=1)
    with pytest.raises(UploadProblemException) as exc_info:
        upload_tool.add_composite_file(dataset, None, str(tmp_path / "out.dat"), str(tmp_path / "files"))
    assert str(exc_info.value) == "Unable to fetch https://example.org/missing.bed\nConnection refused"
