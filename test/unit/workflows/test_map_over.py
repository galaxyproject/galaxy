from typing import (
    Any,
    cast,
)

import pytest

from galaxy import model
from galaxy.exceptions import MessageException
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import WorkflowStep
from galaxy.model.dataset_collections.mapping_axes import WhenValues
from galaxy.model.dataset_collections.matching import (
    CollectionsToMatch,
    MatchingCollections,
)
from galaxy.model.dataset_collections.type_description import CollectionTypeDescriptionFactory
from galaxy.util.bunch import Bunch
from galaxy.workflow.map_over import MapOverPlanner
from galaxy.workflow.modules import InputDescription
from galaxy.workflow.run import WorkflowProgress

TYPE_DESCRIPTION_FACTORY = CollectionTypeDescriptionFactory()
DATASET_INPUT = InputDescription(name="input", label="input", input_type="dataset", multiple=False)
MULTIPLE_DATASETS_INPUT = InputDescription(name="input", label="input", input_type="dataset", multiple=True)


def _collection(collection_type: str, elements: dict[str, Any]) -> model.DatasetCollection:
    """Build a transient collection, with a dict for each nested collection and None for each dataset."""
    collection = model.DatasetCollection(collection_type=collection_type)
    for index, (identifier, children) in enumerate(elements.items()):
        if children is None:
            element: Any = model.HistoryDatasetAssociation(name=identifier)
        else:
            element = _collection(collection_type.split(":", 1)[1], children)
        model.DatasetCollectionElement(
            collection=collection, element=element, element_identifier=identifier, element_index=index
        )
    return collection


def _hdca(collection_type: str, elements: dict[str, Any]) -> model.HistoryDatasetCollectionAssociation:
    return model.HistoryDatasetCollectionAssociation(collection=_collection(collection_type, elements))


def _list(size: int) -> model.HistoryDatasetCollectionAssociation:
    return _hdca("list", {f"element{index}": None for index in range(size)})


def _nested_list(*sizes: int) -> model.HistoryDatasetCollectionAssociation:
    """A list of lists with these numbers of elements."""
    return _hdca(
        "list:list",
        {f"outer{index}": {f"inner{index}": None for index in range(size)} for index, size in enumerate(sizes)},
    )


def _map_over(
    hdca: model.HistoryDatasetCollectionAssociation, subcollection_type: str | None = None
) -> MatchingCollections:
    collections_to_match = CollectionsToMatch()
    collections_to_match.add("input", hdca, subcollection_type=subcollection_type)
    matched = MatchingCollections.for_collections(collections_to_match, TYPE_DESCRIPTION_FACTORY)
    assert matched
    return matched


def _plan_in_subworkflow(
    outer: MatchingCollections,
    data: model.HistoryDatasetCollectionAssociation,
    input_description: InputDescription,
) -> MatchingCollections | None:
    """Plan a step with one input, connected to ``data``, in a subworkflow invocation mapped over ``outer``."""
    collection_manager = Bunch(
        collection_type_descriptions=TYPE_DESCRIPTION_FACTORY,
        match_collections=lambda to_match: MatchingCollections.for_collections(to_match, TYPE_DESCRIPTION_FACTORY),
    )
    trans = cast(ProvidesHistoryContext, Bunch(app=Bunch(dataset_collection_manager=collection_manager)))
    progress = cast(
        WorkflowProgress,
        Bunch(
            subworkflow_structure=outer.structure,
            subworkflow_collection_info=outer,
            replacement_for_input=lambda trans, step, input_dict: data,
        ),
    )
    return MapOverPlanner(trans).plan_map_over(progress, WorkflowStep(), [input_description])


def _when_values_in_subworkflow(
    outer_hdca: model.HistoryDatasetCollectionAssociation,
    outer_when_values: WhenValues,
    data: model.HistoryDatasetCollectionAssociation,
    input_description: InputDescription = DATASET_INPUT,
) -> WhenValues:
    """The ``when`` value of each execution of a step in a conditional subworkflow mapped over ``outer_hdca``."""
    outer = _map_over(outer_hdca)
    outer.when_values = outer_when_values
    plan = _plan_in_subworkflow(outer, data, input_description)
    assert plan
    return [when_value for _elements, when_value in plan.slice_collections()]


def test_nested_collection_in_empty_subworkflow_map_over_has_no_slices():
    empty = _hdca("list:list:paired", {})
    tool_input = InputDescription(
        name="input", label="input", input_type="dataset_collection", multiple=False, collection_types=["paired"]
    )
    plan = _plan_in_subworkflow(_map_over(empty, "paired"), empty, tool_input)
    assert plan
    assert plan.structure.collection_type_description.collection_type == "list:list"
    assert list(plan.slice_collections()) == []


def test_unmapped_collection_in_empty_subworkflow_map_over_is_not_mapped_over():
    outer = _map_over(_hdca("list", {}))
    unmapped = _hdca("list:list", {"outer1": {"inner1": None}, "outer2": {"inner1": None}})
    subworkflow_input = InputDescription(
        name="input", label="input", input_type="dataset_collection", multiple=False, collection_type="list:list"
    )
    plan = _plan_in_subworkflow(outer, unmapped, subworkflow_input)
    assert plan
    assert list(plan.slice_collections()) == []


def test_when_values_of_nested_list_follow_its_elements():
    data = _nested_list(2, 3)
    when_values: WhenValues = [True, False, False, True, False]
    assert _when_values_in_subworkflow(data, when_values, data) == when_values


def test_when_value_covers_every_deeper_element():
    assert _when_values_in_subworkflow(_list(2), [True, False], _nested_list(2, 3)) == [True, True, False, False, False]


def test_when_value_of_element_that_is_an_empty_list():
    assert _when_values_in_subworkflow(_list(3), [True, True, False], _nested_list(1, 0, 2)) == [True, False, False]


def test_when_value_of_step_consuming_an_inner_list():
    data = _nested_list(2, 1)
    assert _when_values_in_subworkflow(data, [True, True, False], data, MULTIPLE_DATASETS_INPUT) == [True, False]


def test_differing_when_values_within_a_consumed_list_are_rejected():
    data = _nested_list(2, 1)
    with pytest.raises(MessageException, match="'when' values of the subworkflow"):
        _when_values_in_subworkflow(data, [True, False, True], data, MULTIPLE_DATASETS_INPUT)


@pytest.mark.parametrize("when_value", [None, True, False])
def test_shared_when_value_applies_to_any_other_list(when_value):
    """The step's list is not what the subworkflow maps over, so the lengths are unrelated."""
    assert _when_values_in_subworkflow(_list(2), [when_value] * 2, _list(3)) == [when_value] * 3
    assert _when_values_in_subworkflow(_list(3), [when_value] * 3, _list(2)) == [when_value] * 2


def test_differing_when_values_do_not_match_a_longer_list():
    with pytest.raises(MessageException, match="'when' values of the subworkflow"):
        _when_values_in_subworkflow(_list(2), [True, False], _list(3))
