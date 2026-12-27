from collections import defaultdict
from collections.abc import (
    ItemsView,
    Iterator,
)
from copy import copy
from dataclasses import dataclass
from itertools import repeat
from typing import (
    TYPE_CHECKING,
    TypeAlias,
)

from galaxy import exceptions
from .structure import (
    get_collection,
    get_structure,
    Leaf,
    leaf,
)

if TYPE_CHECKING:
    from galaxy.model import (
        DatasetCollection,
        DatasetCollectionElement,
    )
    from .structure import (
        BaseTree,
        CollectionLike,
        Coordinate,
        Structure,
    )
    from .type_description import (
        CollectionTypeDescription,
        CollectionTypeDescriptionFactory,
        CollectionTypeLike,
    )

CANNOT_MATCH_ERROR_MESSAGE = "Cannot match collection types."
CANNOT_MATCH_WHEN_VALUES_ERROR_MESSAGE = (
    "Cannot match the collections a step maps over to the 'when' values of the subworkflow it is in."
)

# The ``when`` value of each execution of a mapped step, in order. A single value applies to every execution.
WhenValues: TypeAlias = list[bool | None]
# One execution of a mapped step: the element taken from each input, and its ``when`` value.
CollectionSlice: TypeAlias = tuple[dict[str, "DatasetCollectionElement"], bool | None]


@dataclass
class CollectionToMatch:
    """One input's collection and how it participates in matching."""

    hdca: "CollectionLike"
    subcollection_type: "CollectionTypeLike | None" = None
    linked: bool = True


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
    ) -> None:
        self.collections[input_name] = CollectionToMatch(
            hdca=hdca,
            subcollection_type=subcollection_type,
            linked=linked,
        )

    def has_collections(self) -> bool:
        return len(self.collections) > 0

    def items(self) -> ItemsView[str, CollectionToMatch]:
        return self.collections.items()


class MatchingCollections:
    """Structure holding the result of matching a list of collections
    together. This class being different than the class above and being
    created in the DatasetCollectionManager layer may seem like
    overkill but I suspect in the future plugins will be subtypable for
    instance so matching collections will need to make heavy use of the
    dataset collection type registry managed by the dataset collections
    service - hence the complexity now.
    """

    def __init__(self) -> None:
        self.linked_structure: BaseTree | None = None
        self.unlinked_structures: list[BaseTree] = []
        self.collections: dict[str, CollectionLike] = {}
        self.subcollection_types: dict[str, CollectionTypeLike | None] = {}
        self.action_tuples: dict[str, list[tuple[str, int]]] = {}
        self.when_values: WhenValues | None = None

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

    def slice_collections(self) -> Iterator[CollectionSlice]:
        """Yield the elements of each linked collection, and the ``when`` value, for every execution."""
        linked_structure = self.linked_structure
        assert linked_structure is not None
        elements = linked_structure.walk_collections({k: get_collection(v) for k, v in self.collections.items()})
        when_values = self.when_values or [None]
        if len(when_values) == 1:
            return zip(elements, repeat(when_values[0]))
        return zip(elements, when_values, strict=True)

    def with_when_values(self, when_values: WhenValues) -> "MatchingCollections":
        """Copy these collections with other ``when`` values.

        The steps of a mapped-over subworkflow share its collections, so one step must not set its
        ``when`` values on them.
        """
        matching_collections = copy(self)
        matching_collections.when_values = when_values
        return matching_collections

    def when_values_from(self, outer: "MatchingCollections") -> WhenValues | None:
        """Take the ``when`` value of each execution from the subworkflow execution it belongs to.

        ``self`` maps over a step of a subworkflow that is itself mapped over ``outer``. The step's
        collections start with the levels of the outer ones and can have deeper levels, so the start of
        an execution's coordinate says which outer execution it belongs to. If the subworkflow is mapped
        over a list and the step over a list of lists, (1, 0) and (1, 2) belong to outer execution (1,).
        """
        if not outer.when_values:
            return None
        if len(set(outer.when_values)) == 1:
            return outer.when_values[:1]

        shared_rank = min(self.structure.rank, outer.structure.rank)
        outer_values: dict[Coordinate, set[bool | None]] = defaultdict(set)
        for coordinate, when_value in zip(outer.structure.walk_coordinates(), outer.when_values, strict=True):
            outer_values[coordinate[:shared_rank]].add(when_value)

        when_values: WhenValues = []
        for coordinate in self.structure.walk_coordinates():
            # A step that consumes some of the outer levels has several outer executions, which must agree.
            candidates = outer_values.get(coordinate[:shared_rank], set())
            if len(candidates) != 1:
                raise exceptions.MessageException(CANNOT_MATCH_WHEN_VALUES_ERROR_MESSAGE)
            when_values.extend(candidates)
        return when_values

    def subcollection_mapping_type(self, input_name: str) -> "CollectionTypeLike | None":
        return self.subcollection_types[input_name]

    @property
    def structure(self) -> "BaseTree":
        """Cross product of all unlinked collection structures with the linked collection structure."""
        effective_structure: Structure = leaf
        for unlinked_structure in self.unlinked_structures:
            effective_structure = effective_structure.multiply(unlinked_structure)
        linked_structure = self.linked_structure
        effective_structure = effective_structure.multiply(leaf if linked_structure is None else linked_structure)
        assert not isinstance(effective_structure, Leaf), "MatchingCollections has no collections to map over"
        return effective_structure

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
                matching_collections.__attempt_add_to_linked_match(
                    input_key, hdca, child_collection, collection_type_description, subcollection_type
                )
            else:
                structure = get_structure(
                    child_collection,
                    collection_type_description,
                    leaf_subcollection_type=subcollection_type,
                )
                matching_collections.unlinked_structures.append(structure)

        return matching_collections
