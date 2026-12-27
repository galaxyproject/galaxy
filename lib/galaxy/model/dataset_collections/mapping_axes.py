"""Model of an implicit map-over: which executions it has, and what each one gets.

Connecting a collection to an input that wants a dataset runs the tool or workflow step once per
element. With several such inputs there are two ways to combine them:

- *Linked* inputs, the default, advance together. Two lists of 3 datasets give 3 executions.
- *Unlinked* inputs give every combination. A list of 2 and a list of 3 give 6 executions.

A *mapping axis* is one independent dimension of this. All linked inputs share one axis, and each
unlinked input has an axis of its own. The executions are nested loops over the axes, with the first
axis outermost. With ``x`` unlinked, and ``a`` and ``b`` linked::

    for x in xs:                 # first axis
        for a, b in zip(as, bs): # second axis
            run(x, a, b)

An axis is not the same thing as a collection level. Mapping over a ``list:paired`` down to its
datasets is a single axis, because the pairs can't be chosen independently of the list: each element
has its own. The number of levels is the *rank* of the axis, 2 here, and a *coordinate* on the axis
has one index per level: (1, 0) is the first dataset of the second pair.

Three things make up a ``MappingPlan``:

- the axes, in order;
- a binding per input, which says how the coordinates of an execution select the input's element;
- the ``when`` values, if the step is conditional: one per execution, where False skips it.

The outputs of the executions are collected into implicit collections with the plan's ``structure``.
Its leaves have the same order as the executions, so the nth execution fills the nth leaf.

A step in a mapped-over subworkflow runs for every execution of the subworkflow. In terms of axes, its
plan starts with the axes of the subworkflow, and an axis of its own that is the same dimension as one
of those is merged with it. Axes have an optional id to tell, see ``mapping_axis_ids``.
``MappingPlan.nested_in`` composes plans like that, but the workflow planner doesn't use it yet: a step
with mapped inputs is planned on its own, and only takes its ``when`` values from the subworkflow
(``MappingPlan.when_values_from``).
"""

from collections import defaultdict
from collections.abc import (
    Callable,
    Iterator,
)
from copy import copy
from dataclasses import (
    dataclass,
    replace,
)
from itertools import (
    product,
    repeat,
)
from typing import (
    Self,
    TYPE_CHECKING,
    TypeAlias,
)

from galaxy import exceptions
from .mapping_axis_ids import (
    AxisComponent,
    MappingAxisId,
)
from .structure import (
    Coordinate,
    element_at,
    get_collection,
    Leaf,
    leaf,
)

if TYPE_CHECKING:
    from galaxy.model import DatasetCollectionElement
    from .structure import (
        BaseTree,
        CollectionLike,
        Structure,
    )

CANNOT_MATCH_ERROR_MESSAGE = "Cannot match collection types."
CANNOT_MATCH_WHEN_VALUES_ERROR_MESSAGE = (
    "Cannot match the collections a step maps over to the 'when' values of the subworkflow it is in."
)

# One coordinate per axis, in axis order. Identifies an execution.
ExecutionCoordinates: TypeAlias = tuple[Coordinate, ...]
# The ``when`` value of each execution, in order. A single value applies to every execution.
WhenValues: TypeAlias = list[bool | None]
# What an execution gets: the element selected from each input, and its ``when`` value.
CollectionSlice: TypeAlias = tuple[dict[str, "DatasetCollectionElement"], bool | None]


@dataclass(frozen=True)
class MappingAxis:
    """One independent dimension of a map-over.

    ``components`` are the axes this one consists of, if it was refined into deeper levels. They
    always include an axis with an id itself, as the component spanning all levels.
    """

    structure: "BaseTree"
    id: MappingAxisId | None = None
    components: tuple[AxisComponent, ...] = ()

    def __post_init__(self) -> None:
        components: dict[MappingAxisId, AxisComponent] = {}
        for component in self.components:
            # Refining an axis can find a component again with more levels, which replaces the old one.
            known = components.get(component.id)
            if known is None or _level_count(component) > _level_count(known):
                components[component.id] = component
        if self.id is not None:
            components[self.id] = AxisComponent(id=self.id, path_start=0, path_stop=self.rank)
        object.__setattr__(self, "components", tuple(components.values()))

    @property
    def rank(self) -> int:
        """Number of collection levels the axis spans."""
        return self.structure.rank

    @property
    def is_empty(self) -> bool:
        return self.structure.children_known and len(self.structure) == 0

    def coordinates(self) -> Iterator[Coordinate]:
        return self.structure.walk_coordinates()

    def component(self, axis_id: MappingAxisId) -> AxisComponent | None:
        """The levels of this axis that are the axis with this id."""
        return next((component for component in self.components if component.id == axis_id), None)


def _level_count(component: AxisComponent) -> int:
    return component.path_stop - component.path_start


@dataclass(frozen=True)
class AxisLevels:
    """Levels ``start`` up to ``stop`` of an axis."""

    axis_index: int
    start: int
    stop: int


@dataclass(frozen=True)
class InputBinding:
    """The axis levels that select the elements of an input, one for each level mapped over."""

    collection: "CollectionLike"
    levels: tuple[AxisLevels, ...]

    def select(self, coordinates: ExecutionCoordinates) -> "DatasetCollectionElement":
        """The input's element for an execution."""
        coordinate = tuple(
            index for levels in self.levels for index in coordinates[levels.axis_index][levels.start : levels.stop]
        )
        return element_at(get_collection(self.collection), coordinate)


class MappingPlan:
    """The executions of a map-over, see the module documentation."""

    def __init__(
        self,
        mapping_axes: list[MappingAxis] | None = None,
        bindings: dict[str, InputBinding] | None = None,
        when_values: WhenValues | None = None,
    ) -> None:
        self.mapping_axes = mapping_axes or []
        self.bindings = bindings or {}
        self.when_values = when_values

    @property
    def structure(self) -> "BaseTree":
        """The structure of the implicit collections: every axis nested in the ones before it."""
        structure: Structure = leaf
        for axis in self.mapping_axes:
            structure = structure.multiply(axis.structure)
        assert not isinstance(structure, Leaf), "Nothing to map over"
        return structure

    def executions(self) -> Iterator[ExecutionCoordinates]:
        # An empty axis leaves no executions, so the coordinates of the other axes needn't be known.
        if any(axis.is_empty for axis in self.mapping_axes):
            return iter(())
        return product(*(axis.coordinates() for axis in self.mapping_axes))

    def slice_collections(self) -> Iterator[CollectionSlice]:
        """Yield the elements selected from the inputs, and the ``when`` value, for every execution."""
        elements = (
            {input_name: binding.select(coordinates) for input_name, binding in self.bindings.items()}
            for coordinates in self.executions()
        )
        when_values = self.when_values or [None]
        if len(when_values) == 1:
            return zip(elements, repeat(when_values[0]))
        return zip(elements, when_values, strict=True)

    def with_when_values(self, when_values: WhenValues) -> Self:
        """Copy this plan with other ``when`` values.

        The steps of a mapped-over subworkflow share its plan, so one step must not set its ``when``
        values on it.
        """
        plan = copy(self)
        plan.when_values = when_values
        return plan

    def nested_in(self, outer: "MappingPlan") -> Self:
        """The plan for mapping over ``self`` in every execution of ``outer``.

        ``self`` keeps its inputs, and takes its ``when`` values from ``outer``. An axis with the id of an
        outer axis is that axis. It can have fewer levels, in which case the inner ones repeat elements.
        """
        assert not self.when_values, "when values are evaluated for the executions of the nested plan"
        axes = list(outer.mapping_axes)
        nested_index: dict[int, int] = {}
        for index, axis in enumerate(self.mapping_axes):
            same_axis_index = next(
                (other_index for other_index, other in enumerate(axes) if axis.id is not None and axis.id == other.id),
                None,
            )
            if same_axis_index is None:
                nested_index[index] = len(axes)
                axes.append(axis)
            elif axes[same_axis_index].structure.refines(axis.structure):
                nested_index[index] = same_axis_index
            else:
                raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)

        nested = copy(self)
        nested.mapping_axes = axes
        nested.bindings = {
            input_name: replace(
                binding,
                levels=tuple(replace(levels, axis_index=nested_index[levels.axis_index]) for levels in binding.levels),
            )
            for input_name, binding in self.bindings.items()
        }
        outer_axis_count = len(outer.mapping_axes)
        nested.when_values = nested._when_values_of(outer, lambda coordinates: coordinates[:outer_axis_count])
        return nested

    def refine_axis(
        self, axis_id: MappingAxisId, structure: "BaseTree", components: tuple[AxisComponent, ...] = ()
    ) -> Self:
        """Split the elements of an axis into deeper levels.

        The number of deeper elements can differ between the elements. If a step in a mapped-over
        subworkflow turns every element into a list, later steps in it have one execution for each
        element of those lists. An input or ``when`` value of the original axis repeats for them.
        """
        axis_index = next((index for index, axis in enumerate(self.mapping_axes) if axis.id == axis_id), None)
        if axis_index is None:
            raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)
        axis = self.mapping_axes[axis_index]
        if not axis.structure.children_known or not structure.children_known or not structure.refines(axis.structure):
            raise exceptions.MessageException(CANNOT_MATCH_ERROR_MESSAGE)

        def unrefined(coordinates: ExecutionCoordinates) -> ExecutionCoordinates:
            return (
                *coordinates[:axis_index],
                coordinates[axis_index][: axis.rank],
                *coordinates[axis_index + 1 :],
            )

        refined = copy(self)
        refined.mapping_axes = list(self.mapping_axes)
        refined.mapping_axes[axis_index] = MappingAxis(structure, axis_id, components or axis.components)
        refined.when_values = refined._when_values_of(self, unrefined)
        return refined

    def _when_values_of(
        self, other: "MappingPlan", execution_of_other: Callable[[ExecutionCoordinates], ExecutionCoordinates]
    ) -> WhenValues | None:
        """Give each execution the ``when`` value of an execution of another plan."""
        if not other.when_values or len(other.when_values) == 1:
            return other.when_values
        when_values = dict(zip(other.executions(), other.when_values, strict=True))
        return [when_values[execution_of_other(coordinates)] for coordinates in self.executions()]

    def when_values_from(self, outer: "MappingPlan") -> WhenValues | None:
        """Take the ``when`` value of each execution from the subworkflow execution it belongs to.

        ``self`` is the plan of a step in a subworkflow, and ``outer`` the plan of that subworkflow. The
        step's collections start with the levels of the outer ones and can have deeper levels, so the start of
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
