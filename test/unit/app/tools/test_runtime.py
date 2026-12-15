from decimal import Decimal
from typing import (
    Any,
    cast,
)

import pytest
from pydantic import ValidationError

from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.model import (
    DatasetCollection,
    DatasetCollectionElement,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    ImplicitlyConvertedDatasetAssociation,
    set_datatypes_registry,
)
from galaxy.tool_util.parameters.convert import runtimeify
from galaxy.tool_util.parameters.state import JobInternalToolState
from galaxy.tool_util_models.parameters import (
    build_collection_model_for_type,
    DataCollectionListRuntime,
    DataCollectionPairedOrUnpairedRuntime,
    DataCollectionPairedRuntime,
    DataCollectionRecordRuntime,
    DataCollectionSampleSheetRuntime,
    DataInternalJson,
    DataParameterModel,
    DataRequestInternalHda,
    ToolParameterBundleModel,
)
from galaxy.tools.runtime import (
    _validate_collection_runtime_dict,
    collection_to_runtime,
    setup_for_runtimeify,
)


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
    def input_path_rewrite(self, dataset):
        return f"/job/inputs/dataset_{dataset.id}.dat"

    def input_extra_files_rewrite(self, dataset):
        return f"/job/inputs/dataset_{dataset.id}_files"


class DatatypesApp:
    def __init__(self, datatypes_registry):
        self.datatypes_registry = datatypes_registry


def _hda(id: int, extension: str) -> HistoryDatasetAssociation:
    hda = HistoryDatasetAssociation(create_dataset=True, flush=False, name="input", extension=extension)
    hda.id = id
    assert hda.dataset is not None
    hda.dataset.file_size = Decimal(4)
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
