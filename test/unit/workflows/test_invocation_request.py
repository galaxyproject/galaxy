"""Rerunning an invocation resubmits its exported request, so the export has to pass the run request checks."""

from typing import (
    Any,
    cast,
)

import pytest

from galaxy import model
from galaxy.webapps.galaxy.services.invocations import InvocationsService
from galaxy.workflow.modules import (
    InputParameterModule,
    module_factory,
)
from .workflow_support import MockTrans

MULTIPLE = {"parameter_type": "text", "multiple": True}
RESTRICTED = {"parameter_type": "text", "restrictions": ["5", "6"]}


@pytest.mark.parametrize(
    "parameter_def, recorded, exported",
    [
        ({"parameter_type": "text"}, 5, "5"),
        ({"parameter_type": "text"}, 5.5, "5.5"),
        ({"parameter_type": "text"}, True, "True"),
        ({"parameter_type": "text"}, "abc", "abc"),
        (MULTIPLE, ["a", 5], ["a", "5"]),
        (RESTRICTED, 5, "5"),
        ({"parameter_type": "boolean"}, "yes", True),
        ({"parameter_type": "boolean"}, 1, True),
        ({"parameter_type": "boolean"}, 0, False),
        ({"parameter_type": "boolean"}, "maybe", False),
        ({"parameter_type": "integer"}, "5", "5"),
    ],
)
@pytest.mark.parametrize("label", ["p", None])
def test_recorded_parameter_value_can_be_rerun(label, parameter_def, recorded, exported):
    trans: Any = MockTrans()
    step = model.WorkflowStep()
    step.type = "parameter_input"
    step.label = label
    step.order_index = 0
    step.tool_inputs = {"optional": False, **parameter_def}
    invocation = _invocation(trans, step, recorded)

    service = InvocationsService(trans.security, *(cast(Any, None),) * 4)
    request = service.serialize_workflow_invocation_to_request(trans, invocation)

    value = request.inputs[label or "0"]
    assert value == exported
    assert type(value) is type(exported)
    module = module_factory.from_workflow_step(trans, step)
    assert isinstance(module, InputParameterModule)
    assert module.validate_input_value(trans, module.get_runtime_inputs(step)["input"], value) == exported


def _invocation(trans, step, value):
    workflow = model.Workflow()
    workflow.steps = [step]
    trans.save_workflow(workflow)
    invocation = model.WorkflowInvocation()
    invocation.workflow = workflow
    invocation.history = model.History()
    invocation.add_input(value, step=step)
    trans.sa_session.add(invocation)
    trans.sa_session.commit()
    return invocation
