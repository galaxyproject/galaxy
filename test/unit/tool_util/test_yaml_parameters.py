"""Tests for the narrow YAML tool parameter models.

Covers:
- reject cases for XML-only fields and unsupported parameter types,
- green round-trip from YAML authoring models through ``to_internal()`` into the
  existing internal metamodel, including the ``create_job_runtime_model`` path
  that backs ``/api/unprivileged_tools/runtime_model``.
"""

import json
from pathlib import Path
from typing import Any

import pydantic
import pytest
from pydantic import (
    TypeAdapter,
    ValidationError,
)

from galaxy.tool_util.lint import lint_user_tool_source
from galaxy.tool_util.parameters import input_models_for_tool_source
from galaxy.tool_util.parameters.convert import assert_yaml_v1_parameters
from galaxy.tool_util.parser.yaml import YamlToolSource as YamlToolSourceParser
from galaxy.tool_util_models import (
    DynamicToolSources,
    UserToolSource,
    UserToolSourceAuthoringView,
)
from galaxy.tool_util_models.dynamic_tool_models import DynamicUnprivilegedToolCreatePayload
from galaxy.tool_util_models.parameters import (
    BooleanParameterModel,
    ConditionalParameterModel,
    create_job_runtime_model,
    DataCollectionParameterModel,
    DataParameterModel,
    HiddenParameterModel,
    ReferenceDataParameterModel,
    RepeatParameterModel,
    SectionParameterModel,
    SelectParameterModel,
    ToolParameterBundleModel,
)
from galaxy.tool_util_models.tool_outputs import (
    IncomingToolOutput,
    IncomingUserToolOutputDataset,
    ToolOutput,
)
from galaxy.tool_util_models.yaml_parameters import YamlGalaxyToolParameter

# Resolve the symlink the packages/tool_util test tree uses so the path reaches the repository root.
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _validate(input_dict):
    return YamlGalaxyToolParameter.model_validate(input_dict)


# ---------------------------------------------------------------------------
# Red cases: XML-only fields rejected on otherwise-supported types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra_field",
    [
        {"truevalue": "yes"},
        {"falsevalue": "no"},
        {"argument": "--foo"},
        {"is_dynamic": True},
        {"hidden": True},
        {"parameter_type": "gx_boolean"},
    ],
)
def test_boolean_rejects_xml_only_fields(extra_field):
    with pytest.raises(ValidationError):
        _validate({"name": "b", "type": "boolean", **extra_field})


def test_text_rejects_expression_validator():
    with pytest.raises(ValidationError):
        _validate(
            {
                "name": "t",
                "type": "text",
                "validators": [{"type": "expression", "expression": "value=='ok'"}],
            }
        )


def test_select_rejects_empty_options():
    with pytest.raises(ValidationError):
        _validate({"name": "s", "type": "select", "options": []})


def test_select_rejects_dynamic_options():
    # No `dynamic_options` field on YamlSelectParameter → extra forbid.
    with pytest.raises(ValidationError):
        _validate(
            {
                "name": "s",
                "type": "select",
                "options": [{"label": "A", "value": "a", "selected": True}],
                "dynamic_options": "some_fn()",
            }
        )


@pytest.mark.parametrize("multiple", [False, True])
def test_reference_data_maps_to_its_own_type_carrying_the_table(multiple):
    internal = _validate(
        {
            "name": "reference",
            "type": "reference_data",
            "table": "fasta_indexes",
            "multiple": multiple,
        }
    ).to_internal()
    assert isinstance(internal, ReferenceDataParameterModel)
    assert internal.table == "fasta_indexes"
    assert internal.multiple is multiple


@pytest.mark.parametrize(
    "dump_kwargs", [{}, {"exclude_unset": True}, {"exclude_none": True}], ids=["full", "exclude_unset", "exclude_none"]
)
@pytest.mark.parametrize("tool_class", ["GalaxyUserTool", "GalaxyTool"])
@pytest.mark.parametrize(
    "reference_input",
    [
        {"name": "reference", "type": "reference_data", "table": "t", "label": "Genome"},
        {"name": "reference", "type": "reference_data", "table": "t", "multiple": True, "optional": True},
    ],
    ids=["single", "multiple_optional"],
)
def test_reference_data_loads_like_its_authoring_model(reference_input, tool_class, dump_kwargs):
    source = {
        "class": tool_class,
        "id": "reference_tool",
        "version": "1.0",
        "name": "reference_tool",
        "container": "busybox",
        "shell_command": "echo",
        "inputs": [reference_input],
        "outputs": [],
    }
    dumped = TypeAdapter(DynamicToolSources).validate_python(source).model_dump(by_alias=True, **dump_kwargs)
    parsed = input_models_for_tool_source(YamlToolSourceParser(dumped)).parameters[0]
    assert parsed == _validate(reference_input).to_internal()


@pytest.mark.parametrize(
    "invalid",
    [
        {},
        {"table": "t", "options": [{"label": "A", "value": "a"}]},
        {"table": "t", "filter": {"from_input": "reads", "on_metadata": "dbkey"}},
    ],
)
def test_reference_data_rejects_invalid_definitions(invalid):
    with pytest.raises(ValidationError):
        _validate({"name": "reference", "type": "reference_data", **invalid})


# ---------------------------------------------------------------------------
# Red cases: whole parameter types rejected
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_type",
    [
        "hidden",
        "drill_down",
        "data_column",
        "genomebuild",
        "group_tag",
        "baseurl",
        "rules",
        "directory",
    ],
)
def test_unsupported_parameter_types_rejected(bad_type):
    with pytest.raises(ValidationError):
        _validate({"name": "x", "type": bad_type})


# ---------------------------------------------------------------------------
# Green cases: leaf types round-trip through to_internal()
# ---------------------------------------------------------------------------


def test_boolean_roundtrip():
    p = _validate({"name": "b", "type": "boolean", "value": True})
    internal = p.to_internal()
    assert isinstance(internal, BooleanParameterModel)
    assert internal.value is True
    # YAML layer did not populate Cheetah-only fields on the internal model.
    assert internal.truevalue is None
    assert internal.falsevalue is None


def test_integer_with_inrange_validator():
    p = _validate(
        {
            "name": "n",
            "type": "integer",
            "value": 5,
            "min": 0,
            "max": 10,
            "validators": [{"type": "in_range", "min": 0, "max": 10}],
        }
    )
    internal = p.to_internal()
    assert internal.min == 0
    assert internal.max == 10
    assert len(internal.validators) == 1


def test_select_static_options():
    p = _validate(
        {
            "name": "s",
            "type": "select",
            "multiple": False,
            "options": [
                {"label": "A", "value": "a", "selected": True},
                {"label": "B", "value": "b", "selected": False},
            ],
        }
    )
    internal = p.to_internal()
    assert isinstance(internal, SelectParameterModel)
    assert internal.default_value == "a"


def test_data_accepts_format_string():
    # Matches the XML `format="txt"` vocabulary and the PR 19434 example.
    p = _validate({"name": "input1", "type": "data", "format": "txt"})
    internal = p.to_internal()
    assert isinstance(internal, DataParameterModel)
    assert internal.extensions == ["txt"]


def test_data_accepts_format_list():
    p = _validate({"name": "input1", "type": "data", "format": ["txt", "tabular"]})
    assert p.to_internal().extensions == ["txt", "tabular"]


def test_data_accepts_format_comma_string():
    p = _validate({"name": "input1", "type": "data", "format": "txt,tabular"})
    assert p.to_internal().extensions == ["txt", "tabular"]


def test_data_rejects_extensions_key():
    # `extensions` is the internal metamodel name; the YAML authoring surface
    # exposes `format` only.
    with pytest.raises(ValidationError):
        _validate({"name": "input1", "type": "data", "extensions": ["txt"]})


@pytest.mark.parametrize("bound", [{"min": 1}, {"max": 5}, {"min": 1, "max": 5}])
def test_data_rejects_min_max(bound):
    # min/max (dataset-count bounds) are not part of the user-defined-tool data
    # parameter -- they only apply to `multiple` inputs and authors misuse `min: 1`
    # to mean "required". extra="forbid" rejects them up front rather than letting
    # the tool fail at build time.
    with pytest.raises(ValidationError):
        _validate({"name": "input1", "type": "data", **bound})


# ---------------------------------------------------------------------------
# Green cases: structural groups
# ---------------------------------------------------------------------------


def test_conditional_rejects_empty_whens():
    with pytest.raises(ValidationError):
        _validate(
            {
                "name": "cond",
                "type": "conditional",
                "test_parameter": {
                    "name": "mode",
                    "type": "select",
                    "options": [{"label": "A", "value": "a", "selected": True}],
                },
                "whens": [],
            }
        )


def test_conditional_with_select_test_parameter():
    p = _validate(
        {
            "name": "cond",
            "type": "conditional",
            "test_parameter": {
                "name": "mode",
                "type": "select",
                "options": [
                    {"label": "A", "value": "a", "selected": True},
                    {"label": "B", "value": "b", "selected": False},
                ],
            },
            "whens": [
                {
                    "discriminator": "a",
                    "parameters": [{"name": "x", "type": "text", "value": "hi"}],
                },
                {"discriminator": "b", "parameters": []},
            ],
        }
    )
    internal = p.to_internal()
    assert isinstance(internal, ConditionalParameterModel)
    default_flags = {w.discriminator: w.is_default_when for w in internal.whens}
    assert default_flags == {"a": True, "b": False}


def test_repeat_of_data():
    p = _validate(
        {
            "name": "rep",
            "type": "repeat",
            "min": 1,
            "max": 3,
            "parameters": [{"name": "input1", "type": "data", "format": "txt"}],
        }
    )
    internal = p.to_internal()
    assert isinstance(internal, RepeatParameterModel)
    assert internal.min == 1
    assert internal.max == 3
    assert isinstance(internal.parameters[0], DataParameterModel)


def test_section_recurses():
    p = _validate(
        {
            "name": "sec",
            "type": "section",
            "parameters": [
                {"name": "a", "type": "integer", "value": 1},
                {"name": "b", "type": "boolean", "value": False},
            ],
        }
    )
    internal = p.to_internal()
    assert isinstance(internal, SectionParameterModel)
    assert [p.name for p in internal.parameters] == ["a", "b"]


# ---------------------------------------------------------------------------
# Green: UserToolSource end-to-end for the PR 19434 example shape
# ---------------------------------------------------------------------------


CAT_USER_DEFINED = {
    "class": "GalaxyUserTool",
    "id": "cat_user_defined",
    "version": "0.1",
    "name": "cat_user_defined",
    "description": "concatenates a file",
    "container": "busybox",
    "shell_command": "cat '$(inputs.input1.path)' > output.txt",
    "inputs": [{"name": "input1", "type": "data", "format": "txt"}],
    "outputs": [],
}


def test_user_tool_source_rejects_unknown_top_level_key():
    bad = {**CAT_USER_DEFINED, "argument": "--nope"}
    with pytest.raises(ValidationError):
        UserToolSource.model_validate(bad)


@pytest.mark.parametrize("section", ["inputs", "outputs"])
@pytest.mark.parametrize("entry", [5, None, "text", ["x"]])
def test_user_tool_source_reports_non_mapping_entries_of_mapping_form_inputs_and_outputs(section, entry):
    with pytest.raises(ValidationError) as exc:
        UserToolSource.model_validate({**CAT_USER_DEFINED, section: {"entry1": entry}})
    assert [(e["type"], e["loc"]) for e in exc.value.errors()] == [("model_attributes_type", (section, 0))]


@pytest.mark.parametrize(
    "section, entry",
    [
        ("inputs", {"type": "data", "format": "txt"}),
        ("outputs", {"type": "data", "from_work_dir": "output.txt"}),
    ],
)
def test_user_tool_source_keeps_the_position_of_a_non_mapping_mapping_form_entry(section, entry):
    entries = {"input1": entry, "half_typed": None, "last": entry}
    with pytest.raises(ValidationError) as exc:
        UserToolSource.model_validate({**CAT_USER_DEFINED, section: entries})
    assert [(e["type"], e["loc"]) for e in exc.value.errors()] == [("model_attributes_type", (section, 1))]


def test_user_tool_source_accepts_mapping_form_inputs():
    tool = UserToolSource.model_validate({**CAT_USER_DEFINED, "inputs": {"input1": {"type": "data", "format": "txt"}}})
    assert tool.inputs[0].root.name == "input1"


@pytest.mark.parametrize(
    "with_null, not_set",
    [
        ({"collection_type": None}, {}),
        ({"attributes": {"collection_type": None}}, {"attributes": {}}),
    ],
    ids=["collection_type", "attributes.collection_type"],
)
def test_user_tool_source_reads_a_null_collection_type_in_a_test_as_not_set(with_null, not_set):
    # A half-typed "collection_type:" parses to null.
    def dumped(collection):
        tests = [{"outputs": {"out": {"class": "Collection", **collection}}}]
        return UserToolSource.model_validate({**CAT_USER_DEFINED, "tests": tests}).model_dump()

    assert dumped(with_null) == dumped(not_set)


@pytest.mark.parametrize(
    "overrides",
    [
        {"requirements": [{"type": "resource", "cores_mni": 8}]},
        {"requirements": [{"type": "javascript", "expression_lib": ["1"], "expressionLib": ["1"]}]},
        {"citations": [{"type": "doi", "content": "10.1234/abc.def", "url": "https://example.org"}]},
        {"configfiles": [{"name": "conf", "content": "x", "eval_engnie": "ecmascript"}]},
        {"help": {"format": "markdown", "content": "Hi", "title": "Help"}},
        {"inputs": [{"name": "mode", "type": "select", "options": [{"label": "A", "value": "a", "default": True}]}]},
    ],
)
def test_user_tool_source_rejects_unknown_nested_keys(overrides):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "name": "Unknown nested key",
                "version": "0.1.0",
                "container": "busybox",
                "shell_command": "true",
                **overrides,
            }
        )


def test_user_tool_source_validates_pr19434_example():
    tool = UserToolSource.model_validate(CAT_USER_DEFINED)
    assert tool.inputs[0].root.type == "data"
    assert tool.inputs[0].root.format == ["txt"]


def test_runtime_model_pipeline_from_yaml_internal():
    tool = UserToolSource.model_validate(CAT_USER_DEFINED)
    bundle = ToolParameterBundleModel(parameters=[i.to_internal() for i in tool.inputs])
    model = create_job_runtime_model(bundle)
    schema = model.model_json_schema()
    assert "input1" in schema["properties"]


# ---------------------------------------------------------------------------
# Snapshot: published ToolSourceSchema.json is free of XML-only leaks
# ---------------------------------------------------------------------------


_BLACKLIST_SUBSTRINGS = (
    "truevalue",
    "falsevalue",
    "argument",
    "is_dynamic",
    "parameter_type",
    "hierarchy",
    "data_ref",
    "gx_hidden",
    "gx_drill_down",
    "gx_genomebuild",
    "gx_group_tag",
    "gx_baseurl",
    "gx_rules",
)


def test_each_parameter_type_publishes_one_valid_example():
    schema = UserToolSource.model_json_schema()
    definitions = schema["$defs"]
    mapping = definitions["YamlGalaxyToolParameter"]["discriminator"]["mapping"]

    assert set(mapping) == {
        "boolean",
        "color",
        "conditional",
        "data",
        "data_collection",
        "float",
        "integer",
        "reference_data",
        "repeat",
        "section",
        "select",
        "text",
    }
    for parameter_type, reference in mapping.items():
        definition = definitions[reference.rsplit("/", 1)[-1]]
        examples = definition.get("examples", [])
        assert len(examples) == 1, f"{parameter_type} must publish exactly one canonical example"
        parameter = YamlGalaxyToolParameter.model_validate(examples[0])
        assert parameter.root.type == parameter_type
        shell_command = definition.get("x-shell-command")
        assert shell_command, f"{parameter_type} must publish a shell command example"
        assert f"inputs.{examples[0]['name']}" in shell_command


def test_each_output_type_publishes_one_valid_example():
    schema = UserToolSource.model_json_schema()
    definitions = schema["$defs"]
    output_schema = schema["properties"]["outputs"]["items"]
    mapping = output_schema["discriminator"]["mapping"]

    assert set(mapping) == {"collection", "data"}
    for output_type, reference in mapping.items():
        definition = definitions[reference.rsplit("/", 1)[-1]]
        examples = definition.get("examples", [])
        assert len(examples) == 1, f"{output_type} must publish exactly one canonical output example"
        tool = UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "name": "Output example",
                "version": "0.1",
                "container": "quay.io/biocontainers/grep:3.4--hf43ccf4_4",
                "shell_command": "true",
                "outputs": examples,
            }
        )
        assert tool.outputs[0].type == output_type


def test_user_tool_schema_publishes_one_valid_quick_start_example():
    examples = UserToolSource.model_json_schema().get("examples", [])

    assert len(examples) == 1
    tool = UserToolSource.model_validate(examples[0])
    assert tool.class_ == "GalaxyUserTool"
    assert tool.inputs[0].root.name == "input_file"
    assert tool.outputs[0].name == "output_file"


def test_each_validator_type_publishes_one_valid_example():
    definitions = UserToolSource.model_json_schema()["$defs"]
    validator_definitions = {
        definition["properties"]["type"]["const"]: definition
        for name, definition in definitions.items()
        if name.endswith("ParameterValidatorModel")
    }
    parameter_examples: dict[str, dict[str, Any]] = {
        "empty_field": {"name": "value", "type": "text"},
        "in_range": {"name": "value", "type": "integer"},
        "length": {"name": "value", "type": "text"},
        "no_options": {
            "name": "value",
            "type": "select",
            "options": [{"label": "A", "value": "a"}],
        },
        "regex": {"name": "value", "type": "text"},
    }

    assert set(validator_definitions) == set(parameter_examples)
    for validator_type, definition in validator_definitions.items():
        examples = definition.get("examples", [])
        assert len(examples) == 1, f"{validator_type} must publish exactly one canonical validator example"
        parameter = {
            **parameter_examples[validator_type],
            "validators": examples,
        }
        validated = YamlGalaxyToolParameter.model_validate(parameter)
        assert validated.root.model_dump()["validators"][0]["type"] == validator_type


@pytest.mark.skipif(
    tuple(int(part) for part in pydantic.VERSION.split(".")[:2]) < (2, 11),
    reason="the published schema is a snapshot of pydantic >= 2.11 JSON schema rendering",
)
def test_editor_tool_source_schema_matches_pydantic_model():
    schema_path = PROJECT_ROOT / "client" / "src" / "components" / "Tool" / "ToolSourceSchema.json"
    published_schema = json.loads(schema_path.read_text())

    assert published_schema == UserToolSource.model_json_schema()


def test_structured_tool_fields_publish_editor_hover_help():
    properties = UserToolSource.model_json_schema()["properties"]

    for field_name in (
        "configfiles",
        "requirements",
        "inputs",
        "outputs",
        "citations",
        "edam_operations",
        "edam_topics",
        "xrefs",
        "help",
        "tests",
    ):
        assert properties[field_name].get("description"), f"{field_name} has no editor hover help"


def test_unprivileged_tool_api_schema_includes_authoring_examples():
    definitions = DynamicUnprivilegedToolCreatePayload.model_json_schema()["$defs"]
    mapping = definitions["YamlGalaxyToolParameter"]["discriminator"]["mapping"]
    api_examples = definitions["UserToolSource"].get("examples")

    assert api_examples == UserToolSource.model_json_schema().get("examples")

    for parameter_type, reference in mapping.items():
        definition = definitions[reference.rsplit("/", 1)[-1]]
        assert definition.get("examples"), f"{parameter_type} example missing from API schema"
        assert definition.get("x-shell-command"), f"{parameter_type} shell command example missing from API schema"


# ---------------------------------------------------------------------------
# Step 6: runtimeify enforces the v1 parameter allowlist for YAML-origin tools
# ---------------------------------------------------------------------------


def test_assert_yaml_v1_parameters_accepts_supported_set():
    tool = UserToolSource.model_validate(CAT_USER_DEFINED)
    parameters = [i.to_internal() for i in tool.inputs]
    # should not raise
    assert_yaml_v1_parameters(parameters)


def test_assert_yaml_v1_parameters_rejects_deferred_type():
    hidden = HiddenParameterModel(type="hidden", name="h", value=None)
    with pytest.raises(AssertionError):
        assert_yaml_v1_parameters([hidden])


def test_assert_yaml_v1_parameters_walks_nested_groups():
    hidden = HiddenParameterModel(type="hidden", name="h", value=None)
    repeat = RepeatParameterModel(type="repeat", name="r", parameters=[hidden], min=None, max=None)
    with pytest.raises(AssertionError):
        assert_yaml_v1_parameters([repeat])


def test_authoring_view_drops_tests():
    assert "tests" not in UserToolSourceAuthoringView.model_fields
    assert "tests" in UserToolSource.model_fields
    assert issubclass(UserToolSource, UserToolSourceAuthoringView)


def test_collection_discovery_only_requires_pattern():
    """A discovery descriptor should validate from just a `pattern`; the boilerplate
    attributes default to the XML parser's values (visible=False, recurse=False,
    sort_key=filename, sort_comp=lexical, discover_via=pattern). Requiring all of
    them made `discover_datasets` nearly impossible to author by hand."""
    from galaxy.tool_util_models.tool_outputs import (
        FilePatternDatasetCollectionDescription,
        IncomingToolOutputCollection,
    )

    out = IncomingToolOutputCollection.model_validate(
        {
            "type": "collection",
            "name": "seqs",
            "collection_type": "list",
            "discover_datasets": [{"pattern": "split_.*\\.fasta", "format": "fasta"}],
        }
    )
    assert out.discover_datasets is not None
    d = out.discover_datasets[0]
    assert isinstance(d, FilePatternDatasetCollectionDescription)
    assert d.discover_via == "pattern"
    assert (d.visible, d.assign_primary_output, d.recurse, d.match_relative_path) == (False, False, False, False)
    assert (d.sort_key, d.sort_comp) == ("filename", "lexical")


def test_collection_discovery_rejects_underspecified_descriptors():
    """An under-specified or typo'd discovery descriptor must error -- it must NOT
    silently resolve to tool_provided_metadata (which lints clean but, with no
    galaxy.json written, collects nothing). `discover_via` is required on the metadata
    arm and `extra="forbid"` catches typos; explicit pattern / tool_provided_metadata
    forms still validate."""
    from galaxy.tool_util_models.tool_outputs import (
        FilePatternDatasetCollectionDescription,
        IncomingToolOutputCollection,
        ToolProvidedMetadataDatasetCollection,
    )

    def first(descriptor):
        out = IncomingToolOutputCollection.model_validate(
            {"type": "collection", "name": "o", "collection_type": "list", "discover_datasets": [descriptor]}
        )
        assert out.discover_datasets is not None
        return out.discover_datasets[0]

    # Explicit forms resolve to the right arm.
    assert isinstance(first({"pattern": "x"}), FilePatternDatasetCollectionDescription)
    assert isinstance(first({"discover_via": "tool_provided_metadata"}), ToolProvidedMetadataDatasetCollection)

    # Under-specified / typo'd descriptors error instead of becoming tool_provided_metadata.
    for bad in ({}, {"format": "fasta"}, {"patern": "x"}):
        with pytest.raises(ValidationError):
            first(bad)


def test_user_tool_output_schema_only_publishes_file_outputs():
    output_schema = UserToolSource.model_json_schema()["properties"]["outputs"]["items"]
    assert set(output_schema["discriminator"]["mapping"]) == {"collection", "data"}


@pytest.mark.parametrize("output_type", ["data", "collection"])
def test_user_tool_outputs_reject_unknown_fields(output_type):
    output = {
        "type": output_type,
        "name": "results",
        "unexpected": True,
    }
    if output_type == "data":
        output["from_work_dir"] = "results"
    else:
        output["collection_type"] = "list"
        output["discover_datasets"] = [{"pattern": ".+"}]

    with pytest.raises(ValidationError, match="extra_forbidden"):
        UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "name": "Unknown output field tool",
                "version": "0.1.0",
                "container": "busybox",
                "shell_command": "true",
                "inputs": [],
                "outputs": [output],
            }
        )


@pytest.mark.parametrize("output_type", ["data", "collection"])
def test_user_tools_reject_tool_provided_metadata_discovery(output_type):
    output = {
        "type": output_type,
        "name": "results",
        "discover_datasets": [{"discover_via": "tool_provided_metadata"}],
    }
    if output_type == "collection":
        output["collection_type"] = "list"

    with pytest.raises(ValidationError):
        UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "name": "Unsafe metadata discovery tool",
                "version": "0.1.0",
                "container": "busybox",
                "shell_command": "true",
                "inputs": [],
                "outputs": [output],
            }
        )


def test_internal_output_schema_retains_scalar_and_rules_outputs():
    adapter: TypeAdapter[Any] = TypeAdapter(ToolOutput)
    mapping = adapter.json_schema()["discriminator"]["mapping"]
    assert set(mapping) == {"boolean", "collection", "data", "float", "integer", "text"}
    collection = adapter.validate_python(
        {
            "type": "collection",
            "name": "results",
            "hidden": False,
            "collection_type_from_rules": "rules",
        }
    )
    assert collection.collection_type_from_rules == "rules"


@pytest.mark.parametrize("output_type", ["data", "collection"])
def test_general_incoming_outputs_retain_tool_provided_metadata_discovery(output_type):
    output = {
        "type": output_type,
        "name": "results",
        "discover_datasets": [{"discover_via": "tool_provided_metadata"}],
    }
    parsed: Any = TypeAdapter(IncomingToolOutput).validate_python(output)
    assert parsed.discover_datasets
    assert parsed.discover_datasets[0].discover_via == "tool_provided_metadata"


def test_user_tool_output_attributes_publish_complete_examples_and_validate():
    definitions = UserToolSource.model_json_schema()["$defs"]
    expected_usage_fields = {
        "IncomingUserToolOutputCollection": ["collection_type", "collection_type_source", "structured_like"],
        "IncomingUserToolOutputDataset": [
            "label",
            "format",
            "format_source",
            "metadata_source",
            "from_work_dir",
            "precreate_directory",
        ],
    }
    for definition_name, expected_fields in expected_usage_fields.items():
        definition = definitions[definition_name]
        assert all(property_schema.get("description") for property_schema in definition["properties"].values())
        usage_examples = definition["x-usage-examples"]
        assert [example["field"] for example in usage_examples] == expected_fields
        for example in usage_examples:
            field_name = example["field"]
            assert example["description"].startswith(f"`{field_name}` can be used")
            assert field_name in example["definition"]["outputs"][0]
            tool = UserToolSource.model_validate(
                {
                    "class": "GalaxyUserTool",
                    "id": "output-attribute-example",
                    "name": "Output attribute example",
                    "version": "0.1.0",
                    "container": "docker.io/library/busybox:1.37",
                    **example["definition"],
                }
            )
            assert lint_user_tool_source(tool) == []

    data_usage_examples = {
        example["field"]: example for example in definitions["IncomingUserToolOutputDataset"]["x-usage-examples"]
    }
    assert data_usage_examples["format_source"]["definition"]["inputs"][0]["name"] == "reads"
    assert data_usage_examples["format_source"]["definition"]["outputs"][0]["format_source"] == "reads"
    assert data_usage_examples["metadata_source"]["definition"]["inputs"][0]["name"] == "intervals"
    assert data_usage_examples["metadata_source"]["definition"]["outputs"][0]["metadata_source"] == "intervals"

    tool = UserToolSource.model_validate(
        {
            "class": "GalaxyUserTool",
            "name": "Preserve formats and metadata",
            "version": "0.1.0",
            "container": "busybox",
            "shell_command": "true",
            "inputs": [
                {"name": "reads", "type": "data", "multiple": True},
                {"name": "intervals", "type": "data", "format": ["interval"]},
            ],
            "outputs": [
                {"name": "filtered_reads", "type": "data", "format_source": "reads", "from_work_dir": "reads"},
                {
                    "name": "filtered_intervals",
                    "type": "data",
                    "format": "interval",
                    "metadata_source": "intervals",
                    "from_work_dir": "intervals",
                },
            ],
        }
    )
    format_output = tool.outputs[0]
    metadata_output = tool.outputs[1]
    assert isinstance(format_output, IncomingUserToolOutputDataset)
    assert isinstance(metadata_output, IncomingUserToolOutputDataset)
    assert format_output.format_source == "reads"
    assert metadata_output.metadata_source == "intervals"


def test_collection_and_discovery_fields_publish_authoring_help():
    definitions = UserToolSource.model_json_schema()["$defs"]
    collection_properties = definitions["IncomingUserToolOutputCollection"]["properties"]

    assert "collection_type_from_rules" not in collection_properties
    for field_name in ("collection_type", "collection_type_source", "structured_like", "discover_datasets"):
        assert collection_properties[field_name].get("description"), field_name

    assert "ToolProvidedMetadataDatasetCollection" not in definitions
    for definition_name in ("FilePatternDatasetCollectionDescription",):
        for field_name, field_schema in definitions[definition_name]["properties"].items():
            if field_name != "type":
                assert field_schema.get("description"), f"{definition_name}.{field_name}"


def test_user_tool_output_source_accepts_top_level_data_parameter():
    tool = UserToolSource.model_validate(
        {
            "class": "GalaxyUserTool",
            "name": "Preserve formats and metadata",
            "version": "0.1.0",
            "container": "busybox",
            "shell_command": "true",
            "inputs": [{"name": "reads", "type": "data", "format": ["txt"]}],
            "outputs": [
                {
                    "name": "filtered_reads",
                    "type": "data",
                    "format_source": "reads",
                    "metadata_source": "reads",
                    "from_work_dir": "filtered_reads",
                }
            ],
        }
    )
    output = tool.outputs[0]
    assert isinstance(output, IncomingUserToolOutputDataset)
    assert output.format_source == "reads"
    assert output.metadata_source == "reads"


def test_parameter_fields_publish_purpose_oriented_authoring_help():
    definitions = UserToolSource.model_json_schema()["$defs"]
    mapping = definitions["YamlGalaxyToolParameter"]["discriminator"]["mapping"]
    for reference in mapping.values():
        definition_name = reference.rsplit("/", 1)[-1]
        for field_name, field_schema in definitions[definition_name]["properties"].items():
            assert field_schema.get("description"), f"{definition_name}.{field_name}"


def test_user_tool_collection_rejects_rules_only_collection_type_source():
    with pytest.raises(ValidationError):
        UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "name": "Rules output tool",
                "version": "0.1.0",
                "container": "busybox",
                "shell_command": "mkdir output",
                "outputs": [
                    {
                        "type": "collection",
                        "name": "output",
                        "collection_type_from_rules": "rules",
                        "discover_datasets": [{"pattern": "(?P<name>.+)"}],
                    }
                ],
            }
        )


def test_validator_fields_publish_detailed_authoring_help():
    definitions = UserToolSource.model_json_schema()["$defs"]
    for definition_name in (
        "RegexParameterValidatorModel",
        "InRangeParameterValidatorModel",
        "LengthParameterValidatorModel",
        "EmptyFieldParameterValidatorModel",
        "NoOptionsParameterValidatorModel",
    ):
        definition = definitions[definition_name]
        assert definition.get("description")
        for field_name, field_schema in definition["properties"].items():
            assert field_schema.get("description"), f"{definition_name}.{field_name}"
        parameter_example = definition["x-parameter-example"]
        tool = UserToolSource.model_validate(
            {
                "class": "GalaxyUserTool",
                "id": "validator-example",
                "name": "Validator example",
                "version": "0.1.0",
                "container": "docker.io/library/busybox:1.37",
                "shell_command": "true",
                "inputs": [parameter_example],
                "outputs": [],
            }
        )
        assert lint_user_tool_source(tool) == []


def test_authoring_view_round_trips_to_user_tool_source():
    view = UserToolSourceAuthoringView.model_validate(CAT_USER_DEFINED)
    tool = UserToolSource.model_validate(view.model_dump(by_alias=True))
    assert isinstance(tool, UserToolSource)
    assert tool.id == view.id
    assert tool.tests is None


def test_published_tool_source_schema_has_no_xml_only_leaks():
    raw = UserToolSource.model_json_schema()
    # Collect all property names across every $defs entry and the top level.
    all_property_names: set = set()
    for defn in raw.get("$defs", {}).values():
        all_property_names.update(defn.get("properties", {}).keys())
    all_property_names.update(raw.get("properties", {}).keys())
    leaks = [bad for bad in _BLACKLIST_SUBSTRINGS if bad in all_property_names]
    assert not leaks, f"XML-only fields leaked into published schema: {leaks}"


def test_data_param_accepts_format_alias():
    m = DataParameterModel(type="data", name="x", format=["txt", "tabular"])
    assert m.extensions == ["txt", "tabular"]


def test_data_param_accepts_extensions_name():
    m = DataParameterModel(type="data", name="x", extensions=["bam"])
    assert m.extensions == ["bam"]


def test_data_param_default_extensions():
    m = DataParameterModel(type="data", name="x")
    assert m.extensions == ["data"]


def test_data_param_serializes_as_extensions():
    dumped = DataParameterModel(type="data", name="x", format=["txt"]).model_dump()
    assert "extensions" in dumped
    assert "format" not in dumped
    assert dumped["extensions"] == ["txt"]


def test_data_param_rejects_both_format_and_extensions():
    with pytest.raises(ValidationError):
        DataParameterModel(type="data", name="x", extensions=["a"], format=["b"])


def test_data_collection_param_accepts_format_alias():
    m = DataCollectionParameterModel(type="data_collection", name="c", format=["bam"], value=None)
    assert m.extensions == ["bam"]


def test_data_collection_param_serializes_as_extensions():
    dumped = DataCollectionParameterModel(type="data_collection", name="c", format=["bam"], value=None).model_dump()
    assert "extensions" in dumped
    assert "format" not in dumped


def test_data_collection_param_rejects_both_format_and_extensions():
    with pytest.raises(ValidationError):
        DataCollectionParameterModel(type="data_collection", name="c", extensions=["a"], format=["b"], value=None)
