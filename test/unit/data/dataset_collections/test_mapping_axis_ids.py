import json
from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from galaxy.model.dataset_collections.mapping_axes import MappingAxis
from galaxy.model.dataset_collections.mapping_axis_ids import (
    AxisComponent,
    AxisPrefixId,
    AxisReference,
    ConsumerResidualAxisId,
    LiteralAxisId,
    WorkflowMapAxisId,
    WorkflowMapSource,
)
from galaxy.model.dataset_collections.structure import UninitializedTree
from .test_matching import TYPE_DESCRIPTION_FACTORY

WORKFLOW_MAP = WorkflowMapAxisId(
    invocation_id=83, sources=(WorkflowMapSource(workflow_step_id=107, output_name="output"),)
)
WORKFLOW_MAP_JSON = {
    "kind": "workflow_map",
    "invocation_id": 83,
    "sources": [{"workflow_step_id": 107, "output_name": "output"}],
}
RESIDUAL = ConsumerResidualAxisId(source_axes=(WORKFLOW_MAP, LiteralAxisId(value="input")), covered_rank=1)
RESIDUAL_JSON = {
    "kind": "consumer_residual",
    "source_axes": [WORKFLOW_MAP_JSON, {"kind": "literal", "value": "input"}],
    "covered_rank": 1,
}
PREFIX = AxisPrefixId(parent=RESIDUAL, rank=2)
PREFIX_JSON = {"kind": "axis_prefix", "parent": RESIDUAL_JSON, "rank": 2}

REFERENCE = AxisReference(
    id=PREFIX,
    rank=2,
    collection_type="list:paired",
    components=(
        AxisComponent(id=WORKFLOW_MAP, path_start=0, path_stop=1),
        AxisComponent(id=PREFIX, path_start=0, path_stop=2),
    ),
)
REFERENCE_JSON = {
    "id": PREFIX_JSON,
    "rank": 2,
    "collection_type": "list:paired",
    "components": [
        {"id": WORKFLOW_MAP_JSON, "path_start": 0, "path_stop": 1},
        {"id": PREFIX_JSON, "path_start": 0, "path_stop": 2},
    ],
}


def test_reference_json():
    """Stored references must stay readable, so this format can't change without a migration."""
    assert REFERENCE.model_dump(mode="json") == REFERENCE_JSON
    assert AxisReference.model_validate(json.loads(json.dumps(REFERENCE_JSON))) == REFERENCE


def test_reference_restores_an_axis():
    structure = UninitializedTree(TYPE_DESCRIPTION_FACTORY.for_collection_type("list:paired"))
    axis = MappingAxis(structure, PREFIX, (AxisComponent(id=WORKFLOW_MAP, path_start=0, path_stop=1),))
    reference = AxisReference.from_axis(axis)
    assert reference == REFERENCE
    assert MappingAxis(structure, reference.id, reference.components) == axis


def test_axis_without_identity_has_no_reference():
    axis = MappingAxis(UninitializedTree(TYPE_DESCRIPTION_FACTORY.for_collection_type("list")))
    with pytest.raises(ValueError, match="without an identity"):
        AxisReference.from_axis(axis)


@pytest.mark.parametrize(
    "path, value",
    [
        (["rank"], 3),
        (["rank"], True),
        (["collection_type"], ""),
        (["unexpected"], 1),
        (["components", 0, "path_stop"], 0),
        (["components", 0, "path_stop"], 3),
        (["components", 0, "path_start"], -1),
        (["components", 0, "id", "sources", 0, "workflow_step_id"], "107"),
        (["id", "kind"], "unknown"),
        (["id", "rank"], 0),
        (["id", "parent", "covered_rank"], -1),
        (["id", "parent", "source_axes", 1, "value"], True),
    ],
)
def test_malformed_reference_is_rejected(path, value):
    reference: Any = deepcopy(REFERENCE_JSON)
    target = reference
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValidationError):
        AxisReference.model_validate(reference)


def test_sources_must_be_sorted():
    sources = tuple(WorkflowMapSource(workflow_step_id=step_id, output_name="output") for step_id in (2, 1))
    with pytest.raises(ValidationError, match="must be sorted"):
        WorkflowMapAxisId(invocation_id=1, sources=sources)
