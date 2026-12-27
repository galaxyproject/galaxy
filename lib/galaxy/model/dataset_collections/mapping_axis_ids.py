"""Identities of mapping axes.

Each step plans its own map-over, so two steps can end up with an axis each for what is the same
dimension. If a mapped-over subworkflow has 3 executions, a step inside that maps over data from the
same collection should run 3 times, not 3 times for each of the 3. The structures can't tell: two
unrelated lists can look exactly alike. An identity can, because it says where the axis comes from.
Axes with equal identities are the same dimension.

``AxisReference`` is what can be stored about an axis to recognize it later. The models here define the
JSON form, so changing a field changes the format.
"""

from typing import (
    Annotated,
    Literal,
    Self,
    TYPE_CHECKING,
    TypeAlias,
)

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
    StrictInt,
    StrictStr,
)

if TYPE_CHECKING:
    from .mapping_axes import MappingAxis


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LiteralAxisId(_FrozenModel):
    """An axis named directly, for example after an input."""

    kind: Literal["literal"] = "literal"
    value: StrictStr | StrictInt


class WorkflowMapSource(_FrozenModel):
    """An output that a workflow step mapped over."""

    workflow_step_id: StrictInt
    output_name: StrictStr


class WorkflowMapAxisId(_FrozenModel):
    """The linked axis of a step in a workflow invocation, identified by the outputs mapped over."""

    kind: Literal["workflow_map"] = "workflow_map"
    invocation_id: StrictInt
    sources: tuple[WorkflowMapSource, ...]

    @field_validator("sources")
    @classmethod
    def _check_order(cls, sources: tuple[WorkflowMapSource, ...]) -> tuple[WorkflowMapSource, ...]:
        keys = [(source.workflow_step_id, source.output_name) for source in sources]
        if keys != sorted(keys):
            # Otherwise the same outputs could give two different identities.
            raise ValueError("sources must be sorted by workflow step id and output name")
        return sources


class AxisPrefixId(_FrozenModel):
    """The outermost ``rank`` levels of another axis."""

    kind: Literal["axis_prefix"] = "axis_prefix"
    parent: "MappingAxisId"
    rank: Annotated[StrictInt, Field(gt=0)]


class ConsumerResidualAxisId(_FrozenModel):
    """What is left to map over of a collection once ``covered_rank`` of its levels have an axis.

    ``source_axes`` are the axes that the collection was created along.
    """

    kind: Literal["consumer_residual"] = "consumer_residual"
    source_axes: tuple["MappingAxisId", ...]
    covered_rank: Annotated[StrictInt, Field(ge=0)]


MappingAxisId: TypeAlias = Annotated[
    LiteralAxisId | WorkflowMapAxisId | AxisPrefixId | ConsumerResidualAxisId,
    Field(discriminator="kind"),
]


class AxisComponent(_FrozenModel):
    """An axis that is part of a deeper one, as its levels ``path_start`` up to ``path_stop``.

    For example, a step in a subworkflow mapped over a list can split each element into a list. If
    later steps map over that ``list:list``, its first level still is the axis of the subworkflow.
    """

    id: MappingAxisId
    path_start: Annotated[StrictInt, Field(ge=0)]
    path_stop: StrictInt

    @model_validator(mode="after")
    def _check_levels(self) -> Self:
        if self.path_stop <= self.path_start:
            raise ValueError("path_stop must be greater than path_start")
        return self


class AxisReference(_FrozenModel):
    """What identifies an axis, without the structure of the collections mapped over.

    Write it with ``model_dump(mode="json")`` and read it with ``model_validate``.
    """

    id: MappingAxisId
    rank: StrictInt
    collection_type: Annotated[StrictStr, Field(min_length=1)]
    components: tuple[AxisComponent, ...]

    @model_validator(mode="after")
    def _check_rank(self) -> Self:
        if self.rank != len(self.collection_type.split(":")):
            raise ValueError("rank does not match the collection type")
        if any(component.path_stop > self.rank for component in self.components):
            raise ValueError("a component has more levels than the axis")
        return self

    @classmethod
    def from_axis(cls, axis: "MappingAxis") -> Self:
        if axis.id is None:
            raise ValueError("Cannot refer to a mapping axis without an identity")
        return cls(
            id=axis.id,
            rank=axis.rank,
            collection_type=axis.structure.collection_type_description.collection_type,
            components=axis.components,
        )

    def up_to(self, rank: int) -> Self:
        """The same axis, for a collection that only has its outer ``rank`` levels."""
        if rank == self.rank:
            return self
        components = [component for component in self.components if component.path_stop <= rank]
        return type(self)(
            id=self.id,
            rank=rank,
            collection_type=":".join(self.collection_type.split(":")[:rank]),
            components=(*components, AxisComponent(id=self.id, path_start=0, path_stop=rank)),
        )


AxisPrefixId.model_rebuild()
ConsumerResidualAxisId.model_rebuild()
