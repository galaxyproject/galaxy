from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.managers.jobs import _legacy_conditional_values
from galaxy.tool_util.parser import get_tool_source
from galaxy.tools import create_tool_from_source
from galaxy.tools.parameters import params_to_strings

CONDITIONAL = """
<conditional name="cond">
    <param name="mode" type="select">
        <option value="a">A</option>
        <option value="b">B</option>
    </param>
    <when value="a"/>
    <when value="b">
        <param name="text" type="text"/>
    </when>
</conditional>
"""
TOOL = f"""
<tool id="nested_conditionals" name="nested_conditionals" version="1.0">
    <command>echo</command>
    <inputs>
        <repeat name="rep" title="Repeat">{CONDITIONAL}</repeat>
        <section name="sec" title="Section">{CONDITIONAL}</section>
        <param name="plain" type="text"/>
    </inputs>
    <outputs/>
</tool>
"""


def test_legacy_values_of_conditionals_in_repeat_and_section():
    app = MockApp()
    tool = create_tool_from_source(app, get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=TOOL))
    params = {
        "rep": [
            {"__index__": 0, "cond": {"mode": "a"}},
            {"__index__": 1, "cond": {"mode": "b", "text": "x"}},
        ],
        "sec": {"cond": {"mode": "b", "text": "y"}},
        "plain": "z",
    }
    param_dump = params_to_strings(tool.inputs, params, app, nested=True)

    assert _legacy_conditional_values(tool.inputs, param_dump) == {
        "rep": [
            {"__index__": 0, "cond": {"mode": "a", "__current_case__": 0}},
            {"__index__": 1, "cond": {"mode": "b", "text": "x", "__current_case__": 1}},
        ],
        "sec": {"cond": {"mode": "b", "text": "y", "__current_case__": 1}},
    }
