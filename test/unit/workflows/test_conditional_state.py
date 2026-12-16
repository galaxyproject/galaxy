import json
from copy import deepcopy
from typing import cast

import pytest

from galaxy.app_unittest_utils import tools_support
from galaxy.app_unittest_utils.galaxy_mock import MockTrans
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.model import History
from galaxy.tools import ToolBox
from galaxy.workflow.modules import ToolModule
from .workflow_support import MockToolbox

CONDITIONAL = """<conditional name="conditional_parameter">
    <param name="test_parameter" type="boolean" />
    <when value="true">
        <param name="integer_parameter" type="integer" value="1" />
    </when>
    <when value="false">
        <param name="boolean_parameter" type="boolean" />
    </when>
</conditional>"""


class TestConditionalState(tools_support.UsesTools):
    def setup_method(self):
        self.setup_app()
        self.app._toolbox = cast(ToolBox, MockToolbox())
        self.trans = cast(ProvidesHistoryContext, MockTrans(self.app, history=History()))

    def teardown_method(self):
        self.tear_down_app()

    def _init_inputs(self, inputs=CONDITIONAL):
        self._init_tool(f"""<tool id="conditional_state" name="conditional_state" version="1.0">
            <command>echo</command>
            <inputs>{inputs}</inputs>
            <outputs><data name="out" format="txt" /></outputs>
        </tool>""")

    def _module(self, state, **kwds):
        cast(MockToolbox, self.app.toolbox).tools[self.tool.id] = self.tool
        module = ToolModule(self.trans, self.tool.id)
        original = deepcopy(state)
        module.recover_state(state, **kwds)
        assert state == original
        return module

    @pytest.mark.parametrize("checked", [False, True])
    @pytest.mark.parametrize("nested", [False, True])
    @pytest.mark.parametrize("selector", [{}, {"test_parameter": None}])
    def test_missing_boolean_selector_warns_after_round_trip(self, checked, nested, selector):
        inputs = CONDITIONAL.replace('type="boolean" />', f'type="boolean" checked="{checked}" />', 1)
        self._init_inputs(inputs)
        state = {"conditional_parameter": {**selector, "integer_parameter": 5}}
        imported = self._module(state)
        saved = json.loads(json.dumps(imported.get_state(nested=nested)))
        stored_conditional = saved["conditional_parameter"]
        if not nested:
            stored_conditional = json.loads(stored_conditional)
        assert stored_conditional == state["conditional_parameter"]
        loaded = self._module(saved)

        messages = loaded.check_and_update_state()

        message = messages["conditional_parameter|test_parameter"]
        assert message == (
            "No value is stored for this selector, so 'false' is used."
            " Stored values that are not used: 'conditional_parameter|integer_parameter'."
        )
        # Loading the stored definition again must still require review.
        assert self._module(saved).check_and_update_state() == messages
        # Checking warnings must not silently accept the proposed correction on export.
        assert loaded.get_state(nested=nested) == saved
        assert loaded.check_and_update_state() == messages
        assert self._module(loaded.get_state()).check_and_update_state() == messages
        # The editor shows the selected case, saving it there accepts the correction.
        accepted = self._module(loaded.get_tool_state(), from_tool_form=True)
        assert not self._module(accepted.get_state()).check_and_update_state()
        assert accepted.state.inputs["conditional_parameter"]["test_parameter"] is False

    @pytest.mark.parametrize(
        "state",
        [
            {},
            {"conditional_parameter": {}},
            {"conditional_parameter": {"boolean_parameter": True}},
            {"conditional_parameter": {"test_parameter": True, "integer_parameter": 5}},
            {"conditional_parameter": {"test_parameter": False, "boolean_parameter": True}},
            {"conditional_parameter": {"test_parameter": None, "boolean_parameter": True}},
        ],
    )
    def test_valid_conditional_state_does_not_gain_warnings(self, state):
        self._init_inputs()
        imported = self._module(state)
        loaded = self._module(imported.get_state())

        assert not loaded.check_and_update_state()

    @pytest.mark.parametrize(
        "inputs,state,prefix",
        [
            (
                f'<section name="section" title="Section">{CONDITIONAL}</section>',
                {"section": {"conditional_parameter": {"integer_parameter": 5}}},
                "section|conditional_parameter|",
            ),
            (
                f'<repeat name="repeat" title="Repeat">{CONDITIONAL}</repeat>',
                {"repeat": [{"conditional_parameter": {"integer_parameter": 5}}]},
                "repeat_0|conditional_parameter|",
            ),
            (
                f'<repeat name="repeat" title="Repeat">{CONDITIONAL}</repeat>',
                {"repeat": [{"__index__": 4}, {"__index__": 7, "conditional_parameter": {"integer_parameter": 5}}]},
                "repeat_1|conditional_parameter|",
            ),
            (
                (
                    '<conditional name="outer"><param name="enabled" type="boolean" />'
                    f'<when value="true">{CONDITIONAL}</when><when value="false" /></conditional>'
                ),
                {"outer": {"enabled": True, "conditional_parameter": {"integer_parameter": 5}}},
                "outer|conditional_parameter|",
            ),
        ],
    )
    def test_nested_missing_selector_reports_full_input_path(self, inputs, state, prefix):
        self._init_inputs(inputs)
        loaded = self._module(self._module(state).get_state())

        message = loaded.check_and_update_state()[f"{prefix}test_parameter"]

        assert f"{prefix}integer_parameter" in message

    def test_filling_defaults_does_not_hide_lost_values(self):
        self._init_inputs()
        imported = self._module({"conditional_parameter": {"integer_parameter": 5}}, fill_defaults=True)
        loaded = self._module(imported.get_state())

        assert "conditional_parameter|test_parameter" in loaded.check_and_update_state()

    @pytest.mark.parametrize("fill_defaults", [False, True])
    def test_missing_select_selector_reports_lost_values(self, fill_defaults):
        inputs = CONDITIONAL.replace(
            '<param name="test_parameter" type="boolean" />',
            '<param name="test_parameter" type="select">'
            '<option value="true">True</option><option value="false">False</option></param>',
        )
        self._init_inputs(inputs)
        imported = self._module({"conditional_parameter": {"integer_parameter": 5}}, fill_defaults=fill_defaults)
        loaded = self._module(imported.get_state())

        message = loaded.check_and_update_state()["conditional_parameter|test_parameter"]

        assert "conditional_parameter|integer_parameter" in message
        assert "The selected case is unavailable/invalid. Using default: 'true'." in message
        assert "no valid case" not in message

    @pytest.mark.parametrize("invalid", [{}, {"selector": None}, {"selector": "removed"}])
    def test_dropped_values_are_kept_next_to_conditional_without_valid_case(self, invalid):
        self._init_inputs(
            '<conditional name="other"><param name="selector" type="select"><option value="a">a</option></param>'
            f'<when value="a" /></conditional>{CONDITIONAL}'
        )
        stored = {"integer_parameter": 5}

        loaded = self._module(self._module({"other": invalid, "conditional_parameter": stored}).get_state())

        assert loaded.get_state()["conditional_parameter"] == stored
        messages = loaded.check_and_update_state()
        assert "other|selector" in messages
        assert "conditional_parameter|integer_parameter" in messages["conditional_parameter|test_parameter"]

    def test_editor_save_accepts_replacement_of_removed_select_option(self):
        inputs = CONDITIONAL.replace(
            '<param name="test_parameter" type="boolean" />',
            '<param name="test_parameter" type="select">'
            '<option value="false">False</option><option value="true">True</option></param>',
        )
        self._init_inputs(inputs)
        stored = {"test_parameter": "removed", "__current_case__": 0, "integer_parameter": 5}
        loaded = self._module({"conditional_parameter": stored})
        message = loaded.check_and_update_state()["conditional_parameter|test_parameter"]
        assert "'conditional_parameter|integer_parameter'" in message
        assert loaded.get_state()["conditional_parameter"] == stored
        # The first check replaced the selector in the module's state.
        assert loaded.check_and_update_state()["conditional_parameter|test_parameter"] == (
            "The stored selector is missing or matches no case."
            " Stored values that are not used: 'conditional_parameter|integer_parameter'."
        )

        accepted = self._module(loaded.get_tool_state(), from_tool_form=True)

        assert not self._module(accepted.get_state()).check_and_update_state()

    def test_editor_state_shows_step_input_default_in_flagged_conditional(self):
        self._init_inputs()
        defaults = {"conditional_parameter|boolean_parameter": True}
        loaded = self._module({"conditional_parameter": {"integer_parameter": 5}})
        assert loaded.check_and_update_state()
        loaded.show_step_input_defaults(defaults, [])

        saved = self._module(loaded.get_tool_state(), from_tool_form=True)

        assert not saved.step_input_defaults_changed_in_form(defaults, [])

    @pytest.mark.parametrize("selector", [False, "false", {"__class__": "ConnectedValue"}])
    def test_explicit_selector_does_not_report_values_of_other_case(self, selector):
        self._init_inputs()
        module = self._module({"conditional_parameter": {"test_parameter": selector, "integer_parameter": 5}})

        assert not module.check_and_update_state()

    def test_repeat_instance_added_for_connection_is_saved(self):
        self._init_inputs(
            '<repeat name="repeat" title="Repeat"><param name="input" type="data" format="txt" optional="true" />'
            f"{CONDITIONAL}</repeat>"
        )
        stored = {"integer_parameter": 5}
        module = self._module(
            {"repeat": [{"conditional_parameter": stored}]},
            fill_defaults=True,
            input_connections={"repeat_1|input": [{"id": 0, "output_name": "out"}]},
        )

        first, second = module.get_state()["repeat"]

        assert first["conditional_parameter"] == stored
        assert first["input"] == {"__class__": "RuntimeValue"}
        assert second["conditional_parameter"]["test_parameter"] is False

    @pytest.mark.parametrize("selector", [{}, {"test_parameter": None}, {"test_parameter": False}])
    def test_removed_parameter_does_not_gain_conditional_warning(self, selector):
        self._init_inputs()
        module = self._module({"conditional_parameter": {**selector, "removed_parameter": 5}})

        assert not module.check_and_update_state()

    def test_null_conditional_is_filled_with_defaults(self):
        self._init_inputs()
        module = self._module({"conditional_parameter": None}, fill_defaults=True)

        assert module.get_state()["conditional_parameter"] == {
            "test_parameter": False,
            "boolean_parameter": False,
        }

    def test_null_conditional_keeps_values_next_to_it(self):
        self._init_inputs(
            f'<section name="section" title="Section">{CONDITIONAL}'
            '<param name="number" type="integer" value="7" /></section>'
            f'<repeat name="repeat" title="Repeat">{CONDITIONAL}</repeat>'
        )
        module = self._module(
            {
                "section": {"conditional_parameter": None, "number": 9},
                "repeat": [
                    {"conditional_parameter": None},
                    {"conditional_parameter": {"test_parameter": True, "integer_parameter": 5}},
                ],
            },
            fill_defaults=True,
        )

        state = module.get_state()

        assert state["section"]["number"] == "9"
        assert state["repeat"][1]["conditional_parameter"]["integer_parameter"] == "5"

    def test_only_affected_groups_are_preserved(self):
        self._init_inputs(
            CONDITIONAL
            + '<section name="section" title="Section"><param name="number" type="integer" value="7" /></section>'
            + '<repeat name="repeat" title="Repeat"><param name="number" type="integer" value="8" /></repeat>'
            + CONDITIONAL.replace('name="conditional_parameter"', 'name="unaffected"')
        )
        module = self._module(
            {"conditional_parameter": {"integer_parameter": 5}, "section": {}, "repeat": [{}], "unaffected": {}},
            fill_defaults=True,
        )

        saved = module.get_state()

        assert saved["conditional_parameter"] == {"integer_parameter": 5}
        assert saved["section"] == {"number": "7"}
        assert saved["repeat"] == [{"__index__": 0, "number": "8"}]
        assert saved["unaffected"] == {"test_parameter": False, "boolean_parameter": False}

    @pytest.mark.parametrize(
        "parameters,reported",
        [
            ({"test_parameter": True, "integer_parameter": 8}, False),
            ({"test_parameter": True}, True),
            ({"integer_parameter": 8}, True),
        ],
    )
    def test_run_parameters_replace_dropped_values(self, parameters, reported):
        self._init_inputs()
        module = self._module({"conditional_parameter": {"integer_parameter": 5}})

        module.compute_runtime_state(
            self.trans, step_updates={f"conditional_parameter|{name}": value for name, value in parameters.items()}
        )

        assert bool(module.check_and_update_state()) is reported

    def test_explicit_form_correction_clears_warning(self):
        self._init_inputs()
        module = self._module({"conditional_parameter": {"integer_parameter": 5}})
        module.recover_state(
            {"conditional_parameter": {"test_parameter": True, "integer_parameter": 5}}, from_tool_form=True
        )
        loaded = self._module(module.get_state())

        assert not loaded.check_and_update_state()
        assert loaded.state.inputs["conditional_parameter"]["integer_parameter"] == 5

    @pytest.mark.parametrize("placeholder", ["RuntimeValue", "ConnectedValue"])
    def test_missing_selector_with_runtime_placeholder_does_not_require_review(self, placeholder):
        self._init_tool_for_path("test/functional/tools/collection_paired_conditional_structured_like.xml")
        imported = self._module({"cond": {"input1": {"__class__": placeholder}}}, fill_defaults=True)
        loaded = self._module(imported.get_state())

        assert not loaded.check_and_update_state()

    @pytest.mark.parametrize(
        "stored",
        [
            {"integer_parameter": None},
            {"section": {}},
            {"section": {"input": {"__class__": "ConnectedValue"}}},
            {"repeat": []},
            {"repeat": [{"__index__": 0, "input": {"__class__": "RuntimeValue"}}]},
        ],
    )
    def test_missing_selector_without_lost_values_does_not_require_review(self, stored):
        data_input = '<param name="input" type="data" format="txt" optional="true" />'
        groups = (
            f'<section name="section" title="Section">{data_input}</section>'
            f'<repeat name="repeat" title="Repeat">{data_input}</repeat>'
        )
        self._init_inputs(CONDITIONAL.replace('<when value="true">', f'<when value="true">{groups}'))
        module = self._module({"conditional_parameter": stored})

        assert not module.check_and_update_state()

    def test_runtime_placeholder_does_not_hide_other_lost_values(self):
        self._init_inputs()
        imported = self._module(
            {
                "conditional_parameter": {
                    "integer_parameter": 5,
                    "boolean_parameter": {"__class__": "RuntimeValue"},
                }
            }
        )
        loaded = self._module(imported.get_state())

        message = loaded.check_and_update_state()["conditional_parameter|test_parameter"]

        assert "conditional_parameter|integer_parameter" in message
        assert "conditional_parameter|boolean_parameter" not in message
