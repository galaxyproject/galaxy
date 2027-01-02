import os
from decimal import Decimal
from typing import (
    Any,
    cast,
)

import pytest
from pydantic import ValidationError

from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.exceptions import RequestParameterInvalidException
from galaxy.job_execution.compute_environment import (
    ComputeEnvironment,
    RemoteComputeEnvironment,
)
from galaxy.model import (
    Dataset,
    DatasetCollection,
    DatasetCollectionElement,
    DatasetSource,
    HistoryDatasetAssociation,
    HistoryDatasetAssociationTagAssociation,
    HistoryDatasetCollectionAssociation,
    HistoryDatasetCollectionTagAssociation,
    ImplicitlyConvertedDatasetAssociation,
    set_datatypes_registry,
)
from galaxy.model.metadata import MetadataTempFile
from galaxy.tool_util.parameters.convert import runtimeify
from galaxy.tool_util.parameters.state import JobInternalToolState
from galaxy.tool_util_models.parameters import (
    build_collection_model_for_type,
    DataCollectionListRuntime,
    DataCollectionPairedOrUnpairedRuntime,
    DataCollectionPairedRuntime,
    DataCollectionRecordRuntime,
    DataCollectionRequestInternal,
    DataCollectionSampleSheetRuntime,
    DataInternalJson,
    DataParameterModel,
    DataRequestInternalHda,
    ToolParameterBundleModel,
)
from galaxy.tools.evaluation import UserToolEvaluator
from galaxy.tools.runtime import (
    _validate_collection_runtime_dict,
    collection_to_runtime,
    input_extra_files_path,
    setup_for_runtimeify,
)
from galaxy.util.bunch import Bunch
from galaxy.workflow.modules import to_cwl


@pytest.fixture
def mock_adapt_dataset():
    def adapt(request):
        return DataInternalJson(
            **{
                "class": "File",
                "location": f"step_input://{request.id}",
                "format": "txt",
                "path": f"/path/to/{request.id}",
                "size": 100,
                "listing": [],
                "basename": f"file_{request.id}.txt",
                "nameroot": f"file_{request.id}",
                "nameext": "txt",
            }
        )

    return adapt


def create_model_collection(collection_type, elements_data):
    # Create collection using real model
    collection = DatasetCollection(collection_type=collection_type)

    # Manually initialize list for in-memory relationship if needed
    if not hasattr(collection, "elements"):
        collection.elements = []

    for i, (name, content) in enumerate(elements_data):
        if isinstance(content, list):  # Nested collection [type, elements]
            child_collection = create_model_collection(content[0], content[1])
            dce = DatasetCollectionElement(
                collection=collection, element_identifier=name, element_index=i, element=child_collection
            )
        else:  # HDA
            hda = HistoryDatasetAssociation(create_dataset=True, flush=False, name=content)
            hda.id = i + 100  # Fake ID for testing
            # Also satisfy accessing hda.dataset.created_from_basename or hda.name in generic adapt if needed
            assert hda.dataset is not None
            hda.dataset.id = i + 1000

            dce = DatasetCollectionElement(collection=collection, element_identifier=name, element_index=i, element=hda)

        # SA relationship may handle append if active, but let's check.
        # If we double-append, we get duplicates.
        # If we don't append and SA mocks aren't active, we get empty.
        # Safe approach: check if in list
        if dce not in collection.elements:
            collection.elements.append(dce)

    return collection


def test_collection_to_runtime_paired(mock_adapt_dataset):
    # Paired collection
    collection = create_model_collection("paired", [("forward", "hda1"), ("reverse", "hda2")])

    runtime = collection_to_runtime(
        collection, name="test_paired", tags=["t1"], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    assert isinstance(runtime, DataCollectionPairedRuntime)
    assert runtime.collection_type == "paired"
    # DataCollectionPairedRuntime.elements is an object with forward/reverse fields
    assert runtime.elements.forward.class_ == "File"
    assert runtime.elements.reverse.class_ == "File"


def test_collection_to_runtime_list(mock_adapt_dataset):
    # List collection
    collection = create_model_collection("list", [("e1", "hda1"), ("e2", "hda2")])

    runtime = collection_to_runtime(
        collection, name="test_list", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    assert isinstance(runtime, DataCollectionListRuntime)
    assert runtime.collection_type == "list"
    assert len(runtime.elements) == 2
    assert runtime.elements[0].element_identifier == "e1"


def test_collection_to_runtime_nested(mock_adapt_dataset):
    # Nested list:paired
    paired_data = ["paired", [("forward", "hda1"), ("reverse", "hda2")]]
    collection = create_model_collection("list:paired", [("p1", paired_data)])

    runtime = collection_to_runtime(
        collection, name="test_nested", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    expected_model = build_collection_model_for_type("list:paired")
    assert expected_model is not None
    assert isinstance(runtime, expected_model)
    assert type(runtime).__name__ == "DynamicCollection_list_paired"
    assert runtime.collection_type == "list:paired"
    assert hasattr(runtime, "elements")
    assert len(runtime.elements) == 1

    inner = runtime.elements[0]
    assert isinstance(inner, DataCollectionPairedRuntime)
    assert inner.elements.forward.class_ == "File"


def test_collection_to_runtime_invalid_paired(mock_adapt_dataset):
    # Paired collection missing reverse
    collection = create_model_collection("paired", [("forward", "hda1")])

    # Should raise ValidationError because DataCollectionPairedRuntime requires forward and reverse
    with pytest.raises(ValidationError):
        collection_to_runtime(
            collection, name="bad_paired", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
        )


def test_collection_to_runtime_record(mock_adapt_dataset):
    # Record collection
    collection = create_model_collection("record", [("f1", "hda1"), ("f2", "hda2")])
    collection.fields = [{"name": "f1", "type": "File"}, {"name": "f2", "type": "File"}]

    runtime = collection_to_runtime(
        collection, name="test_record", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    assert isinstance(runtime, DataCollectionRecordRuntime)
    assert runtime.collection_type == "record"
    assert runtime.elements["f1"].class_ == "File"
    assert runtime.elements["f2"].class_ == "File"


def test_collection_to_runtime_sample_sheet(mock_adapt_dataset):
    # Sample sheet -> List runtime
    collection = create_model_collection("sample_sheet", [("s1", "hda1"), ("s2", "hda2")])
    collection.column_definitions = [{"name": "cond", "type": "str"}]
    # Mock elements should have columns
    for ele in collection.elements:
        ele.columns = ["treatment"]

    runtime = collection_to_runtime(
        collection, name="test_sheet", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    # Should use DataCollectionSampleSheetRuntime to preserve metadata
    assert isinstance(runtime, DataCollectionSampleSheetRuntime)
    assert runtime.collection_type == "sample_sheet"
    assert runtime.column_definitions is not None
    assert runtime.elements[0].columns == ["treatment"]


def test_collection_to_runtime_paired_or_unpaired(mock_adapt_dataset):
    # Paired mode
    collection = create_model_collection("paired_or_unpaired", [("forward", "hda1"), ("reverse", "hda2")])
    collection.has_single_item = False

    runtime = collection_to_runtime(
        collection, name="test_pou_paired", tags=[], adapt_dataset=mock_adapt_dataset, compute_environment=None
    )

    assert isinstance(runtime, DataCollectionPairedOrUnpairedRuntime)
    assert runtime.elements["forward"].class_ == "File"

    # Unpaired mode
    collection_unpaired = create_model_collection("paired_or_unpaired", [("unpaired", "hda3")])
    collection_unpaired.has_single_item = True

    runtime_unpaired = collection_to_runtime(
        collection_unpaired,
        name="test_pou_unpaired",
        tags=[],
        adapt_dataset=mock_adapt_dataset,
        compute_environment=None,
    )

    assert isinstance(runtime_unpaired, DataCollectionPairedOrUnpairedRuntime)
    assert runtime_unpaired.elements["unpaired"].class_ == "File"


def test_collection_to_runtime_deeply_nested(mock_adapt_dataset):
    """End-to-end: list:list:paired through collection_to_runtime pipeline."""
    paired_data = ["paired", [("forward", "hda1"), ("reverse", "hda2")]]
    list_paired_data = ["list:paired", [("p1", paired_data)]]
    collection = create_model_collection("list:list:paired", [("batch1", list_paired_data)])

    runtime = collection_to_runtime(
        collection,
        name="test_deeply_nested",
        tags=[],
        adapt_dataset=mock_adapt_dataset,
        compute_environment=None,
    )

    expected_model = build_collection_model_for_type("list:list:paired")
    assert expected_model is not None
    assert isinstance(runtime, expected_model)
    assert runtime.collection_type == "list:list:paired"
    assert hasattr(runtime, "elements")
    assert len(runtime.elements) == 1

    middle = runtime.elements[0]
    expected_middle = build_collection_model_for_type("list:paired")
    assert expected_middle is not None
    assert isinstance(middle, expected_middle)
    assert hasattr(middle, "elements")
    assert middle.collection_type == "list:paired"
    assert len(middle.elements) == 1

    inner = middle.elements[0]
    assert isinstance(inner, DataCollectionPairedRuntime)
    assert inner.elements.forward.class_ == "File"


def test_validate_collection_runtime_dict_rejects_unknown_leaf():
    """Unknown leaf collection_type raises ValueError."""
    raw = {"class": "Collection", "name": "x", "collection_type": "banana", "tags": [], "elements": []}
    with pytest.raises(ValueError, match="Cannot build runtime model"):
        _validate_collection_runtime_dict(raw)


def test_validate_collection_runtime_dict_rejects_unknown_nested():
    """Unknown nested collection_type raises ValueError."""
    raw = {"class": "Collection", "name": "x", "collection_type": "list:banana", "tags": [], "elements": []}
    with pytest.raises(ValueError, match="Cannot build runtime model"):
        _validate_collection_runtime_dict(raw)


class RewritingComputeEnvironment:
    input_extra_files_path = ComputeEnvironment.input_extra_files_path

    def input_path_rewrite(self, dataset):
        return f"/job/inputs/dataset_{dataset.id}.dat"

    def input_extra_files_rewrite(self, dataset):
        return f"/job/inputs/dataset_{dataset.id}_files"

    def __init__(self):
        self.metadata_rewrites: list[str] = []

    def input_metadata_rewrite(self, dataset, metadata_name, metadata_file):
        local_path = metadata_file.get_file_name()
        self.metadata_rewrites.append(local_path)
        return f"/job/inputs/metadata_{os.path.basename(local_path)}"


class DatatypesApp:
    def __init__(self, datatypes_registry):
        self.datatypes_registry = datatypes_registry


def _adapt_input(
    extension, deferred_uri=None, metadata=None, deferred=False, shell_quotable=False, extra_files_path=None
):
    registry = example_datatype_registry_for_sample()
    set_datatypes_registry(registry)
    hda = HistoryDatasetAssociation(create_dataset=True, flush=False, name="input", extension=extension)
    hda.id = 1
    assert hda.dataset is not None
    hda.dataset.file_size = Decimal(4)
    hda.dataset.external_extra_files_path = extra_files_path or "/nonexistent/dataset_1_files"
    for name, value in (metadata or {}).items():
        setattr(hda.metadata, name, value)
    if deferred or deferred_uri:
        hda.dataset.state = Dataset.states.DEFERRED
    if deferred_uri:
        hda.dataset.sources = [DatasetSource(source_uri=deferred_uri)]
    _, adapt_dataset, _, _ = setup_for_runtimeify(
        cast(Any, DatatypesApp(registry)),
        cast(Any, RewritingComputeEnvironment()),
        {"input": hda},
        shell_quotable=shell_quotable,
    )
    return adapt_dataset(DataRequestInternalHda(src="hda", id=1), [extension])


def test_adapt_dataset_file():
    result = _adapt_input("txt")
    assert result.class_ == "File"
    assert result.path == "/job/inputs/dataset_1.dat"
    assert result.extra_files_path is None


@pytest.mark.parametrize("extension", ["pbed", "blastdbn"])
def test_adapt_dataset_with_extra_files(extension, tmp_path):
    result = _adapt_input(extension, extra_files_path=str(tmp_path))
    assert result.class_ == "File"
    assert result.path == "/job/inputs/dataset_1.dat"
    assert result.extra_files_path == "/job/inputs/dataset_1_files"


def test_remote_evaluation_input_extra_files_path_uses_recorded_paths():
    # Remote evaluation has no object store, the recorded paths are all it can use.
    compute_environment = RemoteComputeEnvironment(
        cast(Any, None),
        cast(Any, None),
        {"datasets": {}, "extra_files": {"1": "/compute/dataset_1_files"}, "metadata_files": {}, "unstructured": {}},
    )
    hda = HistoryDatasetAssociation(create_dataset=True, flush=False, name="input", extension="pbed")
    assert hda.dataset is not None
    hda.dataset.id = 1
    assert input_extra_files_path(hda, compute_environment) == "/compute/dataset_1_files"
    hda.dataset.id = 2
    assert input_extra_files_path(hda, compute_environment) is None


@pytest.mark.parametrize("extension", ["directory", "zarr", "ome_zarr"])
def test_adapt_dataset_directory_datatypes(extension):
    result = _adapt_input(extension)
    assert result.class_ == "Directory"
    assert result.path == "/job/inputs/dataset_1_files"
    assert result.format == extension


@pytest.mark.parametrize("extension", ["zarr", "ome_zarr"])
def test_adapt_dataset_zarr_store_in_a_recorded_wrapper_folder(extension, tmp_path):
    # Datasets created before stores were moved to the root are left as they are.
    result = _adapt_input(extension, metadata={"store_root": "wrapped.zarr"}, extra_files_path=str(tmp_path))
    assert result.path == "/job/inputs/dataset_1_files/wrapped.zarr"
    assert result.extra_files_path == "/job/inputs/dataset_1_files"


@pytest.mark.parametrize(
    "store_root",
    [
        "my store.zarr",
        "sample (1).zarr",
        "data+v2.zarr",
        ".hidden.zarr",
        "..sample.zarr",
        "...zarr",
        "données.zarr",
        "-x.zarr",
        "tab\tbed.zarr",
    ],
)
def test_adapt_dataset_store_root_named_after_an_upload(store_root):
    # store_root is the name of the folder an older dataset was uploaded in, whatever that was.
    result = _adapt_input("zarr", metadata={"store_root": store_root}, shell_quotable=True)
    assert result.path == f"/job/inputs/dataset_1_files/{store_root}"


@pytest.mark.parametrize(
    "store_root",
    [
        "a';touch pwned;'.zarr",
        "$(id).zarr",
        'a"b.zarr',
        "a`id`.zarr",
        "a\\b",
        "a\nb",
        "a;id;.zarr",
        "a&&id.zarr",
        "a|id.zarr",
        "a>out.zarr",
        "a<in.zarr",
    ],
)
def test_adapt_dataset_rejects_a_store_root_that_cannot_be_quoted(store_root):
    # A shell_command pastes the path in unescaped, so it must not end or escape a quoted value,
    # nor start another command where the tool leaves it unquoted.
    with pytest.raises(ValueError, match="cannot be passed to a tool"):
        _adapt_input("zarr", metadata={"store_root": store_root}, shell_quotable=True)


def test_adapt_dataset_store_root_with_a_quote_for_escaped_arguments():
    # base_command arguments are shell-escaped, so any folder name inside the dataset works there.
    result = _adapt_input("zarr", metadata={"store_root": "Bob's store.zarr"})
    assert result.path == "/job/inputs/dataset_1_files/Bob's store.zarr"


@pytest.mark.parametrize("store_root", ["../elsewhere", "/etc"])
def test_adapt_dataset_rejects_a_store_root_outside_the_dataset(store_root):
    with pytest.raises(ValueError, match="outside"):
        _adapt_input("zarr", metadata={"store_root": store_root})


def test_adapt_dataset_deferred_input_has_location_and_no_path():
    result = _adapt_input("directory", deferred_uri="https://example.org/data/folder")
    assert result.class_ == "Directory"
    assert result.location == "https://example.org/data/folder"
    assert result.path is None
    assert result.extra_files_path is None


def test_adapt_dataset_deferred_input_without_a_source_is_rejected():
    with pytest.raises(ValueError, match="has no source"):
        _adapt_input("directory", deferred=True)


@pytest.mark.parametrize("extension", ["directory", "zarr"])
def test_to_cwl_directory_datatypes(extension):
    # Tools run through /api/tools have no validated state and fall back to to_cwl.
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, extension)

    properties = to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))

    assert properties["class"] == "Directory"
    assert properties["path"] == "/job/inputs/dataset_1_files"
    assert properties["format"] == extension


def test_to_cwl_zarr_store_in_a_recorded_wrapper_folder():
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "zarr")
    hda.metadata.store_root = "wrapped.zarr"

    properties = to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))

    assert properties["path"] == "/job/inputs/dataset_1_files/wrapped.zarr"


def test_to_cwl_deferred_dataset_has_location_and_no_path():
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "zarr")
    assert hda.dataset is not None
    hda.dataset.state = Dataset.states.DEFERRED
    hda.dataset.sources = [DatasetSource(source_uri="https://example.org/data/store.zarr")]

    properties = to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))

    assert properties["location"] == "https://example.org/data/store.zarr"
    assert "path" not in properties
    assert "extra_files_path" not in properties


def test_to_cwl_store_root_with_a_quote():
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "zarr")
    hda.metadata.store_root = "Bob's store.zarr"
    compute_environment = cast(Any, RewritingComputeEnvironment())

    # Workflow expressions and escaped arguments never paste the path into a shell.
    properties = to_cwl(hda, [], compute_environment=compute_environment)
    assert properties["path"] == "/job/inputs/dataset_1_files/Bob's store.zarr"
    with pytest.raises(ValueError, match="cannot be passed to a tool"):
        to_cwl({"input": [hda]}, [], compute_environment=compute_environment, shell_quotable=True)


class WorkingDirectoryComputeEnvironment(RewritingComputeEnvironment):
    def working_directory(self):
        return "/job/working"


@pytest.mark.parametrize(
    "command",
    [
        {"shell_command": "ls '$(inputs.input.path)'"},
        {"base_command": ["ls"]},
        # base_command is the one that runs when a tool has both.
        {"base_command": ["ls"], "shell_command": "ls '$(inputs.input.path)'"},
    ],
)
def test_user_tool_requires_a_quotable_path_only_for_shell_command(command):
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "zarr")
    hda.metadata.store_root = "Bob's store.zarr"
    tool = Bunch(
        shell_command=command.get("shell_command"),
        base_command=command.get("base_command"),
        tool_source=Bunch(trusted=False),
        has_data_table=False,
        inputs={},
    )
    evaluator = UserToolEvaluator(cast(Any, Bunch()), cast(Any, tool), cast(Any, None), "/job")
    evaluator.compute_environment = cast(Any, WorkingDirectoryComputeEnvironment())

    def build_param_dict():
        return evaluator.build_param_dict({"input": hda}, {}, {}, {})

    if not tool.base_command:
        with pytest.raises(ValueError, match="cannot be passed to a tool"):
            build_param_dict()
    else:
        assert build_param_dict()["inputs"]["input"]["path"] == "/job/inputs/dataset_1_files/Bob's store.zarr"


def test_to_cwl_deferred_dataset_without_a_source_is_rejected():
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "zarr")
    assert hda.dataset is not None
    hda.dataset.state = Dataset.states.DEFERRED

    with pytest.raises(ValueError, match="has no source"):
        to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))


def test_to_cwl_file():
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "txt")

    properties = to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))

    assert properties["class"] == "File"
    assert properties["path"] == "/job/inputs/dataset_1.dat"
    assert properties["extra_files_path"] is None


def test_to_cwl_with_extra_files(tmp_path):
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, "pbed")
    assert hda.dataset is not None
    hda.dataset.external_extra_files_path = str(tmp_path)

    properties = to_cwl(hda, [], compute_environment=cast(Any, RewritingComputeEnvironment()))

    assert properties["path"] == "/job/inputs/dataset_1.dat"
    assert properties["extra_files_path"] == "/job/inputs/dataset_1_files"


def _hda(id: int, extension: str) -> HistoryDatasetAssociation:
    hda = HistoryDatasetAssociation(create_dataset=True, flush=False, name="input", extension=extension)
    hda.id = id
    assert hda.dataset is not None
    hda.dataset.file_size = Decimal(4)
    hda.dataset.external_extra_files_path = f"/nonexistent/dataset_{id}_files"
    return hda


def _csv_with_tabular_conversion() -> tuple[Any, HistoryDatasetAssociation, HistoryDatasetAssociation]:
    registry = example_datatype_registry_for_sample()
    set_datatypes_registry(registry)
    original = _hda(1, "csv")
    converted = _hda(2, "tabular")
    ImplicitlyConvertedDatasetAssociation(parent=original, dataset=converted, file_type="tabular")
    return DatatypesApp(registry), original, converted


def test_adapt_dataset_resolves_an_implicitly_converted_input():
    app, _, converted = _csv_with_tabular_conversion()

    _, adapt_dataset, _, _ = setup_for_runtimeify(
        cast(Any, app), cast(Any, RewritingComputeEnvironment()), {"input": converted}
    )
    result = adapt_dataset(DataRequestInternalHda(src="hda", id=1), ["tabular"])

    assert result.format == "tabular"
    assert result.path == "/job/inputs/dataset_2.dat"


def test_runtimeify_resolves_a_dataset_used_directly_and_converted():
    app, original, converted = _csv_with_tabular_conversion()
    parameters = ToolParameterBundleModel(
        parameters=[
            DataParameterModel(type="data", name="as_csv", extensions=["csv"]),
            DataParameterModel(type="data", name="as_tabular", extensions=["tabular"]),
        ]
    )
    state = JobInternalToolState(
        {"as_csv": {"src": "hda", "id": 1}, "as_tabular": {"src": "hda", "id": 1}},
    )

    _, adapt_dataset, adapt_collection, _ = setup_for_runtimeify(
        cast(Any, app),
        cast(Any, RewritingComputeEnvironment()),
        {"as_csv": original, "as_tabular": converted},
    )
    runtime_state = runtimeify(state, parameters, adapt_dataset, adapt_collection).input_state

    assert runtime_state["as_csv"]["format"] == "csv"
    assert runtime_state["as_csv"]["path"] == "/job/inputs/dataset_1.dat"
    assert runtime_state["as_tabular"]["format"] == "tabular"
    assert runtime_state["as_tabular"]["path"] == "/job/inputs/dataset_2.dat"


def _adapt_tagged_collection(src):
    """Adapt a list:list whose dataset has a name: tag and whose HDCA has a group: tag."""
    registry = example_datatype_registry_for_sample()
    set_datatypes_registry(registry)
    hda = _hda(7, "txt")
    hda.tags.append(HistoryDatasetAssociationTagAssociation(user_tname="name", user_value="s1", value="s1"))
    inner = DatasetCollection(collection_type="list")
    inner.id = 3
    DatasetCollectionElement(collection=inner, element_identifier="s1", element_index=0, element=hda)
    outer = DatasetCollection(collection_type="list:list")
    outer.id = 4
    outer_element = DatasetCollectionElement(collection=outer, element_identifier="o1", element_index=0, element=inner)
    outer_element.id = 9
    hdca = HistoryDatasetCollectionAssociation(collection=outer, name="samples")
    hdca.id = 5
    hdca.tags.append(HistoryDatasetCollectionTagAssociation(user_tname="group", user_value="a", value="a"))
    hdca.tags.append(HistoryDatasetCollectionTagAssociation(user_tname="reviewed"))
    _, _, adapt_collection, _ = setup_for_runtimeify(
        cast(Any, DatatypesApp(registry)),
        cast(Any, RewritingComputeEnvironment()),
        {"input": hda},
        [hdca if src == "hdca" else outer_element],
    )
    collection_type, id = ("list:list", hdca.id) if src == "hdca" else ("list", outer_element.id)
    return adapt_collection(DataCollectionRequestInternal(src=src, id=id), collection_type, ["txt"]).model_dump(
        by_alias=True
    )


def test_adapt_collection_gives_hdca_tags_as_text():
    runtime = _adapt_tagged_collection("hdca")
    assert runtime["tags"] == ["group:a", "reviewed"]


def test_adapt_collection_gives_nested_collection_tags_as_text():
    # Nested collections get the tags propagated from their datasets.
    runtime = _adapt_tagged_collection("hdca")
    assert runtime["elements"][0]["tags"] == ["name:s1"]


def test_adapt_collection_gives_mapped_over_subcollection_tags_as_text():
    runtime = _adapt_tagged_collection("dce")
    assert runtime["tags"] == ["name:s1"]


def test_adapt_collection_gives_an_empty_nested_collection_no_tags():
    inner = DatasetCollection(collection_type="list")
    inner.id = 3
    outer = DatasetCollection(collection_type="list:list")
    outer.id = 4
    DatasetCollectionElement(collection=outer, element_identifier="o1", element_index=0, element=inner)
    hdca = HistoryDatasetCollectionAssociation(collection=outer, name="samples")
    hdca.id = 5
    registry = example_datatype_registry_for_sample()
    _, _, adapt_collection, _ = setup_for_runtimeify(
        cast(Any, DatatypesApp(registry)),
        cast(Any, RewritingComputeEnvironment()),
        {},
        [hdca],
    )
    runtime = adapt_collection(DataCollectionRequestInternal(src="hdca", id=hdca.id), "list:list", ["txt"]).model_dump(
        by_alias=True
    )
    assert runtime["elements"][0]["tags"] == []
    assert runtime["elements"][0]["elements"] == []


def _list_hdca(id: int, name: str, hdas: list[tuple[str, HistoryDatasetAssociation]]):
    collection = DatasetCollection(collection_type="list")
    for index, (identifier, hda) in enumerate(hdas):
        DatasetCollectionElement(collection=collection, element_identifier=identifier, element_index=index, element=hda)
    hdca = HistoryDatasetCollectionAssociation(collection=collection, name=name)
    hdca.id = id
    return hdca


def _runtimeify_multiple(value, input_datasets, input_dataset_collections):
    registry = example_datatype_registry_for_sample()
    set_datatypes_registry(registry)
    parameters = ToolParameterBundleModel(
        parameters=[DataParameterModel(type="data", name="inputs", extensions=["txt"], multiple=True)]
    )
    _, adapt_dataset, adapt_collection, adapt_collection_datasets = setup_for_runtimeify(
        cast(Any, DatatypesApp(registry)),
        cast(Any, RewritingComputeEnvironment()),
        input_datasets,
        input_dataset_collections,
    )
    return runtimeify(
        JobInternalToolState({"inputs": value}),
        parameters,
        adapt_dataset,
        adapt_collection,
        adapt_collection_datasets=adapt_collection_datasets,
    ).input_state["inputs"]


def test_runtimeify_expands_collections_given_to_multiple_data_parameter():
    a, b, c, d = (_hda(i, "txt") for i in (1, 2, 3, 4))
    first = _list_hdca(10, "first", [("a", a), ("b", b)])
    second = _list_hdca(11, "second", [("c", c)])

    runtime = _runtimeify_multiple(
        [{"src": "hdca", "id": 10}, {"src": "hdca", "id": 11}, {"src": "hda", "id": 4}],
        {"inputs": a, "inputs1": b, "inputs2": c, "inputs3": d},
        [first, second],
    )

    assert [r["path"] for r in runtime] == [f"/job/inputs/dataset_{i}.dat" for i in (1, 2, 3, 4)]
    assert [r["element_identifier"] for r in runtime] == ["a", "b", "c", "input"]


def test_runtimeify_expands_single_collection_given_to_multiple_data_parameter():
    a, b = _hda(1, "txt"), _hda(2, "txt")
    hdca = _list_hdca(10, "samples", [("a", a), ("b", b)])

    runtime = _runtimeify_multiple({"src": "hdca", "id": 10}, {"inputs": a, "inputs1": b}, [hdca])

    assert [r["element_identifier"] for r in runtime] == ["a", "b"]


def test_runtimeify_expands_subcollection_given_to_multiple_data_parameter():
    # Mapping a list:list over a multiple data parameter gives each job an inner list.
    a, b = _hda(1, "txt"), _hda(2, "txt")
    inner = _list_hdca(10, "inner", [("a", a), ("b", b)]).collection
    outer = DatasetCollection(collection_type="list:list")
    outer_element = DatasetCollectionElement(collection=outer, element_identifier="o1", element_index=0, element=inner)
    outer_element.id = 9

    runtime = _runtimeify_multiple({"src": "dce", "id": 9}, {"inputs": a, "inputs1": b}, [outer_element])

    assert [r["element_identifier"] for r in runtime] == ["a", "b"]


def test_runtimeify_gives_multiple_data_parameter_a_list_for_one_mapped_over_element():
    # A workflow mapping a list over a multiple data parameter gives each job one element.
    a = _hda(1, "txt")
    outer = DatasetCollection(collection_type="list")
    element = DatasetCollectionElement(collection=outer, element_identifier="sample_a", element_index=0, element=a)
    element.id = 9

    runtime = _runtimeify_multiple({"src": "dce", "id": 9}, {"inputs": a}, [element])

    assert [r["element_identifier"] for r in runtime] == ["sample_a"]


BAI_CONTENT = b"BAI\x01rest of the index"
CSI_CONTENT = b"\x1f\x8b\x08\x04bgzf compressed CSI index"


def _indexed_hda(tmp_path, extension="bam", **indexes: bytes) -> HistoryDatasetAssociation:
    """Return a dataset named sample1.bam whose metadata holds the given index files."""
    set_datatypes_registry(example_datatype_registry_for_sample())
    hda = _hda(1, extension)
    hda.name = "sample1.bam"
    for metadata_name, content in indexes.items():
        index = tmp_path / f"{metadata_name}.dat"
        index.write_bytes(content)
        setattr(hda.metadata, metadata_name, MetadataTempFile.from_JSON({"kwds": {}, "filename": str(index)}))
    return hda


def _adapt_indexed(hda, secondary_file_datasets):
    compute_environment = RewritingComputeEnvironment()
    _, adapt_dataset, _, _ = setup_for_runtimeify(
        cast(Any, DatatypesApp(example_datatype_registry_for_sample())),
        cast(Any, compute_environment),
        {"input": hda},
        secondary_file_datasets=secondary_file_datasets,
    )
    return adapt_dataset(DataRequestInternalHda(src="hda", id=1), [hda.extension]), compute_environment


def test_adapt_dataset_lists_and_registers_the_index(tmp_path):
    hda = _indexed_hda(tmp_path, bam_index=BAI_CONTENT)

    result, compute_environment = _adapt_indexed(hda, {hda})

    assert result.path == "/job/inputs/dataset_1.dat"
    [secondary_file] = result.model_dump(by_alias=True)["secondaryFiles"]
    assert secondary_file == {
        "class": "File",
        "path": "/job/inputs/metadata_bam_index.dat",
        "basename": "sample1.bam.bai",
        "nameroot": "sample1.bam",
        "nameext": ".bai",
        "format": "bai",
    }
    assert compute_environment.metadata_rewrites == [str(tmp_path / "bam_index.dat")]


@pytest.mark.parametrize(
    "extension,indexes,expected",
    [
        pytest.param("bam", {"bam_index": CSI_CONTENT}, [(".csi", "csi")], id="csi-kept-in-bam_index"),
        pytest.param(
            "bam", {"bam_index": CSI_CONTENT, "bam_csi_index": CSI_CONTENT}, [(".csi", "csi")], id="one-per-suffix"
        ),
        pytest.param("cram", {"cram_index": b"crai"}, [(".crai", "crai")], id="cram"),
    ],
)
def test_adapt_dataset_names_the_index_by_its_format(tmp_path, extension, indexes, expected):
    hda = _indexed_hda(tmp_path, extension, **indexes)

    result, _ = _adapt_indexed(hda, {hda})

    assert [(f.nameext, f.format) for f in result.secondary_files] == expected


def _deferred(hda):
    assert hda.dataset is not None
    hda.dataset.state = Dataset.states.DEFERRED
    hda.dataset.sources = [DatasetSource(source_uri="https://example.org/a.bam")]
    return hda


@pytest.mark.parametrize(
    "make_hda,opted_in",
    [
        pytest.param(lambda tmp_path: _indexed_hda(tmp_path, bam_index=BAI_CONTENT), False, id="not-opted-in"),
        pytest.param(lambda tmp_path: _indexed_hda(tmp_path, "sam"), True, id="datatype-without-index"),
        pytest.param(lambda tmp_path: _deferred(_indexed_hda(tmp_path)), True, id="deferred"),
    ],
)
def test_adapt_dataset_without_secondary_files(tmp_path, make_hda, opted_in):
    hda = make_hda(tmp_path)

    result, compute_environment = _adapt_indexed(hda, {hda} if opted_in else None)

    assert result.secondary_files == []
    assert compute_environment.metadata_rewrites == []


def test_adapt_dataset_rejects_a_missing_index(tmp_path):
    hda = _indexed_hda(tmp_path)

    with pytest.raises(RequestParameterInvalidException, match="'sample1.bam' has no index"):
        _adapt_indexed(hda, {hda})


def test_to_cwl_lists_the_index_for_user_tools_only(tmp_path):
    hda = _indexed_hda(tmp_path, bam_index=BAI_CONTENT)
    compute_environment = cast(Any, RewritingComputeEnvironment())

    opted_in = to_cwl(hda, [], compute_environment=compute_environment, secondary_file_datasets={hda})
    opted_out = to_cwl(hda, [], compute_environment=compute_environment, secondary_file_datasets=set())
    workflow = to_cwl(hda, [], compute_environment=compute_environment)

    assert [f["basename"] for f in opted_in["secondaryFiles"]] == ["sample1.bam.bai"]
    assert opted_out["secondaryFiles"] == []
    assert "secondaryFiles" not in workflow


def test_user_tool_finds_a_converted_input_of_an_input_with_secondary_files():
    _, original, converted = _csv_with_tabular_conversion()
    wanted = Bunch(name="wanted", label="wanted", secondary_files=True)
    unwanted = _hda(3, "txt")
    other = Bunch(name="other", label="other", secondary_files=False)
    tool = Bunch(inputs={"wanted": wanted, "other": other})
    evaluator = UserToolEvaluator(cast(Any, Bunch()), cast(Any, tool), cast(Any, None), "/job")

    datasets = evaluator._datasets_with_secondary_files(
        {"wanted": original, "other": unwanted}, {"wanted": converted, "other": unwanted}
    )

    assert datasets == {original, converted}
