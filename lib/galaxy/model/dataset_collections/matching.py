from collections.abc import ItemsView
from dataclasses import dataclass
from typing import TYPE_CHECKING

from galaxy import exceptions
from .mapping_axes import (
    AxisLevels,
    CANNOT_MATCH_ERROR_MESSAGE,
    InputBinding,
    MappingAxis,
    MappingPlan,
)
from .mapping_axis_ids import MappingAxisId
from .structure import (
    get_collection,
    get_structure,
)

if TYPE_CHECKING:
    from galaxy.model import DatasetCollection
    from .structure import (
        BaseTree,
        CollectionLike,
    )
    from .type_description import (
        CollectionTypeDescription,
        CollectionTypeDescriptionFactory,
        CollectionTypeLike,
    )


@dataclass
class CollectionToMatch:
    """One input's collection and how it participates in matching."""

    hdca: "CollectionLike"
    subcollection_type: "CollectionTypeLike | None" = None
    linked: bool = True
    axis_id: MappingAxisId | None = None


class CollectionsToMatch:
    """Structure representing a set of collections that need to be matched up
    when running tools and workflow steps.
    """

    def __init__(self) -> None:
        self.collections: dict[str, CollectionToMatch] = {}

    def add(
        self,
        input_name: str,
        hdca: "CollectionLike",
        subcollection_type: "CollectionTypeLike | None" = None,
        linked: bool = True,
        axis_id: MappingAxisId | None = None,
    ) -> None:
        self.collections[input_name] = CollectionToMatch(
            hdca=hdca,
            subcollection_type=subcollection_type,
            linked=linked,
            axis_id=axis_id,
        )

    def pop(self, input_name: str) -> CollectionToMatch:
        return self.collections.pop(input_name)

    def has_collections(self) -> bool:
        return len(self.collections) > 0

    def items(self) -> ItemsView[str, CollectionToMatch]:
        return self.collections.items()


class MatchingCollections(MappingPlan):
    """The plan for mapping a tool or workflow step over the collections matched for its inputs.

    ``bindings`` has every mapped input, but ``collections`` and ``subcollection_types`` only the linked ones.

    This is a separate class from ``CollectionsToMatch``, created by the dataset collections service, so
    matching can use the service's registry of collection types if types ever become pluggable.
    """

    def __init__(self) -> None:
        super().__init__()
        self.linked_structure: BaseTree | None = None
        self.collections: dict[str, CollectionLike] = {}
        self.subcollection_types: dict[str, CollectionTypeLike | None] = {}
        self.action_tuples: dict[str, list[tuple[str, int]]] = {}

    def __attempt_add_to_linked_match(
        self,
        input_name: str,
        hdca: "CollectionLike",
        child_collection: "DatasetCollection",
        collection_type_description: "CollectionTypeDescription",
        subcollection_type: "CollectionTypeLike | None",
    ) -> None:
        structure = get_structure(
            child_collection, collection_type_description, leaf_subcollection_type=subcollection_type
        )
        if self.linked_structure is None:
            self.linked_structure = structure
            self.collections[input_name] = hdca
            self.subcollection_types[input_name] = subcollection_type
        else:
            if not self.linked_structure.compatible_shape(structure):
                raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
            self.collections[input_name] = hdca
            self.subcollection_types[input_name] = subcollection_type

    def _add_axis(self, axis: MappingAxis, inputs: dict[str, "CollectionLike"]) -> None:
        levels = AxisLevels(len(self.mapping_axes), 0, axis.rank)
        self.mapping_axes.append(axis)
        for input_name, collection in inputs.items():
            self.bindings[input_name] = InputBinding(collection, (levels,))

    def subcollection_mapping_type(self, input_name: str) -> "CollectionTypeLike | None":
        return self.subcollection_types[input_name]

    def map_over_action_tuples(self, input_name: str) -> list[tuple[str, int]]:
        if input_name not in self.action_tuples:
            collection_instance = self.collections[input_name]
            self.action_tuples[input_name] = get_collection(collection_instance).dataset_action_tuples
        return self.action_tuples[input_name]

    def is_mapped_over(self, input_name: str) -> bool:
        return input_name in self.collections

    @staticmethod
    def for_collections(
        collections_to_match: CollectionsToMatch,
        collection_type_descriptions: "CollectionTypeDescriptionFactory",
    ) -> "MatchingCollections | None":
        if not collections_to_match.has_collections():
            return None

        matching_collections = MatchingCollections()
        linked_axis_id: MappingAxisId | None = None
        for input_key, to_match in sorted(collections_to_match.items()):
            hdca = to_match.hdca
            # Resolve the contained collection: for an HDCA this is
            # hdca.collection; for a DCE it is dce.child_collection
            # (not dce.collection which is the *parent*).
            # Both collection_type_description and get_structure must
            # use the same collection so the type and elements agree.
            child_collection = get_collection(hdca)
            collection_type_description = collection_type_descriptions.for_collection_type(
                child_collection.collection_type
            )
            subcollection_type = to_match.subcollection_type

            if to_match.linked:
                if to_match.axis_id is not None:
                    if linked_axis_id is not None and linked_axis_id != to_match.axis_id:
                        raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
                    linked_axis_id = to_match.axis_id
                matching_collections.__attempt_add_to_linked_match(
                    input_key, hdca, child_collection, collection_type_description, subcollection_type
                )
            else:
                structure = get_structure(
                    child_collection,
                    collection_type_description,
                    leaf_subcollection_type=subcollection_type,
                )
                matching_collections._add_axis(MappingAxis(structure, to_match.axis_id), {input_key: hdca})

        if matching_collections.linked_structure is not None:
            # Innermost, so linked inputs vary fastest.
            linked_axis = MappingAxis(matching_collections.linked_structure, linked_axis_id)
            matching_collections._add_axis(linked_axis, matching_collections.collections)
        return matching_collections
