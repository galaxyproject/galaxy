import os
import tempfile

from galaxy.datatypes.data import Data
from galaxy.util.bunch import Bunch


class FakeJob:
    def __init__(self, tool_id, imported=False):
        self.tool_id = tool_id
        self.imported = imported


class FakeHDA:
    def __init__(self, tool_id, dataset_id=1, copied_from=None, imported=False):
        self.creating_job = FakeJob(tool_id, imported=imported)
        self.dataset_id = dataset_id
        self.copied_from_history_dataset_association = copied_from
        self.copied_from_library_dataset_dataset_association = None


def _serve(dataset, allowlist):
    trans = Bunch(app=Bunch(config=Bunch(sanitize_all_html=True, sanitize_allowlist=allowlist)))
    headers = {"content-type": "text/html"}
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "index.html")
        with open(path, "w") as f:
            f.write("<html><body>browser</body></html>")
        fh = Data()._yield_user_file_content(trans, dataset, path, headers)
        fh.close()
    return headers


def test_allowlisted_tool_output_is_served_as_html():
    headers = _serve(FakeHDA("jbrowse"), ["jbrowse"])
    assert headers["content-type"] == "text/html"


def test_extracted_copy_keeps_trust_of_producing_tool():
    produced = FakeHDA("jbrowse", dataset_id=7)
    extracted = FakeHDA("__EXTRACT_DATASET__", dataset_id=7, copied_from=produced)
    headers = _serve(extracted, ["jbrowse"])
    assert headers["content-type"] == "text/html"
    assert "x-sanitized-tool-id" not in headers


def test_copy_of_untrusted_output_stays_sanitized():
    produced = FakeHDA("untrusted_tool", dataset_id=7)
    extracted = FakeHDA("__EXTRACT_DATASET__", dataset_id=7, copied_from=produced)
    headers = _serve(extracted, ["jbrowse"])
    assert headers["content-type"] == "text/plain"
    assert headers["x-sanitized-tool-id"] == "untrusted_tool"


def test_copy_of_imported_output_stays_sanitized():
    produced = FakeHDA("jbrowse", dataset_id=7, imported=True)
    extracted = FakeHDA("__EXTRACT_DATASET__", dataset_id=7, copied_from=produced)
    headers = _serve(extracted, ["jbrowse"])
    assert headers["content-type"] == "text/plain"
    assert headers["x-sanitized-job-imported"] == "true"


def test_copy_with_different_dataset_does_not_inherit_trust():
    produced = FakeHDA("jbrowse", dataset_id=7)
    changed = FakeHDA("some_converter", dataset_id=8, copied_from=produced)
    headers = _serve(changed, ["jbrowse"])
    assert headers["content-type"] == "text/plain"
    assert headers["x-sanitized-tool-id"] == "some_converter"
