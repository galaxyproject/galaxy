from typing import (
    Any,
    cast,
)

from galaxy import model
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import WorkflowStep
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
