"""How the staging client decides between uploading a file and pointing the
server at its path, and which values of a job it stages."""

import copy
from typing import (
    Any,
    cast,
    Literal,
)

import pytest

from galaxy.tool_util.client.staging import (
    InteractorStaging,
    StagingInterface,
    workflow_input_kinds,
    workflow_input_models,
)
from galaxy.tool_util.parameters import (
    input_models_for_tool_source,
    UnknownStateKeyError,
)
from galaxy.tool_util.parser.factory import get_tool_source
from galaxy.tool_util_models.parameters import (
    CwlIntegerParameterModel,
    ToolParameterBundleModel,
)

NESTED_STATE_TOOL = """<tool id="staging_nested_state" name="staging_nested_state" version="1.0" profile="24.0">
    <command>echo</command>
    <inputs>
        <param name="reads" type="data" format="txt"/>
        <param name="more_reads" type="data" format="txt" multiple="true" optional="true"/>
        <param name="pairs" type="data_collection" collection_type="list" optional="true"/>
        <param name="opts" type="select" multiple="true">
            <option value="a">a</option>
            <option value="b">b</option>
        </param>
        <param name="cols" type="data_column" data_ref="reads" multiple="true"/>
        <conditional name="cond">
            <param name="mode" type="select">
                <option value="x">x</option>
                <option value="y">y</option>
            </param>
            <when value="x">
                <param name="ref" type="data" format="txt"/>
            </when>
            <when value="y"/>
        </conditional>
        <repeat name="rep" title="rep">
            <param name="rep_data" type="data" format="txt"/>
            <param name="rep_text" type="text"/>
        </repeat>
        <section name="sec" title="sec">
            <param name="sec_int" type="integer" value="1"/>
        </section>
    </inputs>
    <outputs/>
</tool>
"""


class _CapturingStagingInterface(StagingInterface):
    """Staging interface that captures the payload instead of posting it."""

    def __init__(self, use_fetch_api: bool = True):
        self.payloads: list[dict[str, Any]] = []
        self.attached: list[str] = []
        self._use_fetch_api = use_fetch_api

    def _post(self, api_path: str, payload: dict[str, Any], files_attached: bool = False) -> dict[str, Any]:
        self.payloads.append(payload)
        return {"outputs": [{"id": "dataset1"}]}

    def _attach_file(self, path: str):
        self.attached.append(path)
        return b"<file contents>"

    def _handle_job(self, job_response: dict[str, Any]) -> None:
        pass

    @property
    def use_fetch_api(self) -> bool:
        return self._use_fetch_api


def _element_for(file_value: dict[str, Any], use_path_paste: bool) -> dict[str, Any]:
    interface = _CapturingStagingInterface()
    interface.stage(
        "tool",
        history_id="hist1",
        job={"input1": dict(file_value, **{"class": "File"})},
        use_path_paste=use_path_paste,
    )
    assert interface.payloads, "no payload was built"
    return interface.payloads[0]["targets"][0]["elements"][0]


def test_server_resolvable_location_is_pasted_not_uploaded():
    """--force_path_paste must keep avoiding uploads for a path the server can
    open itself, which is the whole point of the flag."""
    element = _element_for({"location": "file:///srv/test-data/1.bed"}, use_path_paste=True)
    assert element["src"] == "url"


def test_client_local_file_is_uploaded_despite_path_paste(tmp_path):
    """A file only the client can see has to be uploaded - the server has no
    such path, and asking it to open one fails with ENOENT."""
    local = tmp_path / "downloaded.bed"
    local.write_text("chr1\t1\t2\n")
    element = _element_for({"path": str(local), "client_local": True}, use_path_paste=True)
    assert element["src"] == "files"


def test_unmarked_path_still_pasted(tmp_path):
    """Callers that do not mark provenance keep the previous behaviour."""
    local = tmp_path / "shared.bed"
    local.write_text("chr1\t1\t2\n")
    element = _element_for({"path": str(local)}, use_path_paste=True)
    assert element["src"] == "url"


def test_without_path_paste_everything_is_uploaded(tmp_path):
    local = tmp_path / "shared.bed"
    local.write_text("chr1\t1\t2\n")
    element = _element_for({"path": str(local)}, use_path_paste=False)
    assert element["src"] == "files"


def _stage_directory(tmp_path, use_fetch_api: bool) -> _CapturingStagingInterface:
    local_directory = tmp_path / "downloaded"
    local_directory.mkdir()
    (local_directory / "example.txt").write_text("contents\n")
    interface = _CapturingStagingInterface(use_fetch_api=use_fetch_api)
    interface.stage(
        "tool",
        history_id="hist1",
        job={"input1": {"class": "Directory", "path": str(local_directory), "client_local": True}},
        use_path_paste=True,
    )
    return interface


def test_client_local_directory_tar_is_uploaded_with_fetch_api(tmp_path):
    interface = _stage_directory(tmp_path, use_fetch_api=True)

    element = interface.payloads[0]["targets"][0]["elements"][0]
    assert element["extra_files"]["src"] == "files"
    assert len(interface.attached) == 1


def test_client_local_directory_tar_is_uploaded_with_legacy_api(tmp_path):
    interface = _stage_directory(tmp_path, use_fetch_api=False)

    tar_upload_payload = interface.payloads[0]
    assert "files_0|url_paste" not in tar_upload_payload["inputs"]
    assert len(interface.attached) == 1


class _Response:
    status_code = 200

    def __init__(self, body: dict[str, Any]):
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class _RecordingInteractor:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []
        self._uploads = 0

    def _post(self, api_path: str, payload: dict[str, Any], json: bool = False) -> _Response:
        self.calls.append(("post", api_path))
        if api_path == "dataset_collections":
            return _Response({"id": "hdca1"})
        self._uploads += 1
        return _Response({"outputs": [{"id": f"dataset{self._uploads}"}], "jobs": [{"id": f"job{self._uploads}"}]})

    def wait_for_job(self, job_id: str) -> None:
        self.calls.append(("wait", job_id))


def test_interactor_staging_posts_all_uploads_before_waiting():
    interactor = _RecordingInteractor()
    collection = {
        "class": "Collection",
        "collection_type": "list",
        "elements": [
            {"identifier": "a", "class": "File", "contents": "a"},
            {"identifier": "b", "class": "File", "contents": "b"},
        ],
    }
    InteractorStaging(cast(Any, interactor)).stage(
        "workflow",
        history_id="hist1",
        job={"input1": collection, "input2": {"class": "File", "contents": "c"}},
    )
    assert interactor.calls == [
        ("post", "tools/fetch"),
        ("post", "tools/fetch"),
        ("post", "dataset_collections"),
        ("post", "tools/fetch"),
        ("wait", "job1"),
        ("wait", "job2"),
        ("wait", "job3"),
    ]


class _FakeGalaxyStagingInterface(StagingInterface):
    """Staging interface that hands out ids for the datasets and collections it is asked to create."""

    def __init__(self) -> None:
        self.uploads: list[dict[str, Any]] = []
        self.collections: list[dict[str, Any]] = []

    def _post(self, api_path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if api_path == "dataset_collections":
            self.collections.append(payload)
            return {"id": f"collection{len(self.collections)}"}
        self.uploads.append(payload)
        return {"outputs": [{"id": f"dataset{len(self.uploads)}"}]}

    def _handle_job(self, job_response: dict[str, Any]) -> None:
        pass

    @property
    def use_fetch_api(self) -> bool:
        return True


def _file(contents: str) -> dict[str, Any]:
    return {"class": "File", "contents": contents}


def _hda(index: int) -> dict[str, str]:
    return {"src": "hda", "id": f"dataset{index}"}


def _hdca(index: int) -> dict[str, str]:
    return {"src": "hdca", "id": f"collection{index}"}


def _pasted_contents(interface: _FakeGalaxyStagingInterface) -> list[str]:
    return [payload["targets"][0]["elements"][0]["paste_content"] for payload in interface.uploads]


@pytest.fixture
def nested_state_models(tmp_path) -> ToolParameterBundleModel:
    tool_path = tmp_path / "staging_nested_state.xml"
    tool_path.write_text(NESTED_STATE_TOOL)
    return input_models_for_tool_source(get_tool_source(str(tool_path)))


def test_stage_inputs_stages_only_data_typed_values_of_nested_tool_state(nested_state_models):
    job = {
        "reads": _file("reads"),
        "more_reads": [_file("more1"), _file("more2")],
        "opts": ["a", "b"],
        "cols": [1, 2],
        "cond": {"mode": "x", "ref": _file("ref")},
        "rep": [
            {"rep_data": _file("rep0"), "rep_text": "first"},
            {"rep_data": _file("rep1"), "rep_text": "second"},
        ],
        "sec": {"sec_int": 4},
    }
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs(
        "hist1", copy.deepcopy(job), nested_state_models, tool_or_workflow="tool"
    )
    assert staged_job == {
        "reads": _hda(1),
        "more_reads": [_hda(2), _hda(3)],
        "opts": ["a", "b"],
        "cols": [1, 2],
        "cond": {"mode": "x", "ref": _hda(4)},
        "rep": [
            {"rep_data": _hda(5), "rep_text": "first"},
            {"rep_data": _hda(6), "rep_text": "second"},
        ],
        "sec": {"sec_int": 4},
    }
    assert _pasted_contents(interface) == ["reads", "more1", "more2", "ref", "rep0", "rep1"]
    assert [dataset["id"] for dataset in datasets] == [f"dataset{i}" for i in range(1, 7)]
    assert not interface.collections


def test_stage_inputs_stages_collection_typed_values(nested_state_models):
    collection = {
        "class": "Collection",
        "collection_type": "list",
        "elements": [{"class": "File", "identifier": "el1", "contents": "el1"}],
    }
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs(
        "hist1", {"pairs": collection}, nested_state_models, tool_or_workflow="tool"
    )
    assert staged_job == {"pairs": _hdca(1)}
    assert len(datasets) == 1
    assert interface.collections[0]["collection_type"] == "list"
    assert interface.collections[0]["element_identifiers"] == [{"src": "hda", "id": "dataset1", "name": "el1"}]


def test_stage_inputs_leaves_references_and_nulls_as_given(nested_state_models):
    job = {
        "reads": {"src": "hda", "id": "existing"},
        "more_reads": None,
        "pairs": {"__class__": "Batch", "values": [{"src": "hdca", "id": "existing"}]},
    }
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs(
        "hist1", copy.deepcopy(job), nested_state_models, tool_or_workflow="tool"
    )
    assert staged_job == job
    assert not datasets
    assert not interface.uploads
    assert not interface.collections


def test_stage_inputs_keeps_references_as_elements_of_a_list_collection(nested_state_models):
    job = {"pairs": [_file("new"), {"src": "hda", "id": "existing"}]}
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs("hist1", job, nested_state_models, tool_or_workflow="tool")
    assert staged_job == {"pairs": _hdca(1)}
    assert _pasted_contents(interface) == ["new"]
    assert len(datasets) == 1
    assert interface.collections[0]["collection_type"] == "list"
    assert interface.collections[0]["element_identifiers"] == [
        {"src": "hda", "id": "dataset1", "name": "0"},
        {"src": "hda", "id": "existing", "name": "1"},
    ]


@pytest.mark.parametrize("tool_or_workflow", ["tool", "workflow"])
def test_stage_inputs_leaves_workflow_parameter_inputs_unstaged(tool_or_workflow: Literal["tool", "workflow"]):
    input_models = workflow_input_models(
        {
            "texts": "parameter",
            "ints": "parameter",
            "empty": "parameter",
            "text": "parameter",
            "files": "collection",
            "file": "data",
            "listed_data": "data",
            "scalar_data": "data",
        }
    )
    job = {
        "texts": ["a", "b"],
        "ints": [1, 2],
        "empty": [],
        "text": "c",
        "files": [_file("d")],
        "file": _file("e"),
        "listed_data": [_file("f"), _file("g")],
        "scalar_data": 5,
    }
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs("hist1", job, input_models, tool_or_workflow=tool_or_workflow)
    assert staged_job == {
        "texts": ["a", "b"],
        "ints": [1, 2],
        "empty": [],
        "text": "c",
        "files": _hdca(1),
        "file": _hda(2),
        "listed_data": _hdca(2),
        "scalar_data": _hda(5) if tool_or_workflow == "workflow" else 5,
    }
    assert _pasted_contents(interface) == ["d", "e", "f", "g"] + (["5"] if tool_or_workflow == "workflow" else [])
    assert len(datasets) == len(interface.uploads)
    assert [collection["collection_type"] for collection in interface.collections] == ["list", "list"]


def test_workflow_input_kinds_from_native_workflow():
    workflow = {
        "steps": {
            "0": {"type": "data_input", "label": "reads"},
            "1": {"type": "data_collection_input", "label": "samples"},
            "2": {"type": "parameter_input", "label": "threshold"},
            "3": {"type": "tool", "label": "cat"},
            "4": {"type": "data_input", "label": None, "inputs": [{"name": "unlabelled", "description": ""}]},
            "5": {"type": "data_input", "label": None, "inputs": []},
        }
    }
    assert workflow_input_kinds(workflow) == {
        "reads": "data",
        "samples": "collection",
        "threshold": "parameter",
        "unlabelled": "data",
    }


def test_stage_inputs_stages_the_values_of_a_batch(nested_state_models):
    job = {"reads": {"__class__": "Batch", "values": [_file("a"), {"src": "hda", "id": "existing"}]}}
    interface = _FakeGalaxyStagingInterface()
    staged_job, datasets = interface.stage_inputs("hist1", job, nested_state_models, tool_or_workflow="tool")
    assert staged_job == {"reads": {"__class__": "Batch", "values": [_hda(1), {"src": "hda", "id": "existing"}]}}
    assert len(datasets) == 1


def test_stage_inputs_rejects_a_key_without_a_model():
    input_models = workflow_input_models({"reads": "data", "threshold": "parameter"})
    interface = _FakeGalaxyStagingInterface()
    with pytest.raises(UnknownStateKeyError, match="treshold"):
        interface.stage_inputs("hist1", {"reads": _file("reads"), "treshold": 1}, input_models)
    assert not interface.uploads


def test_stage_inputs_rejects_a_nested_key_without_a_model(nested_state_models):
    interface = _FakeGalaxyStagingInterface()
    job = {"reads": _file("reads"), "cond": {"mode": "x", "reff": _file("ref")}}
    with pytest.raises(UnknownStateKeyError, match=r"cond\|reff"):
        interface.stage_inputs("hist1", job, nested_state_models, tool_or_workflow="tool")
    assert not interface.uploads


@pytest.mark.parametrize(
    "value",
    [
        _file("not a parameter"),
        [_file("not a parameter")],
        {"nested": _file("not a parameter")},
        {"class": "Collection", "collection_type": "list", "elements": []},
    ],
)
def test_stage_inputs_rejects_a_staged_value_for_a_parameter(value):
    input_models = workflow_input_models({"reads": "data", "threshold": "parameter"})
    interface = _FakeGalaxyStagingInterface()
    with pytest.raises(ValueError, match="'threshold' is not a data or collection input"):
        interface.stage_inputs("hist1", {"reads": _file("reads"), "threshold": value}, input_models)
    assert not interface.uploads


@pytest.mark.parametrize(
    "value",
    [
        {"path": "reads.txt"},
        [{"path": "reads.txt"}],
        {"__class__": "Batch", "values": [{"path": "reads.txt"}]},
    ],
)
def test_stage_inputs_rejects_a_dictionary_without_class_for_a_data_parameter(nested_state_models, value):
    interface = _FakeGalaxyStagingInterface()
    with pytest.raises(ValueError, match="'more_reads' is a data parameter and needs a 'class: File' value"):
        interface.stage_inputs(
            "hist1", {"reads": _file("reads"), "more_reads": value}, nested_state_models, tool_or_workflow="tool"
        )
    assert not interface.uploads
    assert not interface.collections


@pytest.mark.parametrize(
    "job,message",
    [
        ({"rep": {"rep_data": _file("a"), "rep_text": "a"}}, "repeat 'rep' must be a list of dictionaries"),
        ({"rep": ["a"]}, "repeat 'rep' must be a list of dictionaries"),
        ({"sec": [1]}, "section 'sec' must be a dictionary"),
        ({"cond": "x"}, "conditional 'cond' must be a dictionary"),
    ],
)
def test_stage_inputs_rejects_nested_state_of_the_wrong_shape(nested_state_models, job, message):
    interface = _FakeGalaxyStagingInterface()
    with pytest.raises(ValueError, match=message):
        interface.stage_inputs("hist1", job, nested_state_models, tool_or_workflow="tool")
    assert not interface.uploads


@pytest.mark.parametrize("tool_or_workflow", ["tool", "workflow"])
@pytest.mark.parametrize(
    "input_models",
    [None, ToolParameterBundleModel(parameters=[CwlIntegerParameterModel(name="scalar", type="cwl_integer")])],
    ids=["no_models", "cwl_models"],
)
def test_stage_inputs_without_galaxy_models_stages_by_shape(
    tool_or_workflow: Literal["tool", "workflow"], input_models: ToolParameterBundleModel | None
):
    job = {
        "file": _file("a"),
        "files": [_file("b"), _file("c")],
        "record": {"first": "d"},
        "scalar": 5,
        "scalars": [1, 2],
    }
    by_shape = _FakeGalaxyStagingInterface()
    expected = by_shape.stage(tool_or_workflow, "hist1", job=copy.deepcopy(job))
    without_models = _FakeGalaxyStagingInterface()
    given_job = copy.deepcopy(job)
    staged = without_models.stage_inputs("hist1", given_job, input_models, tool_or_workflow=tool_or_workflow)
    assert staged == expected
    assert given_job == job
    assert without_models.uploads == by_shape.uploads
    assert without_models.collections == by_shape.collections
    assert [collection["collection_type"] for collection in by_shape.collections] == ["list", "record", "list"]
