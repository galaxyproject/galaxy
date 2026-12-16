# Documented profile changes not covered.
# - Allow invalid values. @mvdbeek any clue what to say here. The PR is here:
# - https://github.com/galaxyproject/galaxy/pull/6264
#
# I don't want to declare these TODO but somethings could be more percise.
# - We could inspect the XML source and tell when tools are using galaxy.json and improve
#   the messaging on 17.09 for that. We can't be absolutely sure these would or would not be
#   problems but we can be more confident they might be.
# - Ditto for $HOME and the 18.01 migration.
from json import loads
from typing import (
    Any,
    cast,
    Literal,
    NotRequired,
)

from typing_extensions import (
    TypedDict,
)

from galaxy.tool_util.linters._util import (
    InputReferences,
    param_name,
    writes_galaxy_json,
)
from galaxy.tool_util.parameters.case import validate_test_cases_for_tool_source
from galaxy.tool_util.parser.factory import get_tool_source
from galaxy.tool_util.parser.output_objects import tool_requests_provided_metadata
from galaxy.tool_util.parser.xml import (
    parse_citation_elem,
    XmlToolSource,
)
from galaxy.util import (
    Element,
    string_as_bool,
)
from galaxy.util.resources import resource_string

TOOL_TOO_NEW = "Target tool has a profile that is too new, consider upgrading this script for the latest advice."
TARGET_TOO_NEW = (
    "Target upgrade version is too new for this script, consider upgrading this script for the latest advice."
)

# Formats in the sample datatypes_conf.xml whose delimiter metadata can be something other than a tab.
NON_TAB_DELIMITED_FORMATS = frozenset(("csv", "dta", "dta2d", "edta", "feff", "gds", "geocsv", "mtx", "sp"))

TYPE_LEVEL = Literal["must_fix", "consider", "ready", "info"]


class AdviceCode(TypedDict):
    name: str
    level: TYPE_LEVEL
    message: str
    niche: NotRequired[bool]
    url: NotRequired[str]


upgrade_codes_json = resource_string(__name__, "upgrade_codes.json")
upgrade_codes_by_name: dict[str, AdviceCode] = {}

for name, upgrade_object in loads(upgrade_codes_json).items():
    upgrade_object["name"] = name
    upgrade_codes_by_name[name] = cast(AdviceCode, upgrade_object)


class Advice:
    advice_code: AdviceCode
    message: str | None

    def __init__(self, advice_code: AdviceCode, message: str | None):
        self.advice_code = advice_code
        self.message = message

    @property
    def url(self) -> str | None:
        return self.advice_code.get("url")

    @property
    def level(self) -> TYPE_LEVEL:
        return self.advice_code["level"]

    @property
    def niche(self) -> bool:
        return self.advice_code.get("niche", False)

    @property
    def advice_code_message(self) -> str:
        return self.advice_code["message"]

    def to_dict(self) -> dict[str, Any]:
        as_dict = cast(dict[str, Any], self.advice_code.copy())
        as_dict["advice_code_message"] = self.advice_code_message
        as_dict["message"] = self.message
        return as_dict


class AdviceCollection:
    _advice: list[Advice]

    def __init__(self):
        self._advice = []

    def add(self, code: str, message: str | None = None):
        self._advice.append(Advice(upgrade_codes_by_name[code], message))

    def to_list(self) -> list[Advice]:
        return self._advice


class ProfileMigration:
    """A class offering advice on upgrading a Galaxy tool between two profile versions."""

    from_version: str
    to_version: str

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        return None


class ProfileMigration16_04(ProfileMigration):
    from_version = "16.01"
    to_version = "16.04"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        interpreter = tool_source.parse_interpreter()
        if interpreter:
            advice_collection.add("16_04_fix_interpreter")
        else:
            advice_collection.add("16_04_ready_interpreter")
        advice_collection.add("16_04_consider_implicit_extra_file_collection")

        if _has_matching_xpath(tool_source, ".//data[@format = 'input']"):
            advice_collection.add("16_04_fix_output_format")

        if not _has_matching_xpath(tool_source, ".//stdio") and not _has_matching_xpath(
            tool_source, ".//command[@detect_errors]"
        ):
            advice_collection.add("16_04_exit_code")


class ProfileMigration17_09(ProfileMigration):
    from_version = "16.04"
    to_version = "17.09"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)

        outputs_el = tool_source._outputs_el
        if outputs_el is not None and outputs_el.get("`provided_metadata_style`", None) is not None:
            advice_collection.add("17_09_consider_provided_metadata_style")


class ProfileMigration18_01(ProfileMigration):
    from_version = "17.09"
    to_version = "18.01"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        command_el = tool_source._command_el
        if command_el is not None and command_el.get("use_shared_home", None) is None:
            advice_collection.add("18_01_consider_home_directory")


class ProfileMigration18_09(ProfileMigration):
    from_version = "18.01"
    to_version = "18.09"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        tool_type = tool_source.parse_tool_type()
        if tool_type == "manage_data":
            advice_collection.add("18_09_consider_python_environment")


class ProfileMigration20_05(ProfileMigration):
    from_version = "18.09"
    to_version = "20.05"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)

        if _has_matching_xpath(tool_source, ".//configfiles/inputs"):
            advice_collection.add("20_05_consider_inputs_as_json_changes")


class ProfileMigration20_09(ProfileMigration):
    from_version = "20.05"
    to_version = "20.09"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)

        tests = tool_source.parse_tests_to_dict()
        for test in tests["tests"]:
            output_collections = test.get("output_collections")
            if not output_collections:
                continue

            for output_collection in output_collections:
                if output_collection.get("element_tests"):
                    advice_collection.add("20_09_consider_output_collection_order")

        if (command_el := tool_source._command_el) is not None:
            strict = command_el.get("strict", None)
            if strict is None:
                advice_collection.add("20_09_consider_set_e")


class ProfileMigration21_09(ProfileMigration):
    from_version = "20.09"
    to_version = "21.09"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        for el in _find_all(tool_source, ".//data[@from_work_dir]"):
            from_work_dir = el.get("from_work_dir") or ""
            if from_work_dir != from_work_dir.strip():
                advice_collection.add("21_09_fix_from_work_dir_whitespace")

        tool_type = tool_source.parse_tool_type()
        if tool_type == "data_source":
            advice_collection.add("21_09_consider_python_environment")


class ProfileMigration23_0(ProfileMigration):
    from_version = "21.09"
    to_version = "23.0"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        for text_param in _find_all(tool_source, ".//inputs//param[@type='text']"):
            optional_tag_set = text_param.get("optional", None) is not None
            if not optional_tag_set:
                advice_collection.add("23_0_consider_optional_text")


class ProfileMigration24_0(ProfileMigration):
    from_version = "23.0"
    to_version = "24.0"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        tool_type = tool_source.parse_tool_type()
        if tool_type == "data_source_async":
            advice_collection.add("24_0_consider_python_environment")
        if tool_type in ["data_source_async", "data_source"]:
            advice_collection.add("24_0_request_cleaning")


class ProfileMigration24_2(ProfileMigration):
    from_version = "24.0"
    to_version = "24.2"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        results = validate_test_cases_for_tool_source(tool_source, profile="24.2")
        for result in results:
            if result.validation_error:
                advice_collection.add("24_2_fix_test_case_validation", str(result.validation_error))


class ProfileMigration26_0(ProfileMigration):
    from_version = "24.2"
    to_version = "26.0"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_xml = _xml_tool_source(xml_file).xml_tree
        input_references = InputReferences(tool_xml)
        for output in tool_xml.findall("./outputs/collection[@structured_like]"):
            structured_like = str(output.attrib["structured_like"])
            if input_references.qualified(input_references.normalize(structured_like)):
                continue
            qualified_names = sorted(
                {
                    r.qualified
                    for r in input_references.legacy(structured_like)
                    if r.is_dataset_input and not r.in_repeat
                }
            )
            if qualified_names:
                message = (
                    f"Output '{output.attrib.get('name', 'unknown')}' uses structured_like='{structured_like}', "
                    f"use the qualified name {' or '.join(repr(n) for n in qualified_names)}."
                )
                if "|" in structured_like:
                    message += " A partially qualified name fails on map-over at every profile."
                advice_collection.add("26_0_fix_unqualified_structured_like", message)


class ProfileMigration26_1(ProfileMigration):
    from_version = "26.0"
    to_version = "26.1"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        for citation_el in _find_all(tool_source, "./citations/citation"):
            try:
                parse_citation_elem(citation_el)
            except Exception as e:
                advice_collection.add(
                    "26_1_fix_invalid_citation",
                    f"Citation '{(citation_el.text or '').strip()}': {str(e) or 'citation content must not be empty'}",
                )

        before = validate_test_cases_for_tool_source(tool_source, profile="26.0")
        after = validate_test_cases_for_tool_source(tool_source, profile="26.1")
        for index, (old, new) in enumerate(zip(before, after)):
            # only failures introduced by 26.1; others are reported by 24_2_fix_test_case_validation
            if new.validation_error and not old.validation_error:
                advice_collection.add("26_1_fix_empty_multiple_test_value", f"Test {index + 1}: {new.validation_error}")


class ProfileMigration26_2(ProfileMigration):
    from_version = "26.1"
    to_version = "26.2"

    @classmethod
    def advise(cls, advice_collection: AdviceCollection, xml_file: str) -> None:
        tool_source = _xml_tool_source(xml_file)
        for param in _find_all(tool_source, ".//inputs//param[@type='boolean']"):
            if string_as_bool(param.get("optional", "false")) and param.get("checked") is None:
                advice_collection.add(
                    "26_2_consider_optional_boolean_unset", f"Optional boolean parameter '{param_name(param)}'."
                )

        if tool_source.parse_tool_type() != "interactive" and writes_galaxy_json(tool_source.xml_tree):
            outputs, _ = tool_source.parse_outputs(None)
            if not tool_requests_provided_metadata(tool_source, list(outputs.values())):
                advice_collection.add("26_2_consider_tool_provided_metadata")

        for assertion in _find_all(tool_source, ".//tests//has_n_columns"):
            if "sep" in assertion.attrib:
                continue
            formats = _asserted_output_formats(tool_source, assertion)
            if formats is None or formats & NON_TAB_DELIMITED_FORMATS:
                advice_collection.add("26_2_consider_tabular_assertion_separator")
                break


profile_migrations: list[type[ProfileMigration]] = [
    ProfileMigration16_04,
    ProfileMigration17_09,
    ProfileMigration18_01,
    ProfileMigration18_09,
    ProfileMigration20_05,
    ProfileMigration20_09,
    ProfileMigration21_09,
    ProfileMigration23_0,
    ProfileMigration24_0,
    ProfileMigration24_2,
    ProfileMigration26_0,
    ProfileMigration26_1,
    ProfileMigration26_2,
]

latest_supported_version = "26.2"


def advise_on_upgrade(xml_file: str, to_version: str | None = None) -> list[Advice]:
    to_version = to_version or latest_supported_version
    tool_source = _xml_tool_source(xml_file)
    initial_version = tool_source.parse_profile()
    if initial_version > latest_supported_version:
        raise Exception(TOOL_TOO_NEW)
    elif to_version > latest_supported_version:
        raise Exception(TARGET_TOO_NEW)
    advice_collection = AdviceCollection()

    for migration in profile_migrations:
        if migration.to_version <= initial_version:
            # tool already at or past this profile
            continue
        if migration.to_version > to_version:
            # we're not advising on upgrading past this point
            break
        migration.advise(advice_collection, xml_file)

    return advice_collection.to_list()


def _xml_tool_source(xml_file: str) -> XmlToolSource:
    tool_source = get_tool_source(xml_file)
    if not isinstance(tool_source, XmlToolSource):
        raise Exception("Can only provide upgrade advice for XML tools.")
    return tool_source


def _has_matching_xpath(tool_source: XmlToolSource, xpath: str) -> bool:
    return tool_source.xml_tree.find(xpath) is not None


def _asserted_output_formats(tool_source: XmlToolSource, assertion: Element) -> set[str] | None:
    """Formats the dataset an assertion checks can have, or None when they are not known statically."""
    for ancestor in assertion.iterancestors():
        if ancestor.tag in ("assert_stdout", "assert_stderr", "assert_command", "assert_command_version"):
            return set()
        if ancestor.tag in ("output", "element", "discovered_dataset") and (ftype := ancestor.get("ftype")):
            return {ftype}
        if ancestor.tag in ("element", "discovered_dataset", "output_collection"):
            return None
        if ancestor.tag == "output":
            name = ancestor.get("name")
            data = next((el for el in _find_all(tool_source, "./outputs/data") if el.get("name") == name), None)
            if data is None or data.get("format_source") or data.get("format") == "auto":
                return None
            formats = {data.get("format", "data")}
            formats.update(f for when in data.findall("./change_format/when") if (f := when.get("format")))
            return formats
    return None


def _find_all(tool_source: XmlToolSource, xpath: str) -> list[Element]:
    return cast(list[Element], tool_source.xml_tree.findall(xpath) or [])
