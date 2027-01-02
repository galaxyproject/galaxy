import json
import logging
from collections.abc import MutableMapping
from copy import deepcopy
from typing import (
    Any,
    cast,
)

import packaging.version
from pydantic import TypeAdapter

from galaxy.tool_util.deps import requirements
from galaxy.tool_util.parameters.convert import _select_which_when
from galaxy.tool_util.parameters.factory import input_models_for_tool_source
from galaxy.tool_util.parameters.state import TestCaseJsonToolState
from galaxy.tool_util.parameters.visitor import validate_explicit_conditional_test_value
from galaxy.tool_util.parser.util import (
    DEFAULT_DECOMPRESS,
    DEFAULT_DELTA,
    DEFAULT_DELTA_FRAC,
    DEFAULT_SORT,
    ParseException,
)
from galaxy.tool_util.runtime_environment import parse_runtime_environment_variables
from galaxy.tool_util_models import UserToolSource
from galaxy.tool_util_models.parameter_validators import AnyValidatorModel
from galaxy.tool_util_models.parameters import (
    DiscriminatorType,
    ToolParameterBundle,
    ToolParameterBundleModel,
    ToolParameterT,
)
from galaxy.tool_util_models.testing_types import (
    AssertionDict,
    AssertionList,
    DirectCredential,
)
from galaxy.tool_util_models.tool_outputs import lift_legacy_collection_structure
from galaxy.tool_util_models.tool_source import (
    Citation,
    HelpContent,
    JsonTestCollectionDefDict,
    XrefDict,
    YamlTemplateConfigFile,
)
from galaxy.tool_util_models.yaml_parameters import YamlReferenceDataParameter
from galaxy.util import (
    Element,
    listify,
)
from .interface import (
    DynamicOptions,
    InputSource,
    PageSource,
    PagesSource,
    ToolSource,
    ToolSourceTest,
    ToolSourceTestInputs,
    ToolSourceTests,
)
from .output_actions import ToolOutputActionApp
from .output_collection_def import dataset_collector_descriptions_from_output_dict
from .output_objects import (
    ToolOutput,
    ToolOutputCollection,
    ToolOutputCollectionStructure,
)
from .parameter_validators import parse_dict_validators
from .stdio import error_on_exit_code
from .util import is_dict

log = logging.getLogger(__name__)

# The parser honours more root keys than the user-defined tool schema allows
# (``command``, ``base_command``, ``runtime_version``, ``entry_points``, ...),
# some of which reach Cheetah or a different tool class, so a user-defined
# tool may only carry the keys its schema defines.
USER_TOOL_ROOT_KEYS = frozenset(field.alias or name for name, field in UserToolSource.model_fields.items())
# Input keys whose values Galaxy evaluates as Python.
TRUSTED_ONLY_INPUT_KEYS = ("dynamic_options",)


class UntrustedToolSourceError(ValueError):
    """A user-defined tool uses a key that only admin-installed tools may set."""


class YamlToolSource(ToolSource):
    language = "yaml"

    def __init__(self, root_dict: dict, source_path=None):
        self.root_dict = root_dict
        self._source_path = source_path
        self._macro_paths: list[str] = []
        if not self.trusted and (unsupported := sorted(set(root_dict) - USER_TOOL_ROOT_KEYS)):
            raise UntrustedToolSourceError(f"User-defined tools may not set {', '.join(unsupported)}.")

    @property
    def trusted(self) -> bool:
        return self.parse_class() != "GalaxyUserTool"

    @property
    def source_path(self):
        return self._source_path

    def parse_class(self):
        return self.root_dict.get("class")

    def allows_tool_provided_metadata(self) -> bool:
        return self.parse_class() in (None, "GalaxyTool")

    def is_yaml_origin(self) -> bool:
        return self.parse_class() in ("GalaxyTool", "GalaxyUserTool")

    def parse_tool_type(self):
        return self.root_dict.get("tool_type")

    def parse_tool_module(self) -> tuple[str, str] | None:
        # This should not be settable for user defined tools - placing this here to
        # ensure this. If we want to implement tool modules for YAML tools in the future
        # ensure class is not GalaxyUserTool.
        return None

    def parse_id(self):
        return self.root_dict.get("id")

    def parse_version(self) -> str | None:
        version_raw = self.root_dict.get("version")
        return str(version_raw) if version_raw is not None else None

    def parse_name(self) -> str:
        rval = self.root_dict.get("name") or self.parse_id()
        assert rval
        return str(rval)

    def parse_description(self) -> str:
        return self.root_dict.get("description") or ""

    def parse_icon(self) -> str | None:
        icon_elem = self.root_dict.get("icon", {})
        return icon_elem.get("src") if icon_elem is not None else None

    def parse_edam_operations(self) -> list[str]:
        return self.root_dict.get("edam_operations") or []

    def parse_edam_topics(self) -> list[str]:
        return self.root_dict.get("edam_topics") or []

    def parse_xrefs(self) -> list[XrefDict]:
        xrefs = self.root_dict.get("xrefs") or []
        return [XrefDict(value=xref["value"], type=xref["type"]) for xref in xrefs if xref["type"]]

    def parse_creator(self) -> list[dict[str, Any]]:
        return self.root_dict.get("creator") or []

    def parse_funding(self) -> list[dict[str, Any]]:
        return [{"class": "Grant", **grant} for grant in self.root_dict.get("funding") or []]

    def parse_sanitize(self):
        return self.root_dict.get("sanitize", True)

    def parse_display_interface(self, default):
        return self.root_dict.get("display_interface", default)

    def parse_require_login(self, default):
        return self.root_dict.get("require_login", default)

    def parse_command(self):
        return self.root_dict.get("command")

    def parse_expression(self):
        return self.root_dict.get("expression")

    def parse_shell_command(self) -> str | None:
        return self.root_dict.get("shell_command")

    def parse_base_command(self) -> list[str] | None:
        """Return string containing script entrypoint."""
        return listify(self.root_dict.get("base_command"))

    def parse_arguments(self) -> list[str] | None:
        return self.root_dict.get("arguments")

    def parse_environment_variables(self):
        return []

    def parse_template_configfiles(self):
        return [YamlTemplateConfigFile(**config) for config in self.root_dict.get("configfiles") or []]

    def parse_interpreter(self):
        return self.root_dict.get("interpreter")

    def parse_version_command(self):
        return self.root_dict.get("runtime_version", {}).get("command", None)

    def parse_version_command_interpreter(self):
        return self.root_dict.get("runtime_version", {}).get("interpreter", None)

    def parse_runtime_environment_variables(self, *, strict: bool = True):
        return parse_runtime_environment_variables(
            self.root_dict.get("runtime_environment_variables", []),
            strict=strict,
        )

    def parse_requirements(self):
        mixed_requirements = self.root_dict.get("requirements") or []
        if self.parse_class() == "GalaxyUserTool":
            if not isinstance(mixed_requirements, list) or not all(
                isinstance(requirement, dict) for requirement in mixed_requirements
            ):
                raise ParseException("User-defined tool requirements must be a list of mappings.")
            if any(requirement.get("type") == "container" for requirement in mixed_requirements):
                raise ParseException(
                    "Container requirements are not supported for user-defined tools; set the top-level container field."
                )
            # A stored tool carries the key with a null value and loads; only the key going missing is refused.
            if any(
                requirement.get("type") == "javascript" and "expression_lib" not in requirement
                for requirement in mixed_requirements
            ):
                raise ParseException("A javascript requirement of a user-defined tool must set expression_lib.")
        container = self.root_dict.get("container")
        containers = self.root_dict.get("containers")
        if container:
            if isinstance(container, str):
                container = {"identifier": container, "type": "docker", "explicit": True}
            containers = [container]
        elif containers:
            containers = containers
        else:
            containers = []
        return requirements.parse_requirements_from_lists(
            software_requirements=[r for r in mixed_requirements if r.get("type") == "package"],
            containers=containers,
            resource_requirements=[r for r in mixed_requirements if r.get("type") == "resource"],
            javascript_requirements=[r for r in mixed_requirements if r.get("type") == "javascript"],
            credentials=self.root_dict.get("credentials", []),
        )

    def parse_input_pages(self) -> PagesSource:
        # All YAML tools have only one page (feature is deprecated)
        page_source_class = CanonicalYamlPageSource if self.is_yaml_origin() else YamlPageSource
        page_source = page_source_class(self.root_dict.get("inputs", {}), trusted=self.trusted)
        return PagesSource([page_source], "cwl")

    def parse_strict_shell(self):
        # TODO: Add ability to disable this.
        return True

    def parse_stdio(self):
        return error_on_exit_code()

    def parse_help(self) -> HelpContent | None:
        help = self.root_dict.get("help")
        format = "markdown"
        if isinstance(help, dict):
            format = help.get("format", "markdown")
        if isinstance(help, str):
            return HelpContent(format=format, content=help)
        elif help and "content" in help:
            return HelpContent(format=format, content=help["content"])
        else:
            return None

    def parse_outputs(self, app: ToolOutputActionApp | None):
        outputs = deepcopy(self.root_dict.get("outputs", []))
        if isinstance(outputs, MutableMapping):
            for name, output_dict in outputs.items():
                output_dict["name"] = name
            outputs = outputs.values()

        output_defs = []
        output_collection_defs = []
        for output_dict in outputs:
            output_type = output_dict.get("type", "data")
            name = output_dict["name"]
            if output_type == "data":
                output_defs.append(self._parse_output(app, name, output_dict))
            elif output_type == "collection":
                output_collection_defs.append(self._parse_output_collection(app, name, output_dict))
            else:
                message = f"Unknown output_type [{output_type}] encountered."
                raise Exception(message)
        outputs = {}
        for output in output_defs:
            outputs[output.name] = output
        output_collections = {}
        for output in output_collection_defs:
            output_collections[output.name] = output
            outputs[output.name] = output

        return outputs, output_collections

    def _parse_output(self, app, name, output_dict):
        output = ToolOutput.from_dict(name, output_dict, app=app)
        return output

    def _parse_output_collection(self, tool, name, output_dict):
        # YamlToolSource bypasses the pydantic UserToolSource model (see
        # Toolbox.dynamic_tool_to_tool), so the legacy ``structure:`` wrapper
        # has to be lifted here too — not just in the model_validator.
        output_dict = lift_legacy_collection_structure(output_dict)
        name = output_dict.get("name")
        label = output_dict.get("label")
        default_format = output_dict.get("format", "data")
        collection_type = output_dict.get("collection_type", None)
        # XML tools spell this ``type_source``; the pydantic UDT model spells it
        # ``collection_type_source``. Accept both so the parser is shape-agnostic.
        collection_type_source = output_dict.get("collection_type_source") or output_dict.get("type_source", None)
        structured_like = output_dict.get("structured_like", None)
        inherit_format = False
        inherit_metadata = False
        if structured_like:
            inherit_format = output_dict.get("inherit_format", None)
            inherit_metadata = output_dict.get("inherit_metadata", None)
        default_format_source = output_dict.get("format_source", None)
        default_metadata_source = output_dict.get("metadata_source", None)
        filters = []
        dataset_collector_descriptions = dataset_collector_descriptions_from_output_dict(output_dict)

        structure = ToolOutputCollectionStructure(
            collection_type=collection_type,
            collection_type_source=collection_type_source,
            structured_like=structured_like,
            dataset_collector_descriptions=dataset_collector_descriptions,
        )
        output_collection = ToolOutputCollection(
            name,
            structure,
            label=label,
            filters=filters,
            default_format=default_format,
            inherit_format=inherit_format,
            inherit_metadata=inherit_metadata,
            default_format_source=default_format_source,
            default_metadata_source=default_metadata_source,
        )
        return output_collection

    def parse_tests_to_dict(self) -> ToolSourceTests:
        tests: list[ToolSourceTest] = []
        rval: ToolSourceTests = dict(tests=tests)

        raw_tests = deepcopy(self.root_dict.get("tests") or [])
        for i, test_dict in enumerate(raw_tests):
            inputs = test_dict.get("inputs", {})
            state = TestCaseJsonToolState(inputs)
            parameters = self._parse_parameters()
            if not test_dict.get("expect_failure", False):
                # tests expecting failure may supply values the tool rejects
                state.validate(parameters, name=f"test case json {i}")

            flat_inputs: dict[str, Any] = {}
            self._flatten_parameters(inputs, parameters, flat_inputs=flat_inputs)
            test_dict["inputs"] = flat_inputs
            parsed_test = _parse_test(i, test_dict)
            tests.append(parsed_test)

        return rval

    def _flatten_parameters(
        self, test_dict: dict[str, Any], input_models: ToolParameterBundle, flat_inputs, prefix=None
    ):
        for parameter in input_models.parameters:
            self._flatten_parameter(test_dict, parameter, flat_inputs, prefix=prefix)

    def _flatten_parameter(self, test_dict: dict[str, Any], parameter: ToolParameterT, flat_inputs, prefix=None):
        name = parameter.name
        if prefix:
            flat_name = f"{prefix}|{name}"
        else:
            flat_name = name

        if parameter.parameter_type == "gx_conditional":
            if name not in test_dict:
                test_dict[name] = {}

            raw_conditional_state = test_dict[name]
            assert isinstance(raw_conditional_state, dict)
            conditional_state = cast(dict[str, Any], raw_conditional_state)

            test_parameter = parameter.test_parameter
            test_parameter_name = test_parameter.name

            explicit_test_value: DiscriminatorType | None = (
                conditional_state[test_parameter_name] if test_parameter_name in conditional_state else None
            )
            test_value = validate_explicit_conditional_test_value(test_parameter_name, explicit_test_value)
            when = _select_which_when(parameter, test_value, conditional_state)
            self._flatten_parameter(conditional_state, test_parameter, flat_inputs, prefix=flat_name)
            self._flatten_parameters(conditional_state, when, flat_inputs, prefix=flat_name)
        elif parameter.parameter_type == "gx_repeat":
            if name not in test_dict:
                test_dict[name] = []
            repeat_instances = cast(list[dict[str, Any]], test_dict[name])
            if parameter.min:
                while len(repeat_instances) < parameter.min:
                    repeat_instances.append({})

            for i, instance_state in enumerate(repeat_instances):
                if prefix:
                    instance_prefix = f"{prefix}|{name}_{i}"
                else:
                    instance_prefix = f"{name}_{i}"

                self._flatten_parameters(instance_state, parameter, flat_inputs, prefix=instance_prefix)

        else:
            if name in test_dict:
                flat_inputs[flat_name] = test_dict[name]

    def _parse_parameters(self) -> ToolParameterBundleModel:
        parameter_bundle = input_models_for_tool_source(self)
        return parameter_bundle

    def parse_profile(self) -> str:
        # str(): YAML/JSON tool sources (and UserToolSource) carry ``profile`` as a
        # number (e.g. 24.2), but callers -- the linters' ``Version(profile)`` -- need
        # a string. The ``-> str`` annotation was previously violated for numeric input.
        return str(self.root_dict.get("profile") or "24.2")

    def parse_license(self) -> str | None:
        return self.root_dict.get("license")

    def parse_citations(self) -> list[Citation]:
        citations: list[Citation] = []
        raw_citations = self.root_dict.get("citations")
        if raw_citations is None:
            return citations
        if not isinstance(raw_citations, list):
            self._skip_invalid_citation(ParseException("Tool citations must be a list."))
            return citations
        for citation in raw_citations:
            try:
                citations.append(Citation(type=citation["type"], content=citation["content"].strip()))
            except Exception as e:
                self._skip_invalid_citation(e)
        return citations

    def _skip_invalid_citation(self, error: Exception) -> None:
        # Same as for XML tools: only fatal for tools targeting 26.1+.
        if packaging.version.Version(self.parse_profile()) >= packaging.version.Version("26.1"):
            raise error
        log.warning(
            "Tool '%s' has an invalid citation that will be skipped: %s", self._source_path or self.parse_id(), error
        )

    def parse_interactivetool(self):
        return self.root_dict.get("entry_points", [])

    def parse_python_template_version(self):
        python_template_version = self.root_dict.get("python_template_version")
        if python_template_version is not None:
            python_template_version = packaging.version.Version(python_template_version)
        return python_template_version

    def to_string(self):
        # TODO: Unit test for dumping/restoring
        return json.dumps(self.root_dict, ensure_ascii=False, sort_keys=False)


def __parse_test_inputs(i: int, test_inputs: list | dict) -> ToolSourceTestInputs:
    inputs: list = test_inputs if isinstance(test_inputs, list) else []
    if isinstance(test_inputs, dict):
        for key, value in test_inputs.items():
            inputs.append({"name": key, "value": value, "attributes": {}})
    for input in inputs:
        if is_dict(input["value"]) and "class" in input["value"] and input["value"]["class"] == "Collection":
            collection_def = cast(JsonTestCollectionDefDict, input["value"])
            attrib = input.setdefault("attributes", {})
            attrib["collection"] = collection_def

    return cast(ToolSourceTestInputs, inputs)


def _parse_test(i: int, test_dict: dict) -> ToolSourceTest:
    test_dict["inputs"] = __parse_test_inputs(i, deepcopy(test_dict["inputs"]))
    outputs = test_dict.get("outputs") or {}

    new_outputs = []
    if is_dict(outputs):
        for key, value in outputs.items():
            if is_dict(value):
                attributes = value
                file = attributes.get("file")
            else:
                file = value
                attributes = {}
            new_outputs.append({"name": key, "value": file, "attributes": attributes})
    else:
        for output in outputs:
            name = output["name"]
            value = output.get("file", None)
            attributes = output
            new_outputs.append({"name": name, "value": value, "attributes": attributes})

    for output in new_outputs:
        attributes = output["attributes"]
        defaults = {
            "compare": "diff",
            "lines_diff": 0,
            "delta": DEFAULT_DELTA,
            "delta_frac": DEFAULT_DELTA_FRAC,
            "sort": DEFAULT_SORT,
            "decompress": DEFAULT_DECOMPRESS,
        }
        # TODO
        attributes["extra_files"] = []
        # TODO
        attributes["metadata"] = {}
        assert_list = __to_test_assert_list(attributes.get("asserts", []))
        attributes["assert_list"] = assert_list
        _ensure_has(attributes, defaults)

    test_dict["outputs"] = new_outputs
    # TODO: implement output collections for YAML tools.
    test_dict["output_collections"] = []
    test_dict["command"] = __to_test_assert_list(test_dict.get("command", []))
    test_dict["stdout"] = __to_test_assert_list(test_dict.get("stdout", []))
    test_dict["stderr"] = __to_test_assert_list(test_dict.get("stderr", []))
    test_dict["expect_exit_code"] = test_dict.get("expect_exit_code", None)
    test_dict["expect_failure"] = test_dict.get("expect_failure", False)
    test_dict["expect_test_failure"] = test_dict.get("expect_test_failure", False)
    test_dict["value_state_representation"] = "test_case_json"
    test_dict["credentials"] = __parse_credentials_yaml(test_dict.get("credentials", None))
    return cast(ToolSourceTest, test_dict)


_direct_credential_adapter: TypeAdapter = TypeAdapter(list[DirectCredential])


def __parse_credentials_yaml(credentials_data) -> list[DirectCredential] | None:
    """
    Parse credentials from YAML test definition.

    Supports both list and dict formats:
    - List: [{name: "cred1", variables: [...], secrets: [...]}]
    - Dict: {cred1: {variables: [...], secrets: []}}
    """
    if not credentials_data:
        return None

    # Normalise both dict and list formats into a flat list of raw dicts.
    if is_dict(credentials_data):
        # {name: {variables: [], secrets: []}} → [{name: ..., variables: [], secrets: []}]
        raw_list = [{"name": name, **cred_data} for name, cred_data in credentials_data.items()]
    else:
        raw_list = list(credentials_data)

    return _direct_credential_adapter.validate_python(raw_list)


def to_test_assert_list(assertions) -> AssertionList:
    assertions = assertions or []

    def expand_dict_form(item):
        key, value = item
        new_value = value.copy()
        new_value["that"] = key
        return new_value

    if is_dict(assertions):
        assertions = map(expand_dict_form, assertions.items())

    assert_list: list[AssertionDict] = []
    for assertion in assertions:
        # TODO: not handling nested assertions correctly,
        # not sure these are used though.
        if "that" not in assertion:
            new_assertion = {}
            for assertion_key, assertion_value in assertion.items():
                new_assertion["that"] = assertion_key
                new_assertion.update(assertion_value)
            assertion = new_assertion
        children = assertion.pop("asserts", assertion.pop("children", []))
        # if there are no nested assertions then children should be []
        # but to_test_assert_list would return None
        if children:
            children = to_test_assert_list(children)
        assert_dict: AssertionDict = dict(
            tag=assertion["that"],
            attributes=assertion,
            children=children,
        )
        assert_list.append(assert_dict)

    return assert_list or None  # XML variant is None if no assertions made


# Planemo depends on this and was never updated unfortunately.
# https://github.com/galaxyproject/planemo/blob/master/planemo/test/_check_output.py
__to_test_assert_list = to_test_assert_list


class YamlPageSource(PageSource):
    def __init__(self, inputs_list, trusted: bool = True):
        self.inputs_list = inputs_list
        self.trusted = trusted

    def parse_input_sources(self):
        return [self._input_source(input_dict) for input_dict in self.inputs_list]

    def _input_source(self, input_dict) -> "YamlInputSource":
        return YamlInputSource(input_dict, trusted=self.trusted)


class YamlInputSource(InputSource):
    def __init__(self, input_dict, trusted: bool = True):
        self.input_dict = input_dict
        self.trusted = trusted
        if not trusted and (keys := [key for key in TRUSTED_ONLY_INPUT_KEYS if key in input_dict]):
            raise UntrustedToolSourceError(f"Input parameters of user-defined tools may not set {', '.join(keys)}.")

    def get(self, key, default=None):
        return self.input_dict.get(key, default)

    def get_bool(self, key, default):
        return self.input_dict.get(key, default)

    def get_bool_or_none(self, key, default):
        return self.input_dict.get(key, default)

    def _page_source(self, inputs_list) -> YamlPageSource:
        return YamlPageSource(inputs_list, trusted=self.trusted)

    def _input_source(self, input_dict) -> "YamlInputSource":
        return YamlInputSource(input_dict, trusted=self.trusted)

    def parse_input_type(self):
        input_type = self.input_dict["type"]
        if input_type == "repeat":
            return "repeat"
        elif input_type == "conditional":
            return "conditional"
        else:
            return "param"

    def parse_extensions(self):
        extensions = self.input_dict.get("extensions")
        if not extensions:
            format_raw = self.get("format", "data")
            if isinstance(format_raw, str):
                extensions = format_raw.split(",")
            else:
                extensions = format_raw
        return [ext.strip().lower() for ext in extensions]

    def parse_nested_inputs_source(self):
        assert self.parse_input_type() == "repeat"
        return self._page_source(self.input_dict["blocks"])

    def parse_test_input_source(self):
        test_dict = self.input_dict.get("test_parameter", None)
        assert test_dict is not None, "conditional must contain a `test_parameter` definition"
        return self._input_source(test_dict)

    def parse_when_input_sources(self):
        input_dict = self.input_dict

        sources = []
        if "when" in input_dict:
            for key, value in input_dict["when"].items():
                # casting to string because default value for BooleanToolParameter.legal_values is "true" / "false"
                # Unfortunate, but I guess that's ok for now?
                discriminator = "true" if key is True else "false" if key is False else key
                case_page_source = self._page_source(value)
                sources.append((discriminator, case_page_source))
        else:
            for value in input_dict.get("whens", []):
                key = value.get("discriminator")
                discriminator = "true" if key is True else "false" if key is False else key
                case_page_source = self._page_source(value["parameters"])
                sources.append((discriminator, case_page_source))
        return sources

    def parse_validators(self) -> list[AnyValidatorModel]:
        return parse_dict_validators(self.input_dict.get("validators", []), trusted=self.trusted)

    def parse_static_options(self) -> list[tuple[str, str, bool]]:
        static_options = []
        input_dict = self.input_dict
        for option in input_dict.get("options", {}):
            value = option.get("value")
            label = option.get("label", value)
            selected = option.get("selected", False)
            static_options.append((label, value, selected))
        return static_options

    def parse_default(self) -> dict[str, Any] | None:
        input_dict = self.input_dict
        default_def = input_dict.get("default", None)
        return default_def


class CanonicalYamlPageSource(YamlPageSource):
    def _input_source(self, input_dict) -> "CanonicalYamlInputSource":
        return _canonical_input_source(input_dict, self.trusted)


class YamlReferenceDataOptions(DynamicOptions):
    """A ``reference_data`` input's table, as the ``<options>`` element Galaxy's selects load."""

    def __init__(self, table: str):
        self._table = table

    def elem(self) -> Element:
        return Element("options", {"from_data_table": self._table})

    def get_dynamic_options_code(self) -> str | None:
        return None

    def get_data_table_name(self) -> str | None:
        return self._table

    def get_index_file_name(self) -> str | None:
        return None


class CanonicalYamlInputSource(YamlInputSource):
    """A GalaxyTool/GalaxyUserTool parameter: omitted ``optional`` and Boolean ``value`` mean False,
    and repeats and sections nest ``parameters``.

    Internally built dicts (e.g. workflow module forms) stay plain :class:`YamlInputSource`.
    """

    def parse_optional(self, default=None):
        return self.get_bool("optional", False)

    def parse_text_optional(self) -> tuple[bool, bool]:
        return self.parse_optional(), False

    def parse_boolean_default(self, default: bool | None, *, allow_none: bool = True) -> bool | None:
        # Only an explicit ``value: null`` yields None.
        return self.input_dict.get("value", False)

    def parse_input_type(self):
        if self.input_dict["type"] == "section":
            return "section"
        return super().parse_input_type()

    def parse_nested_inputs_source(self):
        input_type = self.parse_input_type()
        assert input_type in ("repeat", "section")
        return self._page_source(self.input_dict["parameters"])

    def _page_source(self, inputs_list) -> CanonicalYamlPageSource:
        return CanonicalYamlPageSource(inputs_list, trusted=self.trusted)

    def _input_source(self, input_dict) -> "CanonicalYamlInputSource":
        return _canonical_input_source(input_dict, self.trusted)


class CanonicalYamlReferenceDataInputSource(CanonicalYamlInputSource):
    """A GalaxyTool/GalaxyUserTool ``reference_data`` parameter, validated by its authoring model."""

    def __init__(self, input_dict: dict[str, Any], trusted: bool = True) -> None:
        self._reference_data = YamlReferenceDataParameter.model_validate(input_dict)
        # Raw-dict readers (e.g. SelectToolParameter) see the model's coerced values.
        super().__init__(self._reference_data.model_dump(by_alias=True, exclude_unset=True), trusted=trusted)

    def parse_reference_data(self) -> YamlReferenceDataParameter:
        return self._reference_data

    def parse_dynamic_options(self) -> YamlReferenceDataOptions:
        return YamlReferenceDataOptions(self._reference_data.table)


def _canonical_input_source(input_dict: dict[str, Any], trusted: bool) -> CanonicalYamlInputSource:
    if input_dict.get("type") == "reference_data":
        return CanonicalYamlReferenceDataInputSource(input_dict, trusted=trusted)
    return CanonicalYamlInputSource(input_dict, trusted=trusted)


def _ensure_has(dict, defaults):
    for key, value in defaults.items():
        if key not in dict:
            dict[key] = value
