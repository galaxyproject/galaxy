from typing import Any

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockTrans
from galaxy.managers.workflows import WorkflowContentsManager
from galaxy.tool_util.parser import get_tool_source
from galaxy.tools import create_tool_from_source
from .workflow_support import MockApp

DYNAMIC_CONDITIONAL_TOOL = """
<tool id="dynamic_conditional" name="dynamic_conditional" version="1.0">
    <command>echo</command>
    <inputs>
        <conditional name="cond">
            <param name="mode" type="select" label="Mode" dynamic_options="[('B', 'b', True)]"/>
            <when value="a">
                <param name="text" type="text"/>
            </when>
        </conditional>
        <param name="after" type="text" label="After"/>
    </inputs>
    <outputs/>
</tool>
"""


def test_preview_shows_selector_without_matching_case():
    trans: Any = MockTrans(app=MockApp())
    tool = create_tool_from_source(
        trans.app, get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=DYNAMIC_CONDITIONAL_TOOL)
    )
    trans.app.toolbox.tools[tool.id] = tool
    step = model.WorkflowStep()
    step.type = "tool"
    step.tool_id = tool.id
    step.tool_version = tool.version
    step.order_index = 0
    step.tool_inputs = {"cond": {"mode": "b"}, "after": "value"}
    workflow = model.Workflow()
    workflow.steps = [step]

    preview = WorkflowContentsManager(trans.app, trans.app.trs_proxy)._workflow_to_dict_preview(trans, workflow)

    assert preview["steps"][0]["inputs"] == [
        {"type": "conditional", "label": "Mode", "value": "b"},
        {"type": "text", "label": "After", "value": "value"},
    ]
