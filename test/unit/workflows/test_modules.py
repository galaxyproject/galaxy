import json
from typing import (
    Any,
    NamedTuple,
)
from unittest import mock

import pytest
from sqlalchemy.exc import IntegrityError

from galaxy import model
from galaxy.exceptions import (
    InternalServerError,
    RequestParameterInvalidException,
)
from galaxy.managers.workflows import WorkflowContentsManager
from galaxy.model.dataset_collections import matching
from galaxy.model.dataset_collections.mapping_axes import (
    AxisLevels,
    CANNOT_MATCH_ERROR_MESSAGE,
    InputBinding,
    MappingAxis,
)
from galaxy.model.dataset_collections.mapping_axis_ids import (
    AxisComponent,
    AxisReference,
    LiteralAxisId,
    WorkflowMapAxisId,
    WorkflowMapSource,
)
from galaxy.model.dataset_collections.structure import (
    leaf,
    Tree,
    UninitializedTree,
)
from galaxy.objectstore.unittest_utils import Config as ObjectStoreConfig
from galaxy.schema.invocation import FailureReason
from galaxy.tool_util.parameters import (
    input_models_for_tool_source,
    state as parameter_state,
)
from galaxy.tool_util.parser.output_objects import ToolOutput
from galaxy.tool_util.unittest_utils.parameters import parameter_tool_source
from galaxy.tool_util_models.parameters import create_job_internal_model
from galaxy.tools.parameters import (
    params_from_strings,
    populate_state,
)
from galaxy.tools.parameters.basic import (
    HiddenDataToolParameter,
    HiddenToolParameter,
    ParameterValueError,
    TextToolParameter,
)
from galaxy.tools.parameters.meta import to_decoded_json
from galaxy.tools.parameters.workflow_utils import (
    ConnectedValue,
    NO_REPLACEMENT,
    RuntimeValue,
    workflow_building_modes,
)
from galaxy.util import (
    bunch,
    XML,
)
from galaxy.workflow import (
    map_over,
    modules,
)
from galaxy.workflow.workflow_parameter_input_definitions import split_numeric_bounds
from .workflow_support import (
    expression_json_hda,
    MockTrans,
    yaml_to_model,
)


def test_input_has_no_errors():
    trans = MockTrans()
    input_step_module = modules.module_factory.from_dict(trans, {"type": "data_input"})
    assert not input_step_module.get_errors()


def test_valid_new_tool_has_no_errors():
    trans = MockTrans()
    mock_tool = __mock_tool()
    trans.app.toolbox.tools["cat1"] = mock_tool
    tool_module = modules.module_factory.from_dict(trans, {"type": "tool", "tool_id": "cat1"})
    assert not tool_module.get_errors()


def test_data_input_default_state():
    trans = MockTrans()
    module = modules.module_factory.from_dict(trans, {"type": "data_input", "label": "Input Dataset"})
    __assert_has_runtime_input(module, label="Input Dataset")


def test_data_input_modified_state():
    module = __from_state({"type": "data_input", "label": "Cool Input"})
    __assert_has_runtime_input(module, label="Cool Input")


def test_data_input_step_modified_state():
    module = __from_step(type="data_input", label="Cool Input")
    __assert_has_runtime_input(module, label="Cool Input")


def test_data_input_compute_runtime_state_default():
    module = __from_step(type="data_input")
    state, errors = module.compute_runtime_state(module.trans, module.test_step)
    assert not errors
    assert "input" in state.inputs
    assert state.inputs["input"] is NO_REPLACEMENT


def test_data_input_compute_runtime_state_args():
    module = __from_step(type="data_input")
    tool_state = module.get_state()
    hda = model.HistoryDatasetAssociation()
    with mock.patch("galaxy.workflow.modules.check_param") as check_method:
        check_method.return_value = (hda, None)
        state, errors = module.compute_runtime_state(
            module.trans, module.test_step, {"input": 4, "tool_state": tool_state}
        )
    assert not errors
    assert "input" in state.inputs
    assert state.inputs["input"] is hda


def test_data_input_connections():
    module = __from_step(type="data_input")
    assert len(module.get_data_inputs()) == 0
    outputs = module.get_data_outputs()
    assert len(outputs) == 1
    output = outputs[0]
    assert output["name"] == "output"
    assert output["extensions"] == ["input"]


def test_data_collection_input_default_state():
    trans = MockTrans()
    module = modules.module_factory.from_dict(
        trans, {"type": "data_collection_input", "label": "Input Dataset Collection"}
    )
    __assert_has_runtime_input(module, label="Input Dataset Collection", collection_type="list")


def test_data_input_collection_modified_state():
    module = __from_state(
        {
            "type": "data_collection_input",
            "label": "Cool Input Collection",
            "tool_state": json.dumps({"collection_type": "list:paired"}),
        }
    )
    __assert_has_runtime_input(module, label="Cool Input Collection", collection_type="list:paired")


def test_data_input_collection_step_modified_state():
    module = __from_step(
        type="data_collection_input",
        label="Cool Input Collection",
        tool_inputs={
            "collection_type": "list:paired",
        },
    )
    __assert_has_runtime_input(module, label="Cool Input Collection", collection_type="list:paired")


def test_data_collection_input_connections():
    module = __from_step(type="data_collection_input", tool_inputs={"collection_type": "list:paired"})
    assert len(module.get_data_inputs()) == 0
    outputs = module.get_data_outputs()
    assert len(outputs) == 1
    output = outputs[0]
    assert output["name"] == "output"
    assert output["extensions"] == ["input"]
    assert output["collection_type"] == "list:paired"


def test_parameter_input_without_bounds_is_unbounded():
    parameter, trans = __numeric_runtime_parameter("integer", None, None)
    parameter.validate(-1000, trans)
    field = parameter.to_dict(trans)
    assert (field["min"], field["max"]) == (None, None)


NUMERIC_RANGE_CASES = [
    ("integer", 1, 5, 7, "Value ('7') must fulfill (1 <= value <= 5)"),
    ("integer", 0, None, -1, "Value ('-1') must fulfill (0 <= value <= +infinity)"),
    ("integer", None, -2, -1, "Value ('-1') must fulfill (-infinity <= value <= -2)"),
    ("float", 0.5, 2.5, 3.0, "Value ('3.0') must fulfill (0.5 <= value <= 2.5)"),
]


@pytest.mark.parametrize("parameter_type,min,max,invalid_value,message", NUMERIC_RANGE_CASES)
def test_parameter_input_range_is_validated_once(parameter_type, min, max, invalid_value, message):
    parameter, trans = __numeric_runtime_parameter(parameter_type, min, max)
    assert len(parameter.validators) == 1
    with pytest.raises(ValueError) as exc_info:
        parameter.validate(invalid_value, trans)
    assert str(exc_info.value) == f"Parameter 'input': {message}"


@pytest.mark.parametrize(
    "parameter_type,min,max,expected",
    [(parameter_type, min, max, (min, max)) for parameter_type, min, max, *_ in NUMERIC_RANGE_CASES]
    + [("float", 1, 2, (1.0, 2.0))],
)
def test_parameter_input_range_reaches_run_form(parameter_type, min, max, expected):
    parameter, trans = __numeric_runtime_parameter(parameter_type, min, max)
    field = parameter.to_dict(trans)
    assert (field["min"], field["max"]) == expected


@pytest.mark.parametrize(
    "min,max,default,field_bounds",
    [(1, 5, 3, (1, 5)), (1, 5, 7, (1, 5)), (5, 1, 3, (None, None))],
)
def test_parameter_input_editor_state_with_bounds(min, max, default, field_bounds):
    # Building the editor form keeps saved state as-is, even for an out-of-range default or inverted bounds.
    module = __numeric_editor_module("integer", min, max, default=default)
    field = __editor_default_parameter(module, "integer").to_dict(module.trans)
    assert (field["min"], field["max"]) == field_bounds
    assert module.get_export_state()["default"] == default
    assert module.get_export_state()["validators"] == [{"min": min, "max": max, "negate": False, "type": "in_range"}]


@pytest.mark.parametrize("parameter_type,min,max", [("integer", 1, 5), ("integer", 0, None), ("float", None, 2.5)])
def test_parameter_input_editor_default_has_bounds(parameter_type, min, max):
    module = __numeric_editor_module(parameter_type, min, max)
    field = __editor_default_parameter(module, parameter_type).to_dict(module.trans)
    assert (field["min"], field["max"]) == (min, max)
    other_type = "float" if parameter_type == "integer" else "integer"
    other_field = __editor_default_parameter(module, other_type).to_dict(module.trans)
    assert (other_field["min"], other_field["max"]) == (None, None)


def test_parameter_input_editor_default_follows_edited_bounds():
    # Mirrors the editor's build_module: form values arrive without the previous tool state.
    trans = MockTrans()
    trans.workflow_building_mode = workflow_building_modes.ENABLED
    module = modules.module_factory.from_dict(trans, {"type": "parameter_input"}, from_tool_form=True)
    incoming = {
        "parameter_definition|parameter_type": "integer",
        "parameter_definition|optional|optional": "false",
        "parameter_definition|optional|specify_default|specify_default": "true",
        "parameter_definition|optional|specify_default|default": "3",
        "parameter_definition|min": "2",
        "parameter_definition|max": "4",
        "parameter_definition|restrictions|how": "none",
    }
    state: dict[str, Any] = {}
    errors: dict[str, Any] = {}
    populate_state(trans, module.get_inputs(), incoming, state, errors=errors, check=True)
    module.recover_state(state, from_tool_form=True)
    assert not errors
    assert module.get_export_state()["default"] == 3
    field = __editor_default_parameter(module, "integer").to_dict(trans)
    assert (field["min"], field["max"]) == (2, 4)


def test_parameter_input_inverted_bounds():
    module = __numeric_editor_module("integer", 5, 1)
    field = __editor_default_parameter(module, "integer").to_dict(module.trans)
    assert (field["min"], field["max"]) == (None, None)
    with pytest.raises(RequestParameterInvalidException, match="Workflow input 'Count' has a minimum"):
        module.get_runtime_inputs(__step())
    assert module.get_errors() == "Workflow input 'Count' has a minimum (5) greater than its maximum (1)."


def test_parameter_input_cleared_bounds_are_unbounded():
    # Both editor fields cleared still saves an in_range validator, with no ends set.
    module = __numeric_editor_module("integer", None, None)
    field = __editor_default_parameter(module, "integer").to_dict(module.trans)
    assert (field["min"], field["max"]) == (None, None)
    assert module.get_errors() is None


@pytest.mark.parametrize(
    "parameter_type,min,max,expected_bounds",
    [
        ("integer", None, None, None),
        ("integer", 0, None, {"min": 0, "max": None}),
        ("float", None, 2.5, {"min": None, "max": 2.5}),
        ("text", 1, 5, None),
    ],
)
def test_split_numeric_bounds(parameter_type, min, max, expected_bounds):
    range_validator = {"type": "in_range", "min": min, "max": max, "negate": False}
    regex_validator = {"type": "regex", "expression": ".*", "negate": False}
    bounds, validators = split_numeric_bounds(
        {"parameter_type": parameter_type, "validators": [range_validator, regex_validator]}
    )
    assert bounds == expected_bounds
    expected_validators = [range_validator, regex_validator] if parameter_type == "text" else [regex_validator]
    assert validators == expected_validators


@pytest.mark.parametrize(
    "parameter_type,range_validator",
    [
        ("integer", {"type": "in_range", "min": 1, "max": 5, "negate": True}),
        ("integer", {"type": "in_range", "min": 1, "max": 5, "exclude_min": True}),
        ("integer", {"type": "in_range", "min": 1, "max": 5, "message": "1-5 only"}),
        ("integer", {"type": "in_range", "min": 1.5, "max": 5}),
    ],
)
def test_split_numeric_bounds_keeps_ranges_bounds_cannot_express(parameter_type, range_validator):
    bounds, validators = split_numeric_bounds({"parameter_type": parameter_type, "validators": [range_validator]})
    assert bounds is None
    assert validators == [range_validator]


def test_split_numeric_bounds_separates_inverted_bounds():
    bounds, validators = split_numeric_bounds(
        {"parameter_type": "integer", "validators": [{"type": "in_range", "min": 5, "max": 1, "negate": False}]}
    )
    assert bounds == {"min": 5, "max": 1}
    assert validators == []


def test_parameter_input_ordered_bounds_have_no_errors():
    assert __numeric_editor_module("integer", 1, 5).get_errors() is None
    assert __numeric_editor_module("float", 2.5, 2.5).get_errors() is None


@pytest.mark.parametrize(
    "parameter_type,min,max,default,reason",
    [
        ("integer", 1, 5, 7, "Value ('7') must fulfill (1 <= value <= 5)"),
        ("integer", 1, 5, 0, "Value ('0') must fulfill (1 <= value <= 5)"),
        ("integer", 5, None, 3, "Value ('3') must fulfill (5 <= value <= +infinity)"),
        ("integer", None, 5, 7, "Value ('7') must fulfill (-infinity <= value <= 5)"),
        ("integer", 5, 5, 6, "Value ('6') must fulfill (5 <= value <= 5)"),
        ("float", 0.5, 2.5, 3.0, "Value ('3.0') must fulfill (0.5 <= value <= 2.5)"),
        ("float", 0.5, None, 0.25, "Value ('0.25') must fulfill (0.5 <= value <= +infinity)"),
        ("float", 0.5, 2.5, float("nan"), "Value ('nan') must fulfill (0.5 <= value <= 2.5)"),
        ("integer", 1, 5, 2.7, "an integer is required"),
        ("integer", 1, 5, True, "an integer is required"),
        ("integer", 1, 5, "7.0", "an integer is required"),
        ("integer", 1, 5, "not-a-number", "an integer is required"),
        ("integer", 1, 5, "${param}", "an integer is required"),
        ("integer", 1, 5, [1, 2], "an integer is required"),
        ("integer", None, None, 2.7, "an integer is required"),
        ("float", 0.5, 2.5, False, "a float is required"),
        ("float", 0.5, 2.5, "not-a-number", "a float is required"),
    ],
)
def test_parameter_input_invalid_default_error(parameter_type, min, max, default, reason):
    module = __numeric_editor_module(parameter_type, min, max, default=default)
    assert module.get_errors() == f"Workflow input 'Count' has an invalid default value ({default}): {reason}."


@pytest.mark.parametrize(
    "parameter_type,min,max,default,reason",
    [
        ("integer", 1, 5, [2, 7], "Value ('7') must fulfill (1 <= value <= 5)"),
        ("integer", 1, 5, ["2", "7"], "Value ('7') must fulfill (1 <= value <= 5)"),
        ("integer", 1, 5, [2, 4.5], "an integer is required"),
        ("integer", 1, 5, ["2", "not-a-number"], "an integer is required"),
        ("integer", 1, 5, "2,4", "an integer is required"),
        ("float", 0.5, 2.5, ["1.0", "3.0"], "Value ('3.0') must fulfill (0.5 <= value <= 2.5)"),
    ],
)
def test_parameter_input_invalid_multiple_default_error(parameter_type, min, max, default, reason):
    module = __numeric_editor_module(parameter_type, min, max, multiple=True, default=default)
    assert module.get_errors() == f"Workflow input 'Count' has an invalid default value ({default}): {reason}."


@pytest.mark.parametrize(
    "parameter_type,min,max,tool_inputs",
    [
        ("integer", 1, 5, {"default": 3}),
        ("integer", 0, 5, {"default": 0}),
        ("integer", 5, 5, {"default": 5}),
        ("integer", 1, 5, {"default": "3"}),
        ("integer", 1, 5, {"default": 3.0}),
        ("integer", 1, 5, {"default": ""}),
        ("integer", 1, 5, {"default": None}),
        ("integer", 1, 5, {}),
        ("float", 0.0, 2.5, {"default": 0.0}),
        ("float", 0.5, 2.5, {"default": 1}),
        ("integer", 1, 5, {"multiple": True, "default": [1, 5]}),
        ("integer", 1, 5, {"multiple": True, "default": ["1", "5"]}),
        ("float", 0.5, 2.5, {"multiple": True, "default": ["0.5", 2.5]}),
    ],
)
def test_parameter_input_valid_or_absent_default_has_no_errors(parameter_type, min, max, tool_inputs):
    assert __numeric_editor_module(parameter_type, min, max, **tool_inputs).get_errors() is None


@pytest.mark.parametrize(
    "parameter_type,default",
    [("integer", 2.7), ("integer", True), ("float", True), ("integer", "7.0"), ("integer", "not-a-number")],
)
def test_parameter_input_invalid_default_is_kept_as_saved(parameter_type, default):
    module = __numeric_editor_module(parameter_type, 1, 5, default=default)
    exported_default = module.get_export_state()["default"]
    assert (type(exported_default), exported_default) == (type(default), default)


def test_parameter_input_inverted_bounds_error_precedes_invalid_default():
    for default in (3, 7):
        module = __numeric_editor_module("integer", 5, 1, default=default)
        assert module.get_errors() == "Workflow input 'Count' has a minimum (5) greater than its maximum (1)."


@pytest.mark.parametrize(
    "parameter_type,min,max,default,warning",
    [
        ("integer", 1, 5, 9, None),
        ("integer", 1, 5, [2, 9], None),
        ("integer", 1, 5, 3, None),
        ("integer", 1, 5, 2.7, "Workflow input 'Count' has an invalid default value (2.7): an integer is required."),
        ("integer", 5, 1, 3, "Workflow input 'Count' has a minimum (5) greater than its maximum (1)."),
    ],
)
def test_parameter_input_run_form_warning_leaves_range_to_number_field(parameter_type, min, max, default, warning):
    multiple = isinstance(default, list)
    module = __numeric_editor_module(parameter_type, min, max, multiple=multiple, default=default)
    assert module.get_run_form_warning() == warning


def test_parameter_input_unlabeled_invalid_default_error():
    step = __step(
        type="parameter_input",
        label=None,
        tool_inputs=__numeric_tool_inputs("integer", 1, 5, default=7),
    )
    module = modules.module_factory.from_workflow_step(MockTrans(), step)
    assert (
        module.get_errors()
        == "A workflow input has an invalid default value (7): Value ('7') must fulfill (1 <= value <= 5)."
    )


@pytest.mark.parametrize("form_value,negate", [("true", True), ("false", False)])
def test_text_input_regex_validator_negate_from_tool_form(form_value, negate):
    trans = MockTrans()
    trans.workflow_building_mode = workflow_building_modes.ENABLED
    module = modules.module_factory.from_dict(trans, {"type": "parameter_input"}, from_tool_form=True)
    incoming = {
        "parameter_definition|parameter_type": "text",
        "parameter_definition|optional|optional": "false",
        "parameter_definition|validators_0|regex_match": "cow",
        "parameter_definition|validators_0|regex_doc": "no cows",
        "parameter_definition|validators_0|regex_negate": form_value,
    }
    module_state = {}
    errors = {}
    populate_state(trans, module.get_inputs(), incoming, module_state, errors=errors, check=True)
    assert not errors
    module.recover_state(module_state, from_tool_form=True)
    step = model.WorkflowStep()
    module.save_to_step(step)
    assert step.tool_inputs["validators"] == [
        {"type": "regex", "expression": "cow", "negate": negate, "message": "no cows"}
    ]


def test_cannot_create_tool_modules_for_missing_tools():
    trans = MockTrans()
    module = modules.module_factory.from_dict(trans, {"type": "tool", "tool_id": "cat1"})
    assert not module.tool


def test_view_only_tool_module_cannot_execute():
    trans = MockTrans()
    trans.app.toolbox.tools["cat1"] = __mock_tool(id="cat1", version="1.0")
    step = __step(type="tool", tool_id="cat1", tool_version="1.0", config=None)
    module = modules.module_factory.from_workflow_step(trans, step, view_only=True)
    assert module.tool
    with pytest.raises(InternalServerError):
        module.execute(trans, mock.Mock(), mock.Mock())


HIDDEN_PARAMETERS = [
    pytest.param(
        HiddenDataToolParameter, '<param name="hidden" type="hidden_data" optional="true"/>', id="hidden_data"
    ),
    pytest.param(HiddenToolParameter, '<param name="hidden" type="hidden" value="1"/>', id="hidden"),
]


@pytest.mark.parametrize("parameter_class, xml", HIDDEN_PARAMETERS)
def test_tool_step_with_runtime_value_for_hidden_parameter_loads(parameter_class, xml):
    # Old workflows, e.g. with cufflinks steps, stored runtime values for hidden parameters.
    trans = MockTrans()
    tool = __mock_tool(id="cufflinks", version="1.0")
    tool.inputs = {
        "hidden": parameter_class(None, XML(xml)),
        "title": TextToolParameter(None, XML('<param name="title" type="text" value=""/>')),
    }
    trans.app.toolbox.tools["cufflinks"] = tool
    step = __step(
        type="tool",
        tool_id="cufflinks",
        tool_version="1.0",
        config=None,
        tool_inputs={"hidden": {"__class__": "RuntimeValue"}, "title": "kept"},
    )

    module = modules.module_factory.from_workflow_step(trans, step, view_only=True)

    # The hidden parameter is left out, so check_and_update_state fills in its default.
    assert module.state.inputs == {"title": "kept"}


@pytest.mark.parametrize("parameter_class, xml", HIDDEN_PARAMETERS)
def test_runtime_value_for_hidden_parameter_is_an_error_for_job_parameters(parameter_class, xml):
    inputs = {"hidden": parameter_class(None, XML(xml))}
    with pytest.raises(ParameterValueError, match="Runtime Parameter not valid"):
        params_from_strings(inputs, {"hidden": '{"__class__": "RuntimeValue"}'}, None)


def test_tool_version_latest_resolves_toolshed_guid():
    # Toolshed GUIDs embed the version as the last segment. When tool_version="latest"
    # is requested (as the WF editor does on insert), from_dict should strip the version
    # from the GUID and resolve to the latest installed version via the versionless key.
    trans = MockTrans()
    old_guid = "toolshed.g2.bx.psu.edu/repos/devteam/fastqc/fastqc/0.68+galaxy1"
    versionless_guid = "toolshed.g2.bx.psu.edu/repos/devteam/fastqc/fastqc"
    latest_tool = __mock_tool(
        id="toolshed.g2.bx.psu.edu/repos/devteam/fastqc/fastqc/0.74+galaxy1", version="0.74+galaxy1"
    )
    trans.app.toolbox.tools[versionless_guid] = latest_tool
    module = modules.module_factory.from_dict(trans, {"type": "tool", "content_id": old_guid, "tool_version": "latest"})
    assert module.tool is not None
    assert module.tool.version == "0.74+galaxy1"


def test_tool_version_latest_resolves_builtin_tool():
    # Built-in tool IDs have no version segment; remove_version_from_guid returns None
    # so the ID is unchanged. tool_version="latest" should still resolve correctly.
    trans = MockTrans()
    latest_tool = __mock_tool(id="cat1", version="2.0")
    trans.app.toolbox.tools["cat1"] = latest_tool
    module = modules.module_factory.from_dict(trans, {"type": "tool", "content_id": "cat1", "tool_version": "latest"})
    assert module.tool is not None
    assert module.tool.version == "2.0"


def test_updated_tool_version():
    trans = MockTrans()
    mock_tool = __mock_tool(id="cat1", version="0.9")
    trans.app.toolbox.tools["cat1"] = mock_tool
    module = __from_step(
        trans=trans,
        type="tool",
        tool_id="cat1",
        tool_version="0.7",
        config=None,
    )
    # Make sure there is a warnin with tool id, old version,
    # and new version.
    for val in "cat1", "0.7", "0.9":
        assert val in module.version_changes[0]


def test_tool_version_same():
    trans = MockTrans()
    mock_tool = __mock_tool(id="cat1", version="1.0")
    trans.app.toolbox.tools["cat1"] = mock_tool
    module = __from_step(
        trans=trans,
        type="tool",
        tool_id="cat1",
        tool_version="1.0",
        config=None,
    )
    assert not module.version_changes


TEST_WORKFLOW_YAML = """
steps:
  - type: "data_input"
    label: "input1"
  - type: "data_collection_input"
    label: "input2"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      input1:
        connections:
        - "@output_step": 0
          output_name: "output"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      input1:
        connections:
        - "@output_step": 0
          output_name: "output"
    workflow_outputs:
    -   output_name: "out_file1"
        label: "out1"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      input1:
        connections:
        - "@output_step": 2
          output_name: "out_file1"
    workflow_outputs:
    -   output_name: "out_file1"
"""

COLLECTION_TYPE_WORKFLOW_YAML = """
steps:
  - type: "data_collection_input"
    label: "input1"
    collection_type: "list:list"
  - type: "tool"
    tool_id: "cat1"
    inputs:
      input1:
        connections:
        - "@output_step": 0
          output_name: "output"
"""


def test_subworkflow_new_inputs():
    subworkflow_module = __new_subworkflow_module()
    inputs = subworkflow_module.get_data_inputs()
    assert len(inputs) == 2, len(inputs)
    input1, input2 = inputs
    assert input1["input_type"] == "dataset"
    assert input1["name"] == "input1"
    assert input2["input_type"] == "dataset_collection"
    assert input2["name"] == "input2", input2["name"]


def test_subworkflow_new_inputs_collection_type():
    subworkflow_module = __new_subworkflow_module(COLLECTION_TYPE_WORKFLOW_YAML)
    inputs = subworkflow_module.get_data_inputs()
    assert inputs[0]["collection_type"] == "list:list"


MULTIPLE_PARAMETER_WORKFLOW_YAML = """
steps:
  - type: "parameter_input"
    label: "single"
    tool_inputs: {"parameter_type": "integer", "optional": false}
  - type: "parameter_input"
    label: "multiple"
    tool_inputs: {"parameter_type": "integer", "optional": false, "multiple": true}
  - type: "parameter_input"
    label: "multiple_text"
    tool_inputs: {"parameter_type": "text", "optional": false, "multiple": true}
"""


def test_subworkflow_new_inputs_parameter_multiple():
    subworkflow_module = __new_subworkflow_module(MULTIPLE_PARAMETER_WORKFLOW_YAML)
    inputs = {i["name"]: i for i in subworkflow_module.get_all_inputs()}
    assert inputs["single"]["multiple"] is False
    assert inputs["multiple"]["multiple"] is True
    assert inputs["multiple_text"]["multiple"] is True


def test_parameter_input_multiple_integer_list_default_round_trip():
    module, errors = __populate_parameter_from_tool_form(multiple=True, default=[1, 2])
    assert not errors, errors
    step = model.WorkflowStep()
    module.save_to_step(step)
    reloaded = modules.module_factory.from_workflow_step(MockTrans(), step)
    assert reloaded.get_export_state()["default"] == [1, 2]
    assert reloaded.get_runtime_inputs(mock.MagicMock())["input"].get_initial_value(None, {}) == [1, 2]


def test_parameter_input_multiple_text_list_default():
    module, errors = __populate_parameter_from_tool_form(multiple=True, default=["a,b", "c"], parameter_type="text")
    assert not errors, errors
    default_fields = [
        field
        for field in __form_fields(module.get_config_form()["inputs"])
        if field.get("label") == "Default Value" and field["type"] == "text"
    ]
    assert all(field["multiple"] for field in default_fields)
    assert ["a,b", "c"] in [field["value"] for field in default_fields]
    step = model.WorkflowStep()
    module.save_to_step(step)
    reloaded = modules.module_factory.from_workflow_step(MockTrans(), step)
    assert reloaded.get_runtime_inputs(mock.MagicMock())["input"].get_initial_value(None, {}) == ["a,b", "c"]


@pytest.mark.parametrize("default", ["1,2", "1\n2", ["1,2"]])
def test_parameter_input_multiple_integer_rejects_separated_string(default):
    _, errors = __populate_parameter_from_tool_form(multiple=True, default=default)
    assert "an integer is required" in str(errors["parameter_definition|optional|specify_default|default"])


def test_parameter_input_multiple_integer_cleared_default():
    _, errors = __populate_parameter_from_tool_form(multiple=True, default=None)
    assert "an integer or workflow parameter is required" in str(
        errors["parameter_definition|optional|specify_default|default"]
    )


def test_parameter_input_list_default_after_disabling_multiple():
    _, errors = __populate_parameter_from_tool_form(multiple=False, default=[1, 2])
    assert "an integer or workflow parameter is required" in str(
        errors["parameter_definition|optional|specify_default|default"]
    )
    step = model.WorkflowStep()
    step.type = "parameter_input"
    step.tool_inputs = {"parameter_type": "integer", "optional": False, "multiple": False, "default": [1, 2]}
    module = modules.module_factory.from_workflow_step(MockTrans(), step)
    with pytest.raises(ParameterValueError, match="the attribute 'value' must be an integer"):
        module.get_runtime_inputs(mock.MagicMock())


@pytest.mark.parametrize(
    "tool_inputs,expected_value",
    [
        ({"optional": False}, None),
        ({"optional": True}, None),
        ({"optional": False, "multiple": True}, None),
        ({"optional": False, "default": "unstranded"}, "unstranded"),
    ],
)
def test_parameter_input_restricted_text_selects_only_its_default(tool_inputs, expected_value):
    trans = MockTrans()
    trans.workflow_building_mode = workflow_building_modes.USE_HISTORY
    module = __from_step(
        trans=trans,
        type="parameter_input",
        label="Strandedness",
        tool_inputs={
            "parameter_type": "text",
            "restrictions": ["stranded - forward", "stranded - reverse", "unstranded"],
            **tool_inputs,
        },
    )
    field = module.get_runtime_inputs(module.test_step)["input"].to_dict(trans)
    assert field["type"] == "select"
    assert field["value"] == expected_value
    assert field["default_to_first_option"] is False


def test_parameter_input_text_list_default_after_disabling_multiple():
    _, errors = __populate_parameter_from_tool_form(multiple=False, default=["a", "b"], parameter_type="text")
    assert "a single value is required" in str(errors["parameter_definition|optional|specify_default|default"])


def test_subworkflow_new_outputs():
    subworkflow_module = __new_subworkflow_module()
    outputs = subworkflow_module.get_data_outputs()
    assert len(outputs) == 2, len(outputs)
    output1, output2 = outputs
    assert output1["name"] == "out1"
    assert output1["extensions"] == ["input"]
    assert output2["name"] == "4:out_file1", output2["name"]


@pytest.fixture
def uuid_object_store(monkeypatch):
    # to_cwl resolves file names through the global Dataset.object_store. Pin one that works for
    # unflushed datasets (no id) instead of inheriting whatever an earlier test on this worker set.
    with ObjectStoreConfig(store_by="uuid") as (_, object_store):
        monkeypatch.setattr(model.Dataset, "object_store", object_store)
        yield


@pytest.mark.usefixtures("uuid_object_store")
def test_to_cwl():
    hda = model.HistoryDatasetAssociation(create_dataset=True, flush=False)
    hda.dataset.state = model.Dataset.states.OK
    hdas = [hda]
    hda_references = []
    result = modules.to_cwl(hdas, hda_references, model.WorkflowStep())
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["class"] == "File"
    assert hda_references == hdas


def test_to_cwl_purged_dataset():
    hda = model.HistoryDatasetAssociation(create_dataset=True, flush=False)
    hda.id = 1
    hda.dataset.state = model.Dataset.states.OK
    hda.dataset.purged = True
    step = model.WorkflowStep()
    step.id = 1
    with pytest.raises(modules.FailWorkflowEvaluation):
        modules.to_cwl(hda, [], step)


@pytest.mark.usefixtures("uuid_object_store")
def test_to_cwl_nested_collection():
    hda = model.HistoryDatasetAssociation(name="reads.fq", create_dataset=True, flush=False)
    hda.dataset.state = model.Dataset.states.OK
    dc_inner = model.DatasetCollection(collection_type="list")
    model.DatasetCollectionElement(collection=dc_inner, element_identifier="inner", element=hda)
    dc_outer = model.DatasetCollection(collection_type="list:list")
    model.DatasetCollectionElement(collection=dc_outer, element_identifier="outer", element=dc_inner)
    hdca = model.HistoryDatasetCollectionAssociation(name="the collection", collection=dc_outer)
    result = modules.to_cwl(hdca, [], model.WorkflowStep())
    assert result["outer"][0]["class"] == "File"
    assert result["outer"][0]["basename"] == "reads.fq"
    assert result["outer"][0]["element_identifier"] == "inner"


@pytest.mark.usefixtures("uuid_object_store")
def test_to_cwl_dataset_collection_element():
    hda = model.HistoryDatasetAssociation(name="reads.fq", create_dataset=True, flush=False)
    hda.dataset.state = model.Dataset.states.OK
    dc_inner = model.DatasetCollection(collection_type="list")
    model.DatasetCollectionElement(collection=dc_inner, element_identifier="inner", element=hda)
    dc_outer = model.DatasetCollection(collection_type="list:list")
    dce_outer = model.DatasetCollectionElement(collection=dc_outer, element_identifier="outer", element=dc_inner)
    result = modules.to_cwl(dce_outer, [], model.WorkflowStep())
    assert result[0]["class"] == "File"
    assert result[0]["basename"] == "reads.fq"
    assert result[0]["element_identifier"] == "inner"


@pytest.mark.usefixtures("uuid_object_store")
def test_to_cwl_record_collection():
    dc = model.DatasetCollection(collection_type="paired")
    for identifier, name in (("forward", "r1.fq"), ("reverse", "r2.fq")):
        hda = model.HistoryDatasetAssociation(name=name, create_dataset=True, flush=False)
        hda.dataset.state = model.Dataset.states.OK
        model.DatasetCollectionElement(collection=dc, element_identifier=identifier, element=hda)
    hdca = model.HistoryDatasetCollectionAssociation(name="the pair", collection=dc)
    result = modules.to_cwl(hdca, [], model.WorkflowStep())
    assert {k: (v["basename"], v["element_identifier"]) for k, v in result.items()} == {
        "forward": ("r1.fq", "forward"),
        "reverse": ("r2.fq", "reverse"),
    }


def _workflow_step():
    step = model.WorkflowStep()
    step.id = 1
    return step


def test_to_cwl_expression_json(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", '"abs(c3)>0.5"')
    assert modules.to_cwl(hda, [], _workflow_step()) == "abs(c3)>0.5"


def test_to_cwl_expression_json_empty_file_recently_updated_delays(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", "")
    with pytest.raises(modules.DelayedWorkflowEvaluation) as exc_info:
        modules.to_cwl(hda, [], _workflow_step())
    assert "could not be read" in exc_info.value.why


def test_to_cwl_expression_json_malformed_fails_after_grace_period(tmp_path):
    hda = expression_json_hda(
        tmp_path / "expression.json",
        "{not json",
        seconds_since_updated=modules.EXPRESSION_JSON_GRACE_PERIOD_SECONDS + 1,
    )
    step = _workflow_step()
    with pytest.raises(modules.FailWorkflowEvaluation) as exc_info:
        modules.to_cwl(hda, [], step)
    why = exc_info.value.why
    assert why.reason == FailureReason.unexpected_failure
    assert why.workflow_step_id == step.id
    assert "dataset 1" in why.details


def test_to_cwl_expression_json_missing_file_fails_after_grace_period(tmp_path):
    hda = expression_json_hda(
        tmp_path / "expression.json", None, seconds_since_updated=modules.EXPRESSION_JSON_GRACE_PERIOD_SECONDS + 1
    )
    with pytest.raises(modules.FailWorkflowEvaluation) as exc_info:
        modules.to_cwl(hda, [], _workflow_step())
    why = exc_info.value.why
    assert why.reason == FailureReason.unexpected_failure
    # Invocation details must not expose the dataset path.
    assert str(tmp_path) not in why.details


def test_read_expression_json_without_update_time_fails_immediately(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", "")
    hda.update_time = None
    with pytest.raises(modules.FailWorkflowEvaluation) as exc_info:
        modules.read_expression_json(hda, _workflow_step())
    assert exc_info.value.why.reason == FailureReason.unexpected_failure


def test_read_expression_json_does_not_swallow_other_os_errors(tmp_path):
    a_directory = tmp_path / "expression.json"
    a_directory.mkdir()
    hda = expression_json_hda(a_directory, None)
    with pytest.raises(IsADirectoryError):
        modules.read_expression_json(hda, _workflow_step())


def test_read_expression_json_without_step_reraises_read_error(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", "")
    with pytest.raises(json.JSONDecodeError):
        modules.read_expression_json(hda)


def test_replace_expression_json_dataset(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", "0.5")
    assert modules.replace_expression_json_dataset(hda, _workflow_step()) == 0.5


def test_replace_expression_json_dataset_collection_element(tmp_path):
    hda = expression_json_hda(tmp_path / "expression.json", "true")
    collection = model.DatasetCollection(collection_type="list")
    element = model.DatasetCollectionElement(collection=collection, element_identifier="true", element=hda)
    assert modules.replace_expression_json_dataset(element, _workflow_step()) is True


def test_replace_expression_json_dataset_leaves_other_replacements_unchanged():
    hda = model.HistoryDatasetAssociation(extension="txt", create_dataset=True, flush=False)
    assert modules.replace_expression_json_dataset(hda, _workflow_step()) is hda
    assert modules.replace_expression_json_dataset("a string", _workflow_step()) == "a string"


class MapOverTestCase(NamedTuple):
    data_input: str
    step_input_def: str | list[str]
    step_output_def: str
    expected_collection_type: str | None
    steps: dict[int, Any]


def _construct_steps_for_map_over() -> list[MapOverTestCase]:
    test_case = MapOverTestCase
    # these are the cartesian product of
    # data_input = ['dataset', 'list', 'list:pair', 'list:list']
    # step_input_definition = ['dataset', 'dataset_multiple', 'list', ['list', 'pair']]
    # step_output_definition = ['dataset', 'list', 'list:list']
    # list(itertools.product(data_input, step_input_definition, step_output_definition, [None])),
    # with the last item filled in manually
    test_case_args: list[tuple[str, str | list[str], str, str | None]] = [
        ("dataset", "dataset", "dataset", None),
        ("dataset", "dataset", "list", "list"),
        ("dataset", "dataset", "list:list", "list:list"),
        ("dataset", "dataset_multiple", "dataset", None),
        ("dataset", "dataset_multiple", "list", "list"),
        ("dataset", "dataset_multiple", "list:list", "list:list"),
        # Can't feed a dataset into a list or pair input
        # ('dataset', 'list', 'dataset', None),
        # ('dataset', 'list', 'list', None),
        # ('dataset', 'list', 'list:list', None),
        # ('dataset', ['list', 'pair'], 'dataset', None),
        # ('dataset', ['list', 'pair'], 'list', None),
        # ('dataset', ['list', 'pair'], 'list:list', None),
        ("list", "dataset", "dataset", "list"),
        ("list", "dataset", "list", "list:list"),
        ("list", "dataset", "list:list", "list:list:list"),
        ("list", "dataset_multiple", "dataset", None),
        ("list", "dataset_multiple", "list", "list"),
        ("list", "dataset_multiple", "list:list", "list:list"),
        ("list", "list", "dataset", None),
        ("list", "list", "list", "list"),
        ("list", "list", "list:list", "list:list"),
        ("list", ["list", "pair"], "dataset", None),
        ("list", ["list", "pair"], "list", "list"),
        ("list", ["list", "pair"], "list:list", "list:list"),
        ("list:pair", "dataset", "dataset", "list:pair"),
        ("list:pair", "dataset", "list", "list:pair:list"),
        ("list:pair", "dataset", "list:list", "list:pair:list:list"),
        # Pair into multiple="True" is not allowed
        # ('list:pair', 'dataset_multiple', 'dataset', None),
        # ('list:pair', 'dataset_multiple', 'list', None),
        # ('list:pair', 'dataset_multiple', 'list:list', None),
        # list:pair into list is not allowed
        # ('list:pair', 'list', 'dataset', None),
        # ('list:pair', 'list', 'list', None),
        # ('list:pair', 'list', 'list:list', None),
        ("list:pair", ["list", "pair"], "dataset", "list"),
        ("list:pair", ["list", "pair"], "list", "list:list"),
        ("list:pair", ["list", "pair"], "list:list", "list:list:list"),
        ("list:list", "dataset", "dataset", "list:list"),
        ("list:list", "dataset", "list", "list:list:list"),
        ("list:list", "dataset", "list:list", "list:list:list:list"),
        ("list:list", "dataset_multiple", "dataset", "list"),
        ("list:list", "dataset_multiple", "list", "list:list"),
        ("list:list", "dataset_multiple", "list:list", "list:list:list"),
        ("list:list", "list", "dataset", "list"),
        ("list:list", "list", "list", "list:list"),
        ("list:list", "list", "list:list", "list:list:list"),
        ("list:list", ["list", "pair"], "dataset", "list"),
        ("list:list", ["list", "pair"], "list", "list:list"),
        ("list:list", ["list", "pair"], "list:list", "list:list:list"),
    ]
    test_cases = []
    for data_input, step_input_def, step_output_def, expected_collection_type in test_case_args:
        steps: dict[int, dict[str, Any]] = {
            0: _input_step(collection_type=data_input),
            1: _output_step(step_input_def=step_input_def, step_output_def=step_output_def),
        }
        test_cases.append(
            test_case(
                data_input=data_input,
                step_input_def=step_input_def,
                step_output_def=step_output_def,
                expected_collection_type=expected_collection_type,
                steps=steps,
            )
        )
    return test_cases


def _input_step(collection_type) -> dict[str, Any]:
    output: dict[str, Any] = {"name": "output", "extensions": ["input_collection"]}
    if collection_type != "dataset":
        output["collection"] = True
        output["collection_type"] = collection_type
    step_type = "data_colletion_input" if collection_type == "dataset" else "data_input"
    return {
        "id": 0,
        "type": step_type,
        "inputs": [],
        "outputs": [output],
        "workflow_outputs": [],
        "input_connections": {},
    }


def _output_step(step_input_def, step_output_def) -> dict[str, Any]:
    multiple = False
    if step_input_def in ["dataset", "dataset_multiple"]:
        input_type = "dataset"
        collection_types = None
        if step_input_def == "dataset_multiple":
            multiple = True
    else:
        input_type = "dataset_collection"
        collection_types = step_input_def if isinstance(step_input_def, list) else [step_input_def]
    output: dict[str, Any] = {"name": "output", "extensions": ["data"]}
    if step_output_def != "dataset":
        output["collection"] = True
        output["collection_type"] = step_output_def
    input_connection_input: Any = [{"id": 0, "output_name": "output", "input_type": input_type}]
    if step_input_def == "dataset":
        # For whatever reason multiple = False inputs are not wrapped in a list.
        input_connection_input = input_connection_input[0]
    return {
        "id": 1,
        "type": "tool",
        "inputs": [
            {
                "name": "input",
                "multiple": multiple,
                "input_type": input_type,
                "collection_types": collection_types,
                "extensions": ["data"],
            }
        ],
        "input_connections": {"input": input_connection_input},
        "outputs": [output],
        "workflow_outputs": [{"output_name": "output"}],
    }


@pytest.mark.parametrize("test_case", _construct_steps_for_map_over())
def test_subworkflow_map_over_type(test_case):
    trans = MockTrans()
    new_steps = WorkflowContentsManager(app=trans.app, trs_proxy=trans.app.trs_proxy)._resolve_collection_type(
        test_case.steps
    )
    assert (
        new_steps[1]["outputs"][0].get("collection_type") == test_case.expected_collection_type
    ), "Expected collection_type '{}' for a '{}' input module, a '{}' input and a '{}' output, got collection_type '{}' instead".format(
        test_case.expected_collection_type,
        test_case.data_input,
        test_case.step_input_def,
        test_case.step_output_def,
        new_steps[1]["outputs"][0].get("collection_type"),
    )


def __populate_parameter_from_tool_form(multiple, default, parameter_type="integer"):
    trans = MockTrans()
    trans.workflow_building_mode = workflow_building_modes.ENABLED
    module = modules.module_factory.from_dict(trans, {"type": "parameter_input"}, from_tool_form=True)
    errors: dict[str, Any] = {}
    incoming = {
        "parameter_definition|parameter_type": parameter_type,
        "parameter_definition|multiple": multiple,
        "parameter_definition|optional|optional": "false",
        "parameter_definition|optional|specify_default|specify_default": True,
        "parameter_definition|optional|specify_default|default": default,
    }
    module.populate_state_from_tool_form(incoming, errors)
    return module, errors


def __form_fields(inputs):
    for field in inputs:
        yield field
        for case in field.get("cases", []):
            yield from __form_fields(case["inputs"])
        yield from __form_fields(field.get("inputs", []))


def __new_subworkflow_module(workflow=TEST_WORKFLOW_YAML):
    trans = MockTrans()
    mock_tool = __mock_tool(id="cat1", version="1.0")
    trans.app.toolbox.tools["cat1"] = mock_tool
    workflow = yaml_to_model(workflow)
    stored_workflow = trans.save_workflow(workflow)
    workflow_id = trans.app.security.encode_id(stored_workflow.id)
    subworkflow_module = modules.module_factory.from_dict(trans, {"type": "subworkflow", "content_id": workflow_id})
    return subworkflow_module


def __assert_has_runtime_input(module, label=None, collection_type=None):
    test_step = getattr(module, "test_step", None)
    if test_step is None:
        test_step = mock.MagicMock()
    inputs = module.get_runtime_inputs(test_step)
    assert len(inputs) == 1
    assert "input" in inputs
    input_param = inputs["input"]
    if label is not None:
        assert input_param.get_label() == label, input_param.get_label()
    if collection_type is not None:
        assert input_param.collection_types == [collection_type]
    return input_param


def __from_state(state):
    trans = MockTrans()
    module = modules.module_factory.from_dict(trans, state)
    return module


def __from_step(**kwds):
    if "trans" in kwds:
        trans = kwds["trans"]
        del kwds["trans"]
    else:
        trans = MockTrans()
    step = __step(**kwds)
    injector = modules.WorkflowModuleInjector(trans)
    injector.inject(step, exact_tools=False)
    injector.compute_runtime_state(step)
    module = step.module
    module.test_step = step
    return module


def __numeric_tool_inputs(parameter_type, min, max, **tool_inputs):
    return {
        "parameter_type": parameter_type,
        "optional": False,
        "validators": [{"type": "in_range", "min": min, "max": max, "negate": False}],
        **tool_inputs,
    }


def __numeric_runtime_parameter(parameter_type, min, max):
    trans = MockTrans()
    trans.workflow_building_mode = workflow_building_modes.DISABLED
    module = __from_step(
        trans=trans,
        type="parameter_input",
        label="Count",
        tool_inputs=__numeric_tool_inputs(parameter_type, min, max),
    )
    return module.get_runtime_inputs(module.test_step)["input"], trans


def __numeric_editor_module(parameter_type, min, max, **tool_inputs):
    step = __step(
        type="parameter_input",
        label="Count",
        tool_inputs=__numeric_tool_inputs(parameter_type, min, max, **tool_inputs),
    )
    return modules.module_factory.from_workflow_step(MockTrans(), step)


def __editor_default_parameter(module, parameter_type):
    type_case = __case(module.get_inputs()["parameter_definition"], parameter_type)
    specify_default = __case(type_case.inputs["optional"], "true").inputs["default"]
    return __case(specify_default, "true").inputs["default"]


def __case(conditional, value):
    return next(case for case in conditional.cases if case.value == value)


def __step(**kwds):
    step = model.WorkflowStep()
    for key, value in kwds.items():
        setattr(step, key, value)
    return step


def __mock_tool(
    id="cat1",
    version="1.0",
):
    # For now ignoring inputs, params_from_strings, and
    # check_and_update_param_values since only have unit tests for version
    # handling - but need to write tests for all of this longer term.
    tool = bunch.Bunch(
        id=id,
        version=version,
        name=id,
        inputs={},
        outputs={
            "out_file1": mock.Mock(
                collection=None,
                format="input",
                format_source=None,
                change_format=[],
                filters=[],
                label=None,
                output_type="data",
                spec=ToolOutput,
            )
        },
        params_from_strings=mock.Mock(),
        check_and_update_param_values=mock.Mock(),
        to_json=_to_json,
    )

    return tool


def _to_json(*args, **kwargs):
    return "{}"


# _mapped_inputs_from_collection_info: reduce a MatchingCollections to
# source-neutral per-input map-over descriptors. Workflow path is always
# linked=True.


def test_mapped_inputs_from_collection_info_none_or_empty():
    assert modules._mapped_inputs_from_collection_info(None) == {}
    assert modules._mapped_inputs_from_collection_info(bunch.Bunch(collections={})) == {}


def test_mapped_inputs_from_collection_info_hdca_no_subcollection():
    collection_info = bunch.Bunch(collections={"a": bunch.Bunch(id=7)}, subcollection_types={})

    mapped = modules._mapped_inputs_from_collection_info(collection_info)

    assert set(mapped) == {"a"}
    descriptor = mapped["a"]
    assert descriptor.src == "hdca"
    assert descriptor.id == 7
    assert descriptor.map_over_type is None
    assert descriptor.linked is True


def test_mapped_inputs_from_collection_info_subcollection_map_over_type():
    collection_info = bunch.Bunch(
        collections={"a": bunch.Bunch(id=7)},
        subcollection_types={"a": bunch.Bunch(collection_type="paired")},
    )

    mapped = modules._mapped_inputs_from_collection_info(collection_info)

    assert mapped["a"].map_over_type == "paired"


def test_mapped_inputs_from_collection_info_dce_src():
    dce = mock.MagicMock(spec=model.DatasetCollectionElement)
    dce.id = 9
    collection_info = bunch.Bunch(collections={"a": dce}, subcollection_types={})

    mapped = modules._mapped_inputs_from_collection_info(collection_info)

    assert mapped["a"].src == "dce"
    assert mapped["a"].id == 9


# _capture_workflow_tool_request_state outcome taxonomy: the function
# returns (template, combinations, tool_request). Skipped steps and
# unexpected capture-code defects return (None, None, None) — no
# ToolRequest minted. Real meta-model rejections after the converter has
# produced a structural payload mint a ToolRequest with
# request_state == "validation_failed". trans/step are unused here;
# collection_info=None -> no mapped inputs; resolve raises before any
# downstream is reached.


class _CaptureFakeTool:
    id = "test_tool"
    profile = "21.09"
    parameters: list = []


def _capture(resolve):
    # history=None means the mint path is unreachable in these unit cases;
    # every exercised branch returns before touching it.
    return modules._capture_workflow_tool_request_state(None, _CaptureFakeTool(), None, None, None, resolve, [])


def test_capture_skipped_conditional_step_returns_none():
    """A falsy `when` raises SkipWorkflowStepEvaluation: nothing to capture."""

    def resolve(iteration_elements):
        raise modules.SkipWorkflowStepEvaluation

    assert _capture(resolve) == (None, None, None)


def test_capture_converter_guard_returns_none_quietly():
    """Converter raised before request_internal was built: no ToolRequest, quiet."""

    def resolve(iteration_elements):
        raise modules.RequestInternalToWorkflowStateError("cross-product")

    with mock.patch.object(modules, "log") as log:
        assert _capture(resolve) == (None, None, None)

    log.debug.assert_called_once()
    log.warning.assert_not_called()


def test_capture_invalid_state_returns_none_quietly():
    """Meta-model rejection at resolve-time: no payload to record, quiet."""

    def resolve(iteration_elements):
        raise modules.exceptions.RequestParameterInvalidException("bad state")

    with mock.patch.object(modules, "log") as log:
        assert _capture(resolve) == (None, None, None)

    log.debug.assert_called_once()
    log.warning.assert_not_called()


def test_capture_unexpected_error_returns_none_loudly():
    """Capture-code defect: drop the partial payload, surface at warning."""

    def resolve(iteration_elements):
        raise RuntimeError("capture bug")

    with mock.patch.object(modules, "log") as log:
        assert _capture(resolve) == (None, None, None)

    log.warning.assert_called_once()


class _PersistableFakeTool(_CaptureFakeTool):
    version = "1.0"
    dynamic_tool = None
    tool_source = bunch.Bunch(to_string=lambda: "<tool/>")


def _capture_tool_step(tool_id, mapped_paths, template_inputs, job_states):
    """Capture a step of the parameter tool ``tool_id``, mapping an hdca (id 7) over each of ``mapped_paths``."""
    tool = _PersistableFakeTool()
    tool.tool_source = parameter_tool_source(tool_id)
    tool.parameters = input_models_for_tool_source(tool.tool_source).parameters
    trans = MockTrans()
    history = model.History(name="target")
    trans.sa_session.add(history)
    collection_info = bunch.Bunch(
        collections={path: bunch.Bunch(id=7) for path in mapped_paths}, subcollection_types={}
    )

    def resolve(iteration_elements):
        return bunch.Bunch(inputs=template_inputs), None, None

    return modules._capture_workflow_tool_request_state(
        trans, tool, None, collection_info, history, resolve, job_states
    )


def _capture_mapped_conditional_tool(job_states):
    """Capture a step mapping an hdca (id 7) over ``gx_conditional_boolean_implicit``'s ``input``."""
    template_inputs = {"input": None, "conditional_parameter": {"test_parameter": False}}
    return _capture_tool_step("gx_conditional_boolean_implicit", ["input"], template_inputs, job_states)


def test_capture_persists_request_for_implicit_false_branch():
    """An omitted false XML branch must not prevent mapped workflow request capture."""
    job_state = {"input": {"src": "hda", "id": 13}, "conditional_parameter": {"test_parameter": False}}

    template, combinations, request = _capture_mapped_conditional_tool([job_state])

    assert request is not None
    assert request.id is not None
    assert request.request_state == "validated"
    assert request.request == {
        "input": {"__class__": "Batch", "values": [{"src": "hdca", "id": 7}], "linked": True},
        "conditional_parameter": {"test_parameter": False},
    }
    assert template is not None
    assert template.input_state == request.request
    assert combinations is not None
    assert [combination.input_state for combination in combinations] == [job_state]


def test_capture_builds_job_internal_model_once_for_all_mapped_jobs(monkeypatch):
    model_builds = []

    def counting_create_job_internal_model(parameters, name=None):
        model_builds.append(name)
        return create_job_internal_model(parameters, name)

    monkeypatch.setattr(parameter_state, "create_job_internal_model", counting_create_job_internal_model)
    job_states = [
        {"input": {"src": "hda", "id": 13}, "conditional_parameter": {"test_parameter": False}},
        {"input": {"src": "hda", "id": 14}, "conditional_parameter": {"test_parameter": False}},
    ]

    _, combinations, request = _capture_mapped_conditional_tool(job_states)

    assert request is not None
    assert request.request_state == "validated"
    assert combinations is not None
    assert [combination.input_state for combination in combinations] == job_states
    assert model_builds == ["test_tool (job internal model)"]


HDCA_7_BATCH = {"__class__": "Batch", "values": [{"src": "hdca", "id": 7}], "linked": True}


@pytest.mark.parametrize(
    "tool_id, mapped_paths, template_inputs, job_state, expected_request, expected_job_state",
    [
        pytest.param(
            "gx_section_data",
            ["parameter|data_parameter"],
            {"parameter": {"data_parameter": {"src": "hdca", "id": 7}}},
            {"parameter": {"data_parameter": {"src": "dce", "id": 21}}},
            {"parameter": {"data_parameter": HDCA_7_BATCH}},
            {"parameter": {"data_parameter": {"src": "dce", "id": 21}}},
            id="input mapped inside a section",
        ),
        pytest.param(
            "gx_repeat_data",
            ["parameter_0|data_parameter"],
            {"parameter": [{"__index__": 0, "data_parameter": {"src": "hdca", "id": 7}}]},
            {"parameter": [{"__index__": 0, "data_parameter": {"src": "dce", "id": 21}}]},
            {"parameter": [{"data_parameter": HDCA_7_BATCH}]},
            {"parameter": [{"data_parameter": {"src": "dce", "id": 21}}]},
            id="input mapped inside a repeat",
        ),
    ],
)
def test_capture_validates_workflow_execution_state(
    tool_id, mapped_paths, template_inputs, job_state, expected_request, expected_job_state
):
    """The resolved workflow state is recorded as validated, without the repeat ``__index__`` key."""
    _, combinations, request = _capture_tool_step(tool_id, mapped_paths, template_inputs, [job_state])

    assert request is not None
    assert request.request_state == "validated"
    assert request.request == expected_request
    assert combinations is not None
    assert [combination.input_state for combination in combinations] == [expected_job_state]


def test_capture_propagates_failure_flushing_unrelated_pending_objects():
    trans = MockTrans()
    history = model.History(name="target")
    existing = model.History(name="existing")
    trans.sa_session.add_all([history, existing])
    trans.sa_session.commit()
    existing_id = existing.id
    trans.sa_session.expunge(existing)
    trans.sa_session.add(model.History(id=existing_id, name="duplicate"))

    def resolve(iteration_elements):
        return bunch.Bunch(inputs={}), None, None

    with pytest.raises(IntegrityError):
        modules._capture_workflow_tool_request_state(trans, _PersistableFakeTool(), None, None, history, resolve, [])


def test_to_decoded_json_lowers_connected_value_in_repeat():
    """ConnectedValue inside a repeat lowers to its JSON marker.

    Regression: an unresolved connection inside a `repeat` survived to the
    tool_request flush as a raw ``ConnectedValue()`` and broke JSON encode
    with a TypeError. ``to_decoded_json`` recurses and lowers it to a marker.
    """
    payload = {
        "datasets": [
            {"input": {"src": "hda", "id": 1}},
            {"input": ConnectedValue()},
        ],
    }

    result = to_decoded_json(payload)

    assert result["datasets"][0]["input"] == {"src": "hda", "id": 1}
    assert result["datasets"][1]["input"] == {"__class__": "ConnectedValue"}
    json.dumps(result)


def test_to_decoded_json_lowers_bare_runtime_value():
    """Bare RuntimeValue tokens lower to their JSON marker form too."""
    result = to_decoded_json({"foo": RuntimeValue()})
    assert result == {"foo": {"__class__": "RuntimeValue"}}
    json.dumps(result)


def test_pick_value_mapped_false_coordinate_is_skipped():
    pick_value_module = object.__new__(modules.PickValueModule)
    picked = object()
    skipped = object()
    pick_value_module._pick_from_replacements = mock.Mock(return_value=picked)
    pick_value_module._create_skipped_output = mock.Mock(return_value=skipped)
    pick_value_module._create_mapped_output_collection = mock.Mock(return_value="mapped-output")
    first = bunch.Bunch(element_identifier="X", hda=object(), child_collection=None)
    second = bunch.Bunch(element_identifier="Y", hda=object(), child_collection=None)
    collection_info = bunch.Bunch(
        collections={"input_0": object()},
        slice_collections=lambda: iter([({"input_0": first}, True), ({"input_0": second}, False)]),
        structure=object(),
    )
    invocation_step = bunch.Bunch(workflow_invocation=bunch.Bunch(history=object()))

    output = pick_value_module._execute_mapped(
        None,
        mock.Mock(),
        invocation_step,
        "first_non_null",
        [{"name": "input_0"}],
        collection_info,
    )

    assert output == "mapped-output"
    pick_value_module._pick_from_replacements.assert_called_once_with(
        None,
        invocation_step,
        "first_non_null",
        [first.hda],
    )
    pick_value_module._create_skipped_output.assert_called_once_with(None, invocation_step)
    assert pick_value_module._create_mapped_output_collection.call_args.args[3] == [("X", picked), ("Y", skipped)]


def test_pick_value_uses_unmapped_inputs_in_every_subworkflow_execution():
    pick_value_module = object.__new__(modules.PickValueModule)
    pick_value_module._pick_from_replacements = mock.Mock(return_value=object())
    pick_value_module._create_mapped_output_collection = mock.Mock()
    shared = object()
    progress = mock.Mock()
    progress.replacement_for_input.return_value = shared
    collection_info = _plan(_axis(_list_tree("X", "Y"), "inherited"))
    invocation_step = bunch.Bunch(workflow_invocation=bunch.Bunch(history=object()), workflow_step=object())

    pick_value_module._execute_mapped(
        None, progress, invocation_step, "first_non_null", [{"name": "input_0"}], collection_info
    )

    assert [call.args[3] for call in pick_value_module._pick_from_replacements.call_args_list] == [[shared], [shared]]


def test_approved_pause_keeps_the_mapping_axes_of_its_input():
    pause_module = object.__new__(modules.PauseModule)
    connection = object()
    axes = (_axis(_list_tree("X", "Y"), "inherited"),)
    progress = mock.Mock()
    progress.mapping_axes_for_connection.return_value = axes
    invocation_step = bunch.Bunch(
        action=True, workflow_step=bunch.Bunch(input_connections_by_name={"input": [connection]})
    )

    pause_module.recover_mapping(invocation_step, progress)

    progress.mapping_axes_for_connection.assert_called_once_with(connection)
    assert progress.set_step_outputs.call_args.kwargs["output_mapping_axes"] == {"output": axes}


def test_residual_linked_axis_validates_later_direct_candidate():
    direct_structure = _list_tree("P", "Q", "R")
    collection_info = _plan(_axis(direct_structure, "linked"))
    collection_info.linked_structure = direct_structure

    with pytest.raises(modules.exceptions.MessageException, match=CANNOT_MATCH_ERROR_MESSAGE):
        map_over.MapOverPlanner._add_residual_linked_axis(
            collection_info,
            {"a_residual": _residual(_list_tree("P", "Q"), "residual")},
            LiteralAxisId(value="linked"),
            ["z_direct"],
        )


def test_missing_suffix_with_direct_linked_peer_remains_in_linked_group():
    outer_structure = mock_structure("list")
    full_structure = mock_structure("list:paired")
    suffix_structure = mock_structure("paired")
    outer_axis = _axis(outer_structure, "outer")
    inherited = _plan(outer_axis)
    progress = bunch.Bunch(subworkflow_collection_info=inherited)
    collections = matching.CollectionsToMatch()
    collections.add("mapped_output", object())
    collections.add("direct_peer", object())
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._source_levels = mock.Mock(
        side_effect=lambda _progress, _step, input_name: _sources(outer_axis) if input_name == "mapped_output" else ()
    )
    workflow_module._mapping_structure = mock.Mock(return_value=full_structure)
    workflow_module._structure_suffix = mock.Mock(return_value=suffix_structure)

    bindings, refinements = workflow_module._extract_inherited_axis_bindings(progress, object(), collections)

    assert not refinements
    assert bindings["mapped_output"].residual_axes[0].structure is suffix_structure
    assert [name for name, _to_match in collections.items()] == ["direct_peer"]


def test_ragged_missing_suffix_promotes_direct_linked_peer_into_refined_axis():
    outer_structure = mock_structure("list")
    local_structure = mock_structure("list")
    ragged_structure = mock_structure("list:list:paired")
    outer_axis = _axis(outer_structure, "outer")
    local_axis = _axis(local_structure, "local")
    inherited = _plan(outer_axis)
    progress = bunch.Bunch(subworkflow_collection_info=inherited)
    collections = matching.CollectionsToMatch()
    collections.add("ragged", object())
    collections.add("direct_peer", object())
    ragged_to_match = collections.collections["ragged"]
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._source_levels = mock.Mock(
        side_effect=lambda _progress, _step, input_name: (
            _sources(outer_axis, local_axis) if input_name == "ragged" else ()
        )
    )
    workflow_module._mapping_structure = mock.Mock(
        side_effect=lambda to_match: ragged_structure if to_match is ragged_to_match else local_structure
    )
    workflow_module._structure_suffix = mock.Mock(side_effect=modules.exceptions.MessageException("ragged"))

    bindings, refinements = workflow_module._extract_inherited_axis_bindings(progress, object(), collections)

    assert not collections.has_collections()
    assert refinements[outer_axis.id].structure is ragged_structure
    assert bindings["ragged"].residual_axes == ()
    assert bindings["direct_peer"].residual_axes == ()
    assert bindings["direct_peer"].levels == (_levels("outer", 1, 2),)


def test_equal_shape_suffix_with_different_identifiers_is_not_reusable():
    first = _list_list_tree(P=["one", "two"])
    second = _list_list_tree(P=["alpha", "beta"])

    assert first.compatible_shape(second)
    assert not map_over.MapOverPlanner._structures_have_same_identifiers(first, second)


def test_direct_linked_peer_deeper_than_embedded_component_is_rejected():
    outer_structure = mock_structure("list")
    residual_structure = mock_structure("list")
    direct_structure = mock_structure("list:paired")
    refined_structure = mock_structure("list:list:paired")
    outer_axis = _axis(outer_structure, "outer")
    residual_axis = _axis(residual_structure, "local")
    refinements = {
        outer_axis.id: _axis(refined_structure, "outer", (_component("outer", 0, 1), _component("local", 1, 2)))
    }
    collections = matching.CollectionsToMatch()
    collections.add("direct_peer", object())
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._mapping_structure = mock.Mock(return_value=direct_structure)

    with pytest.raises(modules.exceptions.MessageException, match=CANNOT_MATCH_ERROR_MESSAGE):
        workflow_module._promote_direct_linked_inputs(collections, refinements, [(outer_axis.id, residual_axis)])


def test_mapped_parameter_passthrough_is_explicitly_unsupported():
    with pytest.raises(modules.exceptions.MessageException, match="parameter pass-through"):
        map_over.passthrough_value_collection_type("not collection-backed")


def test_absent_optional_passthrough_is_not_materialized():
    output_step = bunch.Bunch(is_input_type=True)
    workflow_output = bunch.Bunch(workflow_step=output_step)

    replacement = map_over.shape_passthrough_output(
        None,
        None,
        workflow_output,
        "optional_output",
        modules.NO_REPLACEMENT,
        bunch.Bunch(),
    )

    assert replacement is modules.NO_REPLACEMENT


@pytest.mark.parametrize(
    ("levels", "expected"),
    [
        ([(0, 2)], True),
        ([(0, 1)], False),
        ([(1, 2)], False),
        ([(0, 1), (1, 2)], True),
        ([(1, 2), (0, 1)], False),
    ],
)
def test_passthrough_binding_requires_complete_ordered_axis_paths(levels, expected):
    axis = _axis(mock_structure("list:list"), "refined")
    binding = InputBinding(object(), tuple(AxisLevels(0, start, stop) for start, stop in levels))

    assert map_over.binding_covers_mapping_axes(binding, [axis]) is expected


def test_partial_refined_axis_passthrough_is_broadcast_over_missing_suffix():
    structure = _list_list_tree(X=["P", "Q"], Y=["P", "Q"])
    axis = _axis(structure, "refined")
    binding = InputBinding(object(), (AxisLevels(0, 0, 1),))
    x_hda = model.HistoryDatasetAssociation()
    y_hda = model.HistoryDatasetAssociation()
    slices = [
        ({"source": bunch.Bunch(hda=x_hda, child_collection=None)}, None),
        ({"source": bunch.Bunch(hda=x_hda, child_collection=None)}, None),
        ({"source": bunch.Bunch(hda=y_hda, child_collection=None)}, None),
        ({"source": bunch.Bunch(hda=y_hda, child_collection=None)}, None),
    ]
    collection_info = bunch.Bunch(
        mapping_axes=[axis],
        when_values=None,
        bindings={"source": binding},
        structure=structure,
        slice_collections=lambda: iter(slices),
    )
    collection_manager = mock.Mock()
    child_collections = [object(), object()]
    collection_manager.create_dataset_collection.side_effect = child_collections
    shaped = object()
    collection_manager.create.return_value = shaped
    trans = bunch.Bunch(app=bunch.Bunch(dataset_collection_manager=collection_manager))
    output_step = bunch.Bunch(id=1, is_input_type=True)
    workflow_output = bunch.Bunch(workflow_step=output_step)
    parent_step = bunch.Bunch(
        label="sub",
        input_connections=[bunch.Bunch(input_subworkflow_step_id=1, input_name="source")],
    )
    invocation_step = bunch.Bunch(
        workflow_step=parent_step,
        workflow_invocation=bunch.Bunch(history=object()),
    )

    result = map_over.shape_passthrough_output(
        trans,
        invocation_step,
        workflow_output,
        "output",
        x_hda,
        collection_info,
    )

    assert result is shaped
    first_elements = collection_manager.create_dataset_collection.call_args_list[0].kwargs["elements"]
    second_elements = collection_manager.create_dataset_collection.call_args_list[1].kwargs["elements"]
    assert first_elements == {"P": x_hda, "Q": x_hda}
    assert second_elements == {"P": y_hda, "Q": y_hda}
    assert collection_manager.create.call_args.kwargs["elements"] == {
        "X": child_collections[0],
        "Y": child_collections[1],
    }


def test_absent_optional_passthrough_is_recovered_from_child_output_values():
    workflow_output = bunch.Bunch(
        label="optional_output",
        output_name="output",
        workflow_step=bunch.Bunch(order_index=0),
    )
    output_value = bunch.Bunch(
        workflow_output=workflow_output,
        value={"__class__": "NoReplacement"},
    )
    progress = mock.Mock()
    progress.outputs = {5: {}}
    progress._subworkflow_invocation.return_value = bunch.Bunch(output_values=[output_value])
    invocation_step = bunch.Bunch(
        output_datasets=[],
        output_dataset_collections=[],
        workflow_step=bunch.Bunch(id=5),
        workflow_step_id=5,
        output_value=None,
    )
    subworkflow_module = object.__new__(modules.SubWorkflowModule)

    subworkflow_module.recover_outputs(invocation_step, progress)

    progress.set_step_outputs.assert_called_with(
        invocation_step,
        {"optional_output": modules.NO_REPLACEMENT},
        already_persisted=True,
    )
    progress.subworkflow_invoker.assert_not_called()


def test_legacy_subworkflow_recovery_preserves_scalar_output_values():
    child_progress = mock.Mock()
    child_invoker = bunch.Bunch(workflow=bunch.Bunch(workflow_outputs=[]), progress=child_progress)
    progress = mock.Mock()
    progress.outputs = {5: {"scalar_output": 42}}
    progress.subworkflow_collection_info = object()
    progress.subworkflow_invoker.return_value = child_invoker
    invocation_step = bunch.Bunch(
        output_mapping=None,
        output_datasets=[],
        output_dataset_collections=[],
        workflow_step=bunch.Bunch(id=5),
        workflow_step_id=5,
    )
    subworkflow_module = object.__new__(modules.SubWorkflowModule)
    subworkflow_module.trans = object()
    subworkflow_module.get_all_inputs = mock.Mock(return_value=[])
    subworkflow_module.plan_map_over = mock.Mock(return_value=None)

    subworkflow_module.recover_mapping(invocation_step, progress)

    child_progress.remaining_steps.assert_called_once_with()
    progress.set_step_outputs.assert_called_once_with(
        invocation_step,
        {"scalar_output": 42},
        already_persisted=True,
        output_mapping_axes={},
    )


def test_missing_suffix_refines_existing_residual_axis_without_peer():
    outer_structure = mock_structure("list")
    local_structure = mock_structure("list")
    full_structure = mock_structure("list:list:paired")
    residual_structure = mock_structure("list:paired")
    outer_axis = _axis(outer_structure, "outer")
    local_axis = _axis(local_structure, "local")
    inherited = _plan(outer_axis)
    progress = bunch.Bunch(subworkflow_collection_info=inherited)
    collections = matching.CollectionsToMatch()
    collections.add("mapped_output", object())
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._source_levels = mock.Mock(return_value=_sources(outer_axis, local_axis))
    workflow_module._mapping_structure = mock.Mock(return_value=full_structure)
    workflow_module._structure_suffix = mock.Mock(return_value=residual_structure)

    bindings, refinements = workflow_module._extract_inherited_axis_bindings(progress, object(), collections)

    assert not refinements
    assert bindings["mapped_output"].residual_axes[0].structure is residual_structure
    assert bindings["mapped_output"].levels == (_levels("outer", 0, 1),)


def test_two_inherited_prefix_outputs_do_not_masquerade_as_direct_peers():
    outer_structure = mock_structure("list")
    full_structure = mock_structure("list:paired")
    outer_axis = _axis(outer_structure, "outer")
    inherited = _plan(outer_axis)
    progress = bunch.Bunch(subworkflow_collection_info=inherited)
    collections = matching.CollectionsToMatch()
    collections.add("left", object())
    collections.add("right", object())
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._source_levels = mock.Mock(return_value=_sources(outer_axis))
    workflow_module._mapping_structure = mock.Mock(return_value=full_structure)

    bindings, refinements = workflow_module._extract_inherited_axis_bindings(progress, object(), collections)

    assert refinements[outer_axis.id].structure is full_structure
    assert bindings["left"].residual_axes == ()
    assert bindings["right"].residual_axes == ()


def test_ragged_refinement_preserves_and_promotes_embedded_residual_axis():
    outer_structure = mock_structure("list")
    local_structure = mock_structure("list")
    peer_structure = mock_structure("list:list")
    ragged_structure = mock_structure("list:list:paired")
    outer_axis = _axis(outer_structure, "outer")
    local_axis = _axis(local_structure, "local")
    inherited = _plan(outer_axis)
    progress = bunch.Bunch(subworkflow_collection_info=inherited)
    collections = matching.CollectionsToMatch()
    collections.add("ragged", object())
    collections.add("peer", object())
    ragged_to_match = collections.collections["ragged"]
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module._source_levels = mock.Mock(return_value=_sources(outer_axis, local_axis))
    workflow_module._mapping_structure = mock.Mock(
        side_effect=lambda to_match: ragged_structure if to_match is ragged_to_match else peer_structure
    )
    workflow_module._structure_suffix = mock.Mock(side_effect=modules.exceptions.MessageException("ragged"))

    bindings, refinements = workflow_module._extract_inherited_axis_bindings(progress, object(), collections)

    refined_axis = refinements[outer_axis.id]
    assert refined_axis.structure is ragged_structure
    assert refined_axis.component(local_axis.id) == _component("local", 1, 2)
    assert bindings["ragged"].residual_axes == ()
    assert bindings["peer"].residual_axes == ()
    assert bindings["peer"].levels == (_levels("outer", 0, 1), _levels("outer", 1, 2))


def test_residual_linked_axis_can_refine_direct_binding_as_prefix():
    shallow = mock_structure("list")
    deep = mock_structure("list:paired")
    collection_info = _plan(_axis(shallow, "linked"), bindings={"peer": InputBinding(object(), (AxisLevels(0, 0, 1),))})
    collection_info.linked_structure = shallow

    combined = map_over.MapOverPlanner._add_residual_linked_axis(
        collection_info, {"nested": _residual(deep, "source-local")}, LiteralAxisId(value="linked"), ["peer"]
    )

    assert combined
    assert len(combined.mapping_axes) == 1
    assert combined.mapping_axes[0].structure is deep
    assert combined.bindings["peer"].levels == (AxisLevels(0, 0, 1),)


def test_two_inherited_bindings_share_deepest_residual_axis():
    shallow = mock_structure("list")
    deep = mock_structure("list:paired")

    combined = map_over.MapOverPlanner._add_residual_linked_axis(
        None,
        {"chained": _residual(deep, "chained-local"), "peer": _residual(shallow, "peer-local")},
        LiteralAxisId(value="linked"),
        [],
    )

    assert combined
    assert len(combined.mapping_axes) == 1
    assert combined.mapping_axes[0].structure is deep
    assert combined.linked_structure is deep


def test_linked_axis_identity_uses_database_invocation_id_and_round_trips():
    collections = matching.CollectionsToMatch()
    collections.add("input", object())
    step = bunch.Bunch(
        input_connections_by_name={"input": [bunch.Bunch(output_step=bunch.Bunch(id=107), output_name="output")]}
    )
    progress = bunch.Bunch(workflow_invocation=bunch.Bunch(id=83))

    axis_id = map_over.MapOverPlanner._assign_linked_axis_identity(progress, step, collections)
    assert axis_id == WorkflowMapAxisId(
        invocation_id=83, sources=(WorkflowMapSource(workflow_step_id=107, output_name="output"),)
    )
    reference = AxisReference.from_axis(MappingAxis(mock_structure("list"), axis_id))
    assert AxisReference.model_validate(reference.model_dump(mode="json")).id == axis_id
    assert collections.collections["input"].axis_id == axis_id


def test_hydrate_output_mapping_axes_excludes_output_collection_suffix():
    output = _rectangular_list_list_paired_output()
    references = (
        _reference("outer", "list"),
        _reference("inner", "list"),
    )
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module.trans = _hydration_trans()

    axes = workflow_module._hydrate_output_mapping_axes(
        bunch.Bunch(subworkflow_collection_info=None), output, references
    )

    assert [axis.structure.collection_type_description.collection_type for axis in axes] == ["list", "list"]
    assert list(axes[0].structure.walk_coordinates()) == [(0,), (1,)]
    assert list(axes[1].structure.walk_coordinates()) == [(0,), (1,)]
    combined = _plan(*axes)
    assert combined.structure.collection_type_description.collection_type == "list:list"


def test_hydrate_output_mapping_axes_rejects_rectangular_split_for_ragged_structure():
    first = _dataset_collection("list", [("P", _dataset()), ("Q", _dataset())])
    second = _dataset_collection("list", [("R", _dataset())])
    output = model.HistoryDatasetCollectionAssociation(
        collection=_dataset_collection("list:list", [("X", first), ("Y", second)])
    )
    references = (
        _reference("outer", "list"),
        _reference("inner", "list"),
    )
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module.trans = _hydration_trans()

    with pytest.raises(modules.exceptions.MessageException, match=CANNOT_MATCH_ERROR_MESSAGE):
        workflow_module._hydrate_output_mapping_axes(bunch.Bunch(subworkflow_collection_info=None), output, references)


def test_hydrate_output_mapping_axes_preserves_ragged_refined_axis():
    first = _dataset_collection("list", [("P", _dataset()), ("Q", _dataset())])
    second = _dataset_collection("list", [("R", _dataset())])
    output = model.HistoryDatasetCollectionAssociation(
        collection=_dataset_collection("list:list", [("X", first), ("Y", second)])
    )
    components = (_component("outer", 0, 1), _component("inner", 1, 2))
    reference = _reference("refined", "list:list", components)
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module.trans = _hydration_trans()

    (axis,) = workflow_module._hydrate_output_mapping_axes(
        bunch.Bunch(subworkflow_collection_info=None), output, (reference,)
    )

    assert axis.components == (*components, _component("refined", 0, 2))
    assert list(axis.structure.walk_coordinates()) == [(0, 0), (0, 1), (1, 0)]


def test_hydrate_output_mapping_axes_preserves_empty_outer_axis():
    output = model.HistoryDatasetCollectionAssociation(collection=_dataset_collection("list:list", []))
    references = (
        _reference("outer", "list"),
        _reference("inner", "list"),
    )
    workflow_module = map_over.MapOverPlanner(None)
    workflow_module.trans = _hydration_trans()

    axes = workflow_module._hydrate_output_mapping_axes(
        bunch.Bunch(subworkflow_collection_info=None), output, references
    )

    assert axes[0].structure.children_known
    assert len(axes[0].structure) == 0
    assert not axes[1].structure.children_known
    assert list(_plan(*axes).slice_collections()) == []


def test_hydrate_output_mapping_axes_reuses_identical_inherited_axes():
    inherited_axis = _axis(mock_structure("list"), "outer")
    progress = bunch.Bunch(subworkflow_collection_info=_plan(inherited_axis))
    reference = AxisReference.from_axis(inherited_axis)
    workflow_module = map_over.MapOverPlanner(None)

    axes = workflow_module._hydrate_output_mapping_axes(progress, object(), (reference,))

    assert axes == (inherited_axis,)


def test_top_level_recovery_does_not_recompute_collection_mapping():
    workflow_module = object.__new__(modules.WorkflowModule)
    workflow_module.plan_map_over = mock.Mock()
    progress = mock.Mock(subworkflow_collection_info=None)
    progress.recover_output_mapping.return_value = False
    invocation_step = bunch.Bunch(workflow_step_id=1)

    workflow_module.recover_mapping(invocation_step, progress)

    workflow_module.plan_map_over.assert_not_called()


def test_subworkflow_metadata_recovery_does_not_recurse_into_child_progress():
    subworkflow_module = object.__new__(modules.SubWorkflowModule)
    progress = mock.Mock(subworkflow_collection_info=object())
    progress.recover_output_mapping.return_value = True
    invocation_step = bunch.Bunch(output_mapping={"version": 1, "outputs": {}})

    subworkflow_module.recover_mapping(invocation_step, progress)

    progress.recover_output_mapping.assert_called_once_with(invocation_step)
    progress.subworkflow_invoker.assert_not_called()


def test_subworkflow_output_mapping_preserves_explicit_empty_child_lineage():
    workflow_output = bunch.Bunch(
        label="plain",
        output_name="output",
        workflow_step_id=3,
        workflow_step=bunch.Bunch(order_index=2, is_input_type=False),
    )
    child_progress = bunch.Bunch(output_mapping_axes={(3, "output"): ()})
    inherited_axis = _axis(mock_structure("list"), "inherited")
    collection_info = bunch.Bunch(mapping_axes=[inherited_axis])

    output_mapping = modules.subworkflow_output_mapping_axes(
        bunch.Bunch(workflow_outputs=[workflow_output]), child_progress, collection_info
    )

    assert output_mapping == {"plain": ()}


def test_passthrough_output_keeps_subworkflow_axes_after_recovery():
    # Recovery records the input step of a subworkflow as created along no axes.
    workflow_output = bunch.Bunch(
        label="passed",
        output_name="output",
        workflow_step_id=3,
        workflow_step=bunch.Bunch(order_index=0, is_input_type=True),
    )
    child_progress = bunch.Bunch(output_mapping_axes={(3, "output"): ()})
    collection_info = _plan(_axis(_list_tree("X", "Y"), "inherited"))

    output_mapping = modules.subworkflow_output_mapping_axes(
        bunch.Bunch(workflow_outputs=[workflow_output]), child_progress, collection_info
    )

    assert output_mapping == {"passed": tuple(collection_info.mapping_axes)}


def _sources(*axes):
    """The levels of a collection that was created along these axes."""
    return tuple(map_over.SourceLevels(axis, 0, axis.rank) for axis in axes)


def _dataset():
    return model.HistoryDatasetAssociation(create_dataset=True, flush=False)


def _hydration_trans():
    collection_manager = bunch.Bunch(collection_type_descriptions=modules.COLLECTION_TYPE_DESCRIPTION_FACTORY)
    return bunch.Bunch(app=bunch.Bunch(dataset_collection_manager=collection_manager))


def _dataset_collection(collection_type, elements):
    collection = model.DatasetCollection(collection_type=collection_type)
    for identifier, element in elements:
        model.DatasetCollectionElement(collection=collection, element_identifier=identifier, element=element)
    return collection


def _rectangular_list_list_paired_output():
    def pair():
        return _dataset_collection("paired", [("forward", _dataset()), ("reverse", _dataset())])

    def inner():
        return _dataset_collection("list:paired", [("P", pair()), ("Q", pair())])

    outer = _dataset_collection("list:list:paired", [("X", inner()), ("Y", inner())])
    return model.HistoryDatasetCollectionAssociation(collection=outer)


def mock_structure(collection_type):
    """A structure of which only the collection type is known."""
    return UninitializedTree(_type_description(collection_type))


def _type_description(collection_type):
    return modules.COLLECTION_TYPE_DESCRIPTION_FACTORY.for_collection_type(collection_type)


def _list_tree(*identifiers):
    return Tree([(identifier, leaf) for identifier in identifiers], _type_description("list"))


def _list_list_tree(**children):
    return Tree(
        [(identifier, _list_tree(*identifiers)) for identifier, identifiers in children.items()],
        _type_description("list:list"),
    )


def _axis(structure, name, components=()):
    return MappingAxis(structure, LiteralAxisId(value=name), components)


def _component(name, start, stop):
    return AxisComponent(id=LiteralAxisId(value=name), path_start=start, path_stop=stop)


def _reference(name, collection_type, components=None):
    rank = len(collection_type.split(":"))
    return AxisReference(
        id=LiteralAxisId(value=name),
        rank=rank,
        collection_type=collection_type,
        components=components or (_component(name, 0, rank),),
    )


def _plan(*axes, bindings=None):
    plan = matching.MatchingCollections()
    plan.mapping_axes = list(axes)
    plan.bindings = bindings or {}
    return plan


def _levels(name, start, stop):
    return map_over.InheritedLevels(LiteralAxisId(value=name), start, stop)


def _residual(structure, name):
    """An input that has only something to map over beyond the inherited axes."""
    return map_over.InheritedInput(matching.CollectionToMatch(object()), (), (_axis(structure, name),))
