"""Plan implicit map-over of workflow steps across collections.

When a step's data inputs are connected to collections with deeper structure
than the input consumes, Galaxy runs the step once per matching coordinate and
collects the results - the step is "mapped over" its inputs. This module builds
that plan for one step: the resulting ``MatchingCollections`` (called
``collection_info`` throughout the workflow run code). See
``galaxy.model.dataset_collections.mapping_axes`` for how such a plan works, and
"Callable workflow boundaries" in doc/source/dev/collection_semantics.md for the
semantics implemented here.

Every step of a mapped-over subworkflow starts with the axes of the subworkflow,
in order, whether or not its inputs use them. These are the *inherited* axes. An
input whose collection was created along an inherited axis *follows* it: the
execution's coordinate on that axis selects the input's element. What the step
maps over beyond the inherited axes is its *residual*, and forms the step's own
linked axis.

``MapOverPlanner.plan_map_over`` is the entry point. It proceeds in phases:

1. Discover which of the step's inputs require matching
   (``_find_collections_to_match``). An input that follows inherited axes sees
   only the part of its collection below them. An input that takes a collection
   whole is not matched.
2. Separate the inputs that follow inherited axes from those that only
   introduce mapping of their own (``_extract_inherited_axis_bindings``). A
   materialized collection can reveal a deeper shape for an inherited axis,
   which is recorded as a refinement of that axis.
3. Match the other inputs with the ordinary collection matcher and add the
   residuals to their linked axis (``_add_residual_linked_axis``).
4. Nest the step's own plan in the inherited one and bind the separated inputs
   to the resulting axes (``_bind_inherited_inputs``).

The module-level functions after the planner support ``SubWorkflowModule``:
they shape pass-through outputs (child outputs wired directly to child inputs)
to the subworkflow's mapping structure.
"""

from collections.abc import (
    Iterable,
    Iterator,
)
from copy import copy
from dataclasses import (
    dataclass,
    replace,
)
from typing import (
    Any,
    TYPE_CHECKING,
    TypeAlias,
)

from galaxy import (
    exceptions,
    model,
)
from galaxy.model.dataset_collections import matching
from galaxy.model.dataset_collections.mapping_axes import (
    AxisLevels,
    CANNOT_MATCH_ERROR_MESSAGE,
    InputBinding,
    MappingAxis,
    merge_adjacent_levels,
)
from galaxy.model.dataset_collections.mapping_axis_ids import (
    AxisComponent,
    AxisPrefixId,
    AxisReference,
    ConsumerResidualAxisId,
    MappingAxisId,
    WorkflowMapAxisId,
    WorkflowMapSource,
)
from galaxy.model.dataset_collections.query import HistoryQuery
from galaxy.model.dataset_collections.structure import (
    get_collection,
    get_structure,
    Leaf,
    leaf,
    Tree,
    UninitializedTree,
)
from galaxy.objectstore import ObjectStorePopulator
from galaxy.tools.parameters.workflow_utils import NO_REPLACEMENT

if TYPE_CHECKING:
    from galaxy.managers.collections import DatasetCollectionManager
    from galaxy.managers.context import ProvidesHistoryContext
    from galaxy.model import (
        WorkflowInvocationStep,
        WorkflowOutput,
        WorkflowStep,
    )
    from galaxy.model.dataset_collections.structure import (
        BaseTree,
        CollectionLike,
        Structure,
    )
    from galaxy.model.dataset_collections.type_description import CollectionTypeDescription
    from galaxy.workflow.modules import InputDescription
    from galaxy.workflow.run import WorkflowProgress

# The axes along which a step output was created. References until something needs their structure after recovery.
OutputMappingAxes: TypeAlias = tuple[MappingAxis, ...] | tuple[AxisReference, ...]
# A materialized shape of inherited axes that is deeper than the shape the subworkflow was mapped over with.
AxisRefinements: TypeAlias = dict[MappingAxisId, MappingAxis]


@dataclass(frozen=True)
class SourceLevels:
    """Levels ``start`` up to ``stop`` of an axis that a connected collection has elements for."""

    axis: MappingAxis
    start: int
    stop: int

    @property
    def rank(self) -> int:
        return self.stop - self.start

    @property
    def is_whole_axis(self) -> bool:
        return self.rank == self.axis.rank

    @property
    def id(self) -> MappingAxisId | None:
        if self.is_whole_axis or self.axis.id is None:
            return self.axis.id
        return AxisPrefixId(parent=self.axis.id, rank=self.stop)


@dataclass(frozen=True)
class InheritedLevels:
    """Levels ``start`` up to ``stop`` of an inherited axis, before the axis has a position in the step's plan."""

    axis_id: MappingAxisId
    start: int
    stop: int


@dataclass(frozen=True)
class InheritedInput:
    """An input whose collection was created along inherited axes.

    ``levels`` select its element on those, and ``residual_axes`` are what the input maps over beyond them.
    """

    to_match: matching.CollectionToMatch
    levels: tuple[InheritedLevels, ...]
    residual_axes: tuple[MappingAxis, ...] = ()


class MapOverPlanner:
    """Build the map-over plan for one workflow step (see module docstring)."""

    def __init__(self, trans: "ProvidesHistoryContext"):
        self.trans = trans

    def plan_map_over(
        self, progress: "WorkflowProgress", step: "WorkflowStep", all_inputs: "list[InputDescription]"
    ) -> matching.MatchingCollections | None:
        """Build the map-over plan for one workflow step.

        ``all_inputs`` holds the step's input descriptions as produced by
        ``WorkflowModule.get_all_inputs``.
        """
        collections_to_match = self._find_collections_to_match(progress, step, all_inputs)
        # This removes inherited inputs from collections_to_match: passing them
        # to the ordinary matcher would count the same coordinate a second time.
        inherited_inputs, axis_refinements = self._extract_inherited_axis_bindings(progress, step, collections_to_match)
        direct_linked_input_names = [
            input_name for input_name, to_match in collections_to_match.items() if to_match.linked
        ]
        linked_axis_id = self._assign_linked_axis_identity(
            progress,
            step,
            collections_to_match,
            [input_name for input_name, inherited in inherited_inputs.items() if inherited.residual_axes],
        )
        collection_info = self.trans.app.dataset_collection_manager.match_collections(collections_to_match)
        collection_info = self._add_residual_linked_axis(
            collection_info, inherited_inputs, linked_axis_id, direct_linked_input_names
        )
        inherited_collection_info = progress.subworkflow_collection_info
        if inherited_collection_info:
            # Nesting an empty plan keeps the axes and when values, without the subworkflow step's own inputs.
            context = matching.MatchingCollections().nested_in(inherited_collection_info)
            for axis_id, refined_axis in axis_refinements.items():
                context = context.refine_axis(axis_id, refined_axis.structure, refined_axis.components)
            collection_info = collection_info.nested_in(context) if collection_info else context
            return self._bind_inherited_inputs(collection_info, inherited_inputs, linked_axis_id)
        if collection_info:
            # The invocation is not mapped over, but it might still be conditional.
            collection_info.when_values = progress.when_values
        return collection_info

    @staticmethod
    def _bind_inherited_inputs(
        collection_info: matching.MatchingCollections,
        inherited_inputs: dict[str, InheritedInput],
        linked_axis_id: MappingAxisId | None,
    ) -> matching.MatchingCollections:
        """Add the inputs that were kept from the ordinary matcher, now that every axis has its position."""
        axis_indices = {axis.id: index for index, axis in enumerate(collection_info.mapping_axes)}
        bindings = dict(collection_info.bindings)
        collections = dict(collection_info.collections)
        subcollection_types = dict(collection_info.subcollection_types)
        for input_name, inherited in inherited_inputs.items():
            levels = [AxisLevels(axis_indices[each.axis_id], each.start, each.stop) for each in inherited.levels]
            if inherited.residual_axes:
                residual_rank = sum(axis.rank for axis in inherited.residual_axes)
                levels.append(AxisLevels(axis_indices[linked_axis_id], 0, residual_rank))
            bindings[input_name] = InputBinding(inherited.to_match.hdca, tuple(levels))
            collections[input_name] = inherited.to_match.hdca
            subcollection_types[input_name] = inherited.to_match.subcollection_type
        bound = copy(collection_info)
        bound.bindings = bindings
        # Ordered like the inputs of a step outside of a subworkflow.
        bound.collections = dict(sorted(collections.items()))
        bound.subcollection_types = subcollection_types
        return bound

    @classmethod
    def _add_residual_linked_axis(
        cls,
        collection_info: matching.MatchingCollections | None,
        inherited_inputs: dict[str, InheritedInput],
        linked_axis_id: MappingAxisId | None,
        direct_linked_input_names: list[str],
    ) -> matching.MatchingCollections | None:
        """Let the residuals of inherited inputs share the linked axis of the step's other inputs.

        The deepest one gives the axis its structure, and the others follow its outer levels.
        """
        candidates: list[tuple[str, MappingAxis]] = []
        for input_name, inherited in inherited_inputs.items():
            if inherited.residual_axes:
                structure = inherited.residual_axes[0].structure
                for axis in inherited.residual_axes[1:]:
                    structure = structure.multiply(axis.structure)
                components = cls._combined_axis_components(inherited.residual_axes)
                candidates.append((input_name, MappingAxis(structure, linked_axis_id, components)))
        if not candidates:
            return collection_info

        collection_info = copy(collection_info) if collection_info else matching.MatchingCollections()
        mapping_axes = list(collection_info.mapping_axes)
        linked_axis_index = next(
            (index for index, axis in enumerate(mapping_axes) if axis.id == linked_axis_id), len(mapping_axes)
        )
        if linked_axis_index < len(mapping_axes):
            candidates.append((min(direct_linked_input_names), mapping_axes[linked_axis_index]))

        _, reference = min(candidates, key=lambda item: (-item[1].rank, not item[1].structure.children_known, item[0]))
        if not all(reference.structure.refines(candidate.structure) for _, candidate in candidates):
            raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
        linked_axis = replace(
            reference,
            components=tuple(component for _, candidate in candidates for component in candidate.components),
        )
        mapping_axes[linked_axis_index:] = [linked_axis]
        collection_info.mapping_axes = mapping_axes
        collection_info.linked_structure = linked_axis.structure
        return collection_info

    def _extract_inherited_axis_bindings(
        self, progress: "WorkflowProgress", step: "WorkflowStep", collections_to_match: matching.CollectionsToMatch
    ) -> tuple[dict[str, InheritedInput], AxisRefinements]:
        """Remove the inputs that follow inherited axes from ``collections_to_match``."""
        inherited_collection_info = progress.subworkflow_collection_info
        if not inherited_collection_info:
            return {}, {}
        inherited_ranks = self._inherited_ranks(inherited_collection_info)
        sources_by_input = {
            input_name: self._source_levels(progress, step, input_name)
            for input_name, _to_match in collections_to_match.items()
        }
        inherited_input_names = {
            input_name
            for input_name, sources in sources_by_input.items()
            if any(source.axis.id in inherited_ranks for source in sources)
        }
        has_direct_linked_peer = any(
            input_name not in inherited_input_names and to_match.linked
            for input_name, to_match in collections_to_match.items()
        )
        inherited_inputs: dict[str, InheritedInput] = {}
        axis_refinements: AxisRefinements = {}
        # Residual axes that became levels of a refined inherited axis, with the id of that axis.
        embedded_axes: list[tuple[MappingAxisId, MappingAxis]] = []
        for input_name in [name for name, _to_match in collections_to_match.items() if name in inherited_input_names]:
            to_match = collections_to_match.pop(input_name)
            sources = sources_by_input[input_name]
            followed_sources = [source for source in sources if source.axis.id in inherited_ranks]
            mapping_structure = self._mapping_structure(to_match)
            levels: list[InheritedLevels] = []
            remaining_rank = mapping_structure.rank
            for source in followed_sources:
                axis = source.axis
                assert axis.id is not None
                consumed_rank = min(source.rank, remaining_rank)
                if not consumed_rank:
                    break
                stop = source.start + consumed_rank
                if stop > inherited_ranks[axis.id]:
                    # Levels that the input takes whole are not executions of this step.
                    self._record_axis_refinement(axis_refinements, self._refined_up_to(axis, stop))
                levels.append(InheritedLevels(axis.id, source.start, stop))
                remaining_rank -= consumed_rank
            inherited_rank = mapping_structure.rank - remaining_rank
            residual_axes = self._take_axis_prefix(
                (source.axis for source in sources if source.axis.id not in inherited_ranks), remaining_rank
            )
            covered_residual_rank = sum(axis.rank for axis in residual_axes)
            if covered_residual_rank < remaining_rank:
                # A collection materialized by a mapped step can reveal a
                # deeper, branch-dependent shape for the inherited axis.
                # Keep that entire tree as one axis: splitting off a
                # synthetic suffix would incorrectly require every outer
                # branch to have the same shape and identifiers.
                # An input that takes part of the axis whole can't extend it:
                # its deeper levels are not the ones the axis has there.
                followed_axis = (
                    followed_sources[0].axis
                    if len(followed_sources) == 1 and followed_sources[0].is_whole_axis
                    else None
                )
                if followed_axis and followed_axis.rank < inherited_ranks[followed_axis.id]:
                    followed_axis = None
                residual_structure = None
                if followed_axis and residual_axes:
                    try:
                        residual_structure = self._structure_suffix(mapping_structure, inherited_rank)
                    except exceptions.MessageException:
                        pass
                if followed_axis and (residual_structure is None if residual_axes else not has_direct_linked_peer):
                    assert followed_axis.id is not None
                    embedded_axes.extend((followed_axis.id, axis) for axis in residual_axes)
                    self._record_axis_refinement(
                        axis_refinements,
                        MappingAxis(
                            mapping_structure,
                            followed_axis.id,
                            self._combined_axis_components((followed_axis, *residual_axes)),
                        ),
                    )
                    levels = [InheritedLevels(followed_axis.id, 0, mapping_structure.rank)]
                    residual_axes = ()
                elif residual_structure is not None and not has_direct_linked_peer:
                    residual_axes = (MappingAxis(residual_structure, residual_axes[0].id),)
                else:
                    suffix_axis = MappingAxis(
                        self._structure_suffix(mapping_structure, inherited_rank + covered_residual_rank),
                        ConsumerResidualAxisId(
                            source_axes=tuple(source.id for source in sources if source.id is not None),
                            covered_rank=covered_residual_rank,
                        ),
                    )
                    residual_axes += (suffix_axis,)
            inherited_inputs[input_name] = InheritedInput(to_match, tuple(levels), residual_axes)
        inherited_inputs = {
            input_name: self._promote_embedded_residual_axes(inherited, axis_refinements)
            for input_name, inherited in inherited_inputs.items()
        }
        if embedded_axes:
            inherited_inputs.update(
                self._promote_direct_linked_inputs(collections_to_match, axis_refinements, embedded_axes)
            )
        return inherited_inputs, axis_refinements

    @staticmethod
    def _inherited_ranks(inherited_collection_info: matching.MatchingCollections) -> dict[MappingAxisId | None, int]:
        return {axis.id: axis.rank for axis in inherited_collection_info.mapping_axes if axis.id is not None}

    def _refined_up_to(self, axis: MappingAxis, rank: int) -> MappingAxis:
        """The axis without the levels below the outer ``rank``."""
        if rank == axis.rank:
            return axis
        components = tuple(component for component in axis.components if component.path_stop <= rank)
        return MappingAxis(self._structure_prefix(axis.structure, rank), axis.id, components)

    @staticmethod
    def _record_axis_refinement(refinements: AxisRefinements, candidate: MappingAxis) -> None:
        """Remember the deepest shape seen for an axis. The shapes from different inputs have to agree."""
        assert candidate.id is not None
        known = refinements.get(candidate.id)
        if known is None:
            refinements[candidate.id] = candidate
            return
        deepest, other = (candidate, known) if candidate.rank > known.rank else (known, candidate)
        if not deepest.structure.refines(other.structure):
            raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
        refinements[candidate.id] = replace(deepest, components=(*deepest.components, *other.components))

    @staticmethod
    def _combined_axis_components(axes: Iterable[MappingAxis]) -> tuple[AxisComponent, ...]:
        """The components of ``axes`` in an axis that has all their levels."""
        components: list[AxisComponent] = []
        offset = 0
        for axis in axes:
            components.extend(
                AxisComponent(
                    id=component.id,
                    path_start=offset + component.path_start,
                    path_stop=offset + component.path_stop,
                )
                for component in axis.components
            )
            offset += axis.rank
        return tuple(components)

    @staticmethod
    def _promote_embedded_residual_axes(inherited: InheritedInput, axis_refinements: AxisRefinements) -> InheritedInput:
        """Follow the refined axis instead of a residual axis that is part of it."""
        levels = list(inherited.levels)
        residual_axes = []
        for residual_axis in inherited.residual_axes:
            for axis_id in dict.fromkeys(each.axis_id for each in inherited.levels):
                refined_axis = axis_refinements.get(axis_id)
                if (
                    refined_axis
                    and residual_axis.id is not None
                    and (component := refined_axis.component(residual_axis.id))
                ):
                    levels.append(InheritedLevels(axis_id, component.path_start, component.path_stop))
                    break
            else:
                residual_axes.append(residual_axis)
        return replace(inherited, levels=tuple(levels), residual_axes=tuple(residual_axes))

    def _promote_direct_linked_inputs(
        self,
        collections_to_match: matching.CollectionsToMatch,
        axis_refinements: AxisRefinements,
        embedded_axes: list[tuple[MappingAxisId, MappingAxis]],
    ) -> dict[str, InheritedInput]:
        """Let the step's other linked inputs follow the levels that their linked axis became part of."""
        promoted = {}
        for input_name, to_match in list(collections_to_match.items()):
            if not to_match.linked:
                continue
            direct_structure = self._mapping_structure(to_match)
            candidates = set()
            for refined_axis_id, embedded_axis in embedded_axes:
                assert embedded_axis.id is not None
                component = axis_refinements[refined_axis_id].component(embedded_axis.id)
                if component and embedded_axis.structure.refines(direct_structure):
                    start = component.path_start
                    candidates.add(InheritedLevels(refined_axis_id, start, start + direct_structure.rank))
            if len(candidates) != 1:
                raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
            collections_to_match.pop(input_name)
            promoted[input_name] = InheritedInput(to_match, tuple(candidates))
        return promoted

    def _collection_type_description(self, collection_types: list[str]) -> "CollectionTypeDescription":
        collection_type_descriptions = self.trans.app.dataset_collection_manager.collection_type_descriptions
        return collection_type_descriptions.for_collection_type(":".join(collection_types))

    def _structure_suffix(self, structure: "BaseTree", prefix_rank: int) -> "BaseTree":
        """The structure below the outer ``prefix_rank`` levels, which has to be the same everywhere."""
        if prefix_rank == 0:
            return structure
        collection_types = structure.collection_type_description.collection_type.split(":")
        type_description = self._collection_type_description(collection_types[prefix_rank:])
        if not isinstance(structure, Tree):
            return UninitializedTree(type_description)

        candidates = [structure]
        for _depth in range(prefix_rank):
            next_candidates = []
            for candidate in candidates:
                for _identifier, child in candidate.children:
                    if not isinstance(child, Tree):
                        raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
                    next_candidates.append(child)
            candidates = next_candidates
        if not candidates:
            return UninitializedTree(type_description)
        reference = candidates[0]
        for candidate in candidates[1:]:
            if not reference.compatible_shape(candidate) or not self._structures_have_same_identifiers(
                reference, candidate
            ):
                raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
        return reference

    def _structure_prefix(self, structure: "BaseTree", rank: int) -> "BaseTree":
        """The structure of the outer ``rank`` levels."""
        collection_types = structure.collection_type_description.collection_type.split(":")
        if rank <= 0 or rank > len(collection_types):
            raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
        if rank == len(collection_types):
            return structure

        def truncate_structure(candidate: "Structure", types: list[str]) -> "Structure":
            if not types:
                return leaf
            description = self._collection_type_description(types)
            if not isinstance(candidate, Tree):
                return UninitializedTree(description)
            return Tree(
                [(identifier, truncate_structure(child, types[1:])) for identifier, child in candidate.children],
                description,
            )

        prefix = truncate_structure(structure, collection_types[:rank])
        assert not isinstance(prefix, Leaf)
        return prefix

    @classmethod
    def _structures_have_same_identifiers(cls, left: "Structure", right: "Structure") -> bool:
        if not isinstance(left, Tree) or not isinstance(right, Tree):
            return left.is_leaf and right.is_leaf
        return len(left.children) == len(right.children) and all(
            left_identifier == right_identifier and cls._structures_have_same_identifiers(left_child, right_child)
            for (left_identifier, left_child), (right_identifier, right_child) in zip(left.children, right.children)
        )

    def _mapping_structure(self, to_match: matching.CollectionToMatch) -> "BaseTree":
        """The structure an input maps over, down to what it consumes."""
        child_collection = get_collection(to_match.hdca)
        return get_structure(
            child_collection,
            self._collection_type_description([child_collection.collection_type]),
            leaf_subcollection_type=to_match.subcollection_type,
        )

    def _take_axis_prefix(self, axes: Iterable[MappingAxis], rank: int) -> tuple[MappingAxis, ...]:
        """The first axes that have ``rank`` levels together, cutting the last one short if it has more."""
        selected_axes: list[MappingAxis] = []
        remaining_rank = rank
        for axis in axes:
            if remaining_rank <= 0:
                break
            if axis.rank > remaining_rank:
                assert axis.id is not None
                axis = MappingAxis(
                    self._structure_prefix(axis.structure, remaining_rank),
                    AxisPrefixId(parent=axis.id, rank=remaining_rank),
                )
            selected_axes.append(axis)
            remaining_rank -= axis.rank
        return tuple(selected_axes)

    def _hydrate_output_mapping_axes(
        self, progress: "WorkflowProgress", output: "CollectionLike", references: tuple[AxisReference, ...]
    ) -> tuple[MappingAxis, ...]:
        """Turn persisted references into axes, taking their structure from the output created along them."""
        inherited_collection_info = progress.subworkflow_collection_info
        if inherited_collection_info:
            inherited_axes_by_id = {axis.id: axis for axis in inherited_collection_info.mapping_axes}
            inherited_axes = []
            for reference in references:
                inherited_axis = inherited_axes_by_id.get(reference.id)
                if inherited_axis is None or AxisReference.from_axis(inherited_axis) != reference:
                    break
                inherited_axes.append(inherited_axis)
            if len(inherited_axes) == len(references):
                return tuple(inherited_axes)

        try:
            output_collection = get_collection(output)
            output_collection_type = output_collection.collection_type
        except AttributeError as exc:
            raise exceptions.MessageException(
                "Persisted mapped workflow output lineage requires a dataset collection output"
            ) from exc

        expected_collection_types = [
            collection_type for reference in references for collection_type in reference.collection_type.split(":")
        ]
        output_collection_types = output_collection_type.split(":")
        if output_collection_types[: len(expected_collection_types)] != expected_collection_types:
            raise exceptions.MessageException(
                "Persisted workflow output mapping does not match the output collection's leading structure"
            )
        mapping_structure = Tree.for_dataset_collection(
            output_collection, self._collection_type_description(expected_collection_types)
        )

        hydrated_axes = []
        prefix_rank = 0
        for reference in references:
            remaining_structure = self._structure_suffix(mapping_structure, prefix_rank)
            axis_structure = self._structure_prefix(remaining_structure, reference.rank)
            hydrated_axes.append(MappingAxis(axis_structure, reference.id, reference.components))
            prefix_rank += reference.rank
        return tuple(hydrated_axes)

    def _source_levels(
        self, progress: "WorkflowProgress", step: "WorkflowStep", input_name: str
    ) -> tuple[SourceLevels, ...]:
        """The axis levels along which the collections connected to an input were created."""
        all_levels: dict[tuple[MappingAxisId | None, int], SourceLevels] = {}
        for connection in step.input_connections_by_name.get(input_name, []):
            source_step_id = connection.output_step.id
            inherited_levels = progress.inherited_input_levels.get(source_step_id)
            if inherited_levels is not None:
                inherited_axes = progress.subworkflow_collection_info.mapping_axes
                sources = [
                    SourceLevels(inherited_axes[levels.axis_index], levels.start, levels.stop)
                    for levels in merge_adjacent_levels(inherited_levels)
                ]
            else:
                axes = progress.mapping_axes_for_output(
                    source_step_id,
                    connection.output_name,
                    self._hydrate_output_mapping_axes,
                )
                sources = [SourceLevels(axis, 0, axis.rank) for axis in axes]
            for source in sources:
                all_levels.setdefault((source.axis.id, source.start), source)
        return tuple(all_levels.values())

    @staticmethod
    def _assign_linked_axis_identity(
        progress: "WorkflowProgress",
        step: "WorkflowStep",
        collections_to_match: matching.CollectionsToMatch,
        residual_input_names: Iterable[str] = (),
    ) -> MappingAxisId | None:
        """Identify the step's linked axis by the outputs of this invocation that it maps over."""
        linked_inputs = {name: to_match for name, to_match in collections_to_match.items() if to_match.linked}
        linked_input_names = [*linked_inputs, *residual_input_names]
        if not linked_input_names:
            return None

        sources = {
            (connection.output_step.id, connection.output_name)
            for input_name in linked_input_names
            for connection in step.input_connections_by_name.get(input_name, [])
        }
        axis_id = WorkflowMapAxisId(
            invocation_id=progress.workflow_invocation.id,
            sources=tuple(
                WorkflowMapSource(workflow_step_id=workflow_step_id, output_name=output_name)
                for workflow_step_id, output_name in sorted(sources)
            ),
        )
        for to_match in linked_inputs.values():
            to_match.axis_id = axis_id
        return axis_id

    def _find_collections_to_match(
        self, progress: "WorkflowProgress", step: "WorkflowStep", all_inputs: "list[InputDescription]"
    ) -> matching.CollectionsToMatch:
        collections_to_match = matching.CollectionsToMatch()
        dataset_collection_type_descriptions = self.trans.app.dataset_collection_manager.collection_type_descriptions

        for input_dict in all_inputs:
            name = input_dict["name"]
            data = progress.replacement_for_input(self.trans, step, input_dict)
            if not isinstance(data, (model.DatasetCollectionInstance, model.DatasetCollectionElement)):
                continue
            if not data.collection.allow_implicit_mapping:
                continue

            is_data_param = input_dict["input_type"] == "dataset"
            is_data_collection_param = input_dict["input_type"] == "dataset_collection"
            if not is_data_collection_param and not (is_data_param and input_dict["multiple"]):
                # Mapped over down to the datasets.
                collections_to_match.add(name, data)
                continue

            if is_data_param:
                # multiple="true" data input, acts like "list" collection_type.
                consumed_collection_types: list[str] | None = ["list"]
            else:
                consumed_collection_types = self._declared_collection_input_types(input_dict)
            history_query = HistoryQuery.from_collection_types(
                consumed_collection_types,
                dataset_collection_type_descriptions,
            )
            inherited_rank = self._inherited_rank(progress, step, name)
            map_over_type: str | None
            if inherited_rank:
                map_over_type = self._type_consumed_per_execution(
                    history_query, data.collection.collection_type, inherited_rank
                )
            elif history_query.direct_match(data):
                continue
            else:
                map_over_type = history_query.map_over_type(data)
                if not map_over_type:
                    continue
            collections_to_match.add(
                name,
                data,
                subcollection_type=(
                    dataset_collection_type_descriptions.for_collection_type(map_over_type) if map_over_type else None
                ),
            )

        self._add_when_expression_collections(progress, step, all_inputs, collections_to_match)
        return collections_to_match

    @staticmethod
    def _declared_collection_input_types(input_dict: "InputDescription") -> list[str] | None:
        """Collection types a dataset_collection input declares it consumes, None for any."""
        if declared := input_dict.get("collection_types"):
            return declared
        collection_type = input_dict.get("collection_type")
        return [collection_type] if collection_type else None

    def _inherited_rank(self, progress: "WorkflowProgress", step: "WorkflowStep", input_name: str) -> int:
        """How many outer levels of an input's collection the execution of the mapped-over subworkflow selects."""
        inherited_collection_info = progress.subworkflow_collection_info
        if not inherited_collection_info:
            return 0
        inherited_ranks = self._inherited_ranks(inherited_collection_info)
        return sum(
            max(min(source.stop, inherited_ranks[source.axis.id]) - source.start, 0)
            for source in self._source_levels(progress, step, input_name)
            if source.axis.id in inherited_ranks
        )

    @staticmethod
    def _type_consumed_per_execution(
        history_query: HistoryQuery, collection_type: str, inherited_rank: int
    ) -> str | None:
        """The type that an input consumes from a collection with elements for the executions of a subworkflow.

        Each execution has the element below the outer ``inherited_rank`` levels, and the input treats that
        like it treats any collection: it takes it whole if it can, and is mapped over it otherwise.
        """
        element_type = ":".join(collection_type.split(":")[inherited_rank:])
        if not element_type:
            # The element is a dataset, which only a paired_or_unpaired input takes as a collection.
            split_type = history_query.split_type(collection_type)
            return split_type if split_type == "single_datasets" else None
        if history_query.accepts(element_type):
            return element_type
        return history_query.split_type(element_type) or element_type

    def _add_when_expression_collections(
        self,
        progress: "WorkflowProgress",
        step: "WorkflowStep",
        all_inputs: "list[InputDescription]",
        collections_to_match: matching.CollectionsToMatch,
    ) -> None:
        """Match collections wired to a conditional step's execution state.

        Inputs consumed only by the step's when expression do not appear in
        ``all_inputs`` but still drive mapping.
        """
        if not step.when_expression:
            return
        known_input_names = {input_dict["name"] for input_dict in all_inputs}
        for step_input in step.inputs:
            step_input_name = step_input.name
            if step_input_name is None:
                continue
            input_in_execution_state = step_input_name not in known_input_names
            if input_in_execution_state and step_input_name in step.input_connections_by_name:
                maybe_collection = progress.replacement_for_connection(
                    step.input_connections_by_name[step_input_name][0]
                )
                if hasattr(maybe_collection, "collection"):
                    # TODO: is a "collection" attribute always enough to treat this as matchable?
                    collections_to_match.add(step_input_name, maybe_collection)


def shape_passthrough_output(
    trans: "ProvidesHistoryContext",
    invocation_step: "WorkflowInvocationStep",
    workflow_output: "WorkflowOutput",
    workflow_output_label: str,
    replacement: Any,
    collection_info: matching.MatchingCollections | None,
) -> Any:
    """Give a directly exported child input the callable's mapping shape."""
    output_step = workflow_output.workflow_step
    if not collection_info or not output_step.is_input_type or replacement is NO_REPLACEMENT:
        return replacement

    parent_step = invocation_step.workflow_step
    input_name = next(
        (
            connection.input_name
            for connection in parent_step.input_connections
            if connection.input_subworkflow_step_id == output_step.id
        ),
        None,
    )
    binding = collection_info.bindings.get(input_name) if input_name else None
    if (
        binding
        and False not in (collection_info.when_values or ())
        and binding_covers_mapping_axes(binding, collection_info.mapping_axes)
    ):
        # The incoming object already contains every inherited coordinate;
        # preserve its identity instead of materializing an equivalent copy.
        return replacement

    per_coordinate_values = []
    for iteration_elements, when_value in collection_info.slice_collections():
        if binding:
            assert input_name
            element = iteration_elements[input_name]
            value = element.hda if element.hda else element.child_collection
        else:
            value = replacement
        per_coordinate_values.append((value, when_value is False))

    suffix_type = passthrough_value_collection_type(
        per_coordinate_values[0][0] if per_coordinate_values else replacement
    )
    mapping_structure = collection_info.structure
    assert isinstance(mapping_structure, Tree)
    output_values = iter(per_coordinate_values)
    skipped_hda = (
        create_skipped_passthrough_hda(trans, invocation_step)
        if any(skipped for _value, skipped in per_coordinate_values)
        else None
    )
    collection_manager = trans.app.dataset_collection_manager
    history = invocation_step.workflow_invocation.history

    def output_collection_type(structure: Tree) -> str:
        mapping_type = structure.collection_type_description.collection_type
        return f"{mapping_type}:{suffix_type}" if suffix_type else mapping_type

    def build_elements(structure: Tree) -> dict[str | None, Any]:
        elements: dict[str | None, Any] = {}
        for identifier, child_structure in structure.children:
            if isinstance(child_structure, Tree):
                elements[identifier] = collection_manager.create_dataset_collection(
                    trans,
                    collection_type=output_collection_type(child_structure),
                    elements=build_elements(child_structure),
                    column_definitions=child_structure.column_definitions,
                    rows=child_structure.columns_metadata,
                )
            else:
                value, skipped = next(output_values)
                elements[identifier] = passthrough_value_object(
                    collection_manager,
                    trans,
                    history,
                    value,
                    skipped_hda if skipped else None,
                )
        return elements

    return collection_manager.create(
        trans,
        history,
        name=f"{parent_step.label or 'Subworkflow'}: {workflow_output_label}",
        collection_type=output_collection_type(mapping_structure),
        elements=build_elements(mapping_structure),
        column_definitions=mapping_structure.column_definitions,
        rows=mapping_structure.columns_metadata,
    )


def binding_covers_mapping_axes(binding: InputBinding, mapping_axes: list[MappingAxis]) -> bool:
    """Return whether a binding selects every level of every axis, in order."""

    def split_levels(all_levels: Iterable[AxisLevels]) -> Iterator[tuple[int, int]]:
        for levels in all_levels:
            for level in range(levels.start, levels.stop):
                yield levels.axis_index, level

    every_axis = (AxisLevels(index, 0, axis.rank) for index, axis in enumerate(mapping_axes))
    return list(split_levels(binding.levels)) == list(split_levels(every_axis))


def passthrough_value_collection_type(value: Any) -> str | None:
    if isinstance(value, model.HistoryDatasetCollectionAssociation):
        return value.collection.collection_type
    if isinstance(value, model.DatasetCollection):
        return value.collection_type
    if isinstance(value, model.DatasetCollectionElement) and value.child_collection:
        return value.child_collection.collection_type
    if isinstance(value, model.HistoryDatasetAssociation):
        return None
    raise exceptions.MessageException(
        "Mapped subworkflow parameter pass-through outputs are not supported; only datasets and collections can "
        "carry mapping structure."
    )


def passthrough_value_object(
    collection_manager: "DatasetCollectionManager",
    trans: "ProvidesHistoryContext",
    history: model.History,
    value: Any,
    skipped_hda: model.HistoryDatasetAssociation | None = None,
) -> model.HistoryDatasetAssociation | model.DatasetCollection:
    if isinstance(value, model.HistoryDatasetAssociation):
        return skipped_hda or value
    if isinstance(value, model.HistoryDatasetCollectionAssociation):
        collection = value.collection
    elif isinstance(value, model.DatasetCollection):
        collection = value
    elif isinstance(value, model.DatasetCollectionElement):
        if value.hda:
            return skipped_hda or value.hda
        child_collection = value.child_collection
        assert child_collection is not None
        collection = child_collection
    else:
        raise exceptions.MessageException(
            "Mapped subworkflow parameter pass-through outputs are not supported; only datasets and collections "
            "can carry mapping structure."
        )
    assert collection is not None
    return collection_manager.create_dataset_collection(
        trans,
        collection_type=collection.collection_type,
        elements={
            element.element_identifier: passthrough_value_object(
                collection_manager, trans, history, element, skipped_hda
            )
            for element in collection.elements
        },
        history=history,
        column_definitions=collection.column_definitions,
        rows={
            element.element_identifier: element.columns
            for element in collection.elements
            if element.columns is not None
        },
    )


def create_skipped_passthrough_hda(
    trans: "ProvidesHistoryContext", invocation_step: "WorkflowInvocationStep"
) -> model.HistoryDatasetAssociation:
    history = invocation_step.workflow_invocation.history
    hda = model.HistoryDatasetAssociation(
        name="Subworkflow pass-through - skipped",
        history=history,
        create_dataset=True,
        flush=False,
    )
    history.add_dataset(hda)
    hda.set_skipped(ObjectStorePopulator(trans.app, trans.user), replace_dataset=False)
    trans.sa_session.add(hda)
    return hda
