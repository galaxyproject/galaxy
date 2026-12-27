"""Identities of mapping axes.

Each step plans its own map-over, so two steps can end up with an axis each for what is the same
dimension. If a mapped-over subworkflow has 3 executions, a step inside that maps over data from the
same collection should run 3 times, not 3 times for each of the 3. The structures can't tell: two
unrelated lists can look exactly alike. An identity can, because it says where the axis comes from.
Axes with equal identities are the same dimension.
"""

from typing import (
    Annotated,
    Literal,
    Self,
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


AxisPrefixId.model_rebuild()
ConsumerResidualAxisId.model_rebuild()
