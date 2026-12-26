"""Tool test parsing to dicts logic."""

import os
from typing import (
    Any,
)

from pytest import (
    mark,
    skip,
)

from galaxy.tool_util.parser.factory import get_tool_source
from galaxy.tool_util.unittest_utils import functional_test_tool_path
from galaxy.tool_util.verify.parse import parse_tool_test_descriptions
from galaxy.util import (
    galaxy_directory,
    in_packages,
)
from galaxy.util.unittest import TestCase
from .util import dict_verify_each

# Not the whole response, just some keys and such to test...
SIMPLE_CONSTRUCTS_EXPECTATIONS_0 = [
    (["inputs", "booltest"], [True]),
    (["inputs", "inttest"], ["12456"]),
    (["inputs", "floattest"], ["6.789"]),
    (["inputs", "p1|p1use"], [True]),
    (["inputs", "files_0|file"], ["simple_line.txt"]),
    (["outputs", 0, "name"], "out_file1"),
    (["required_files", 0, 0], "simple_line.txt"),
    (["required_files", 0, 1, "value"], "simple_line.txt"),
]
# this test case covers specifying boolean parameters by string truevalue/falsevalue
SIMPLE_CONSTRUCTS_EXPECTATIONS_1 = [
    (["inputs", "booltest"], [True]),
    (["inputs", "p1|p1use"], [True]),
    (["inputs", "files_0|file"], ["simple_line.txt"]),
    (["outputs", 0, "name"], "out_file1"),
]
SECTION_EXPECTATIONS = [
    (["inputs", "int|inttest"], ["12456"]),
    (["inputs", "float|floattest"], ["6.789"]),
]
MIN_REPEAT_EXPECTATIONS = [
    (["inputs", "queries_0|input"], ["simple_line.txt"]),
    (["inputs", "queries_1|input"], ["simple_line.txt"]),
    (["inputs", "queries2_0|input2"], ["simple_line_alternative.txt"]),
]
DBKEY_FILTER_INPUT_EXPECTATIONS = [
    (["inputs", "inputs"], ["simple_line.txt"]),
    (["inputs", "index"], ["hg19_value"]),
    (["required_files", 0, 1, "dbkey"], "hg19"),
    (["required_data_tables", 0], "test_fasta_indexes"),
]
COLLECTION_TYPE_SOURCE_EXPECTATIONS = [
    (["inputs", "input_collect", "model_class"], "TestCollectionDef"),
    (["inputs", "input_collect", "collection_type"], "list"),
]
BIGWIG_TO_WIG_EXPECTATIONS = [
    (["inputs", "chrom"], "chr21"),
]
RECORD_TWO_FILES_EXPECTATIONS = [
    (["inputs", "f1", "model_class"], "TestCollectionDef"),
    (["inputs", "f1", "collection_type"], "record"),
    (["inputs", "f1", "fields", 0, "type"], "File"),
    (["inputs", "f1", "fields", 0, "name"], "parent"),
    (["inputs", "f1", "fields", 1, "type"], "File"),
]
COLLECTION_TEST_PAIRED_EXPECTATIONS = [
    (["inputs", "f1", "model_class"], "TestCollectionDef"),
    (["inputs", "f1", "collection_type"], "paired"),
    (["required_files", 0, 0], "simple_line.txt"),
    (["required_files", 1, 0], "simple_line_alternative.txt"),
]
COLLECTION_TEST_PAIRED_Y_EXPECTATIONS = [
    (["inputs", "f1", "model_class"], "TestCollectionDef"),
    (["inputs", "f1", "collection_type"], "paired"),
    (["required_files", 0, 0], "simple_line.txt"),
    (["required_files", 1, 0], "simple_line_alternative.txt"),
]


EXPECT_FAILURE_TEMPLATE = """
<tool id="expect_failure_template" name="expect_failure_template" version="0.1.0" profile="24.2">
    <command>echo '$taxid' > '$output'</command>
    <inputs>
        <param name="taxid" type="text" value="1">
            <validator type="regex" message="Enter numeric tax IDs">^\\d+[\\d ]*$</validator>
        </param>
    </inputs>
    <outputs>
        <data format="txt" name="output"/>
    </outputs>
    <tests>
        <test expect_failure="true">
            <param name="{name}" value="f5"/>
        </test>
    </tests>
</tool>
"""


class TestTestParsing(TestCase):
    def _parse_tests(self):
        return parse_tool_test_descriptions(self.tool_source)

    def _init_tool_for_path(self, path):
        tool_source = get_tool_source(path)
        self.tool_source = tool_source

    def _init_tool_for_xml(self, xml: str):
        self.tool_source = get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=xml)

    def test_maxseconds_not_filled_with_default(self):
        self._init_tool_for_path(functional_test_tool_path("simple_constructs.xml"))
        test_dicts = list(self._parse_tests())
        assert test_dicts[0].maxseconds is None
        assert "maxseconds" not in test_dicts[0].to_dict()

    def test_maxseconds_parsed(self):
        self._init_tool_for_path(functional_test_tool_path("maxseconds.xml"))
        test_def = next(iter(self._parse_tests()))
        assert test_def.maxseconds == 5
        test_dict = test_def.to_dict()
        print(test_dict)
        assert "maxseconds" in test_dict
        assert test_dict["maxseconds"] == 5

    def test_profile_reaches_test_dict(self):
        # the assertion separator gate reads the profile off the description, not the tool source
        self._init_tool_for_path(functional_test_tool_path("column_assertion_delimiter.xml"))
        test_dicts = [td.to_dict() for td in self._parse_tests()]
        assert [td["profile"] for td in test_dicts] == ["26.2", "26.2"]

    def test_simple_state_parsing(self):
        self._init_tool_for_path(functional_test_tool_path("simple_constructs.xml"))
        test_dicts = self._parse_tests()
        self._verify_each(test_dicts[0].to_dict(), SIMPLE_CONSTRUCTS_EXPECTATIONS_0)
        self._verify_each(test_dicts[1].to_dict(), SIMPLE_CONSTRUCTS_EXPECTATIONS_1)

    def test_section_state_parsing(self):
        self._init_tool_for_path(functional_test_tool_path("section.xml"))
        test_dicts = self._parse_tests()
        # without and with section tags in the tests...
        self._verify_each(test_dicts[0].to_dict(), SECTION_EXPECTATIONS)
        self._verify_each(test_dicts[1].to_dict(), SECTION_EXPECTATIONS)

    def test_repeat_state_parsing(self):
        self._init_tool_for_path(functional_test_tool_path("min_repeat.xml"))
        test_dicts = self._parse_tests()
        # without and with section tags in the tests...
        self._verify_each(test_dicts[0].to_dict(), MIN_REPEAT_EXPECTATIONS)

    def test_dynamic_options_data_table_parsing(self):
        self._init_tool_for_path(functional_test_tool_path("dbkey_filter_input.xml"))
        test_dicts = self._parse_tests()
        self._verify_each(test_dicts[0].to_dict(), DBKEY_FILTER_INPUT_EXPECTATIONS)

    def test_collection_type_source_parsing(self):
        self._init_tool_for_path(functional_test_tool_path("collection_type_source.xml"))
        test_dicts = self._parse_tests()
        self._verify_each(test_dicts[0].to_dict(), COLLECTION_TYPE_SOURCE_EXPECTATIONS)

    def test_conditional_defaults_to_selected_option(self):
        self._init_tool_for_path(functional_test_tool_path("parameters/gx_conditional_select_selected.xml"))
        test_dict = self._parse_tests()[1].to_dict()
        assert test_dict["error"] is False, test_dict.get("exception")
        assert test_dict["inputs"] == {"conditional_parameter|boolean_parameter": [True]}

    def test_unqualified_access_disabled_in_24_2(self):
        self._init_tool_for_path(functional_test_tool_path("deprecated/simple_constructs_24_2.xml"))
        test_dicts = self._parse_tests()
        test_0 = test_dicts[0].to_dict()
        assert test_0["error"] is True

    def test_expect_failure_with_invalid_inputs(self):
        for tool_file in ["expect_failure_invalid_inputs.xml", "expect_failure_invalid_inputs_y.yml"]:
            self._init_tool_for_path(functional_test_tool_path(tool_file))
            test_dict = self._parse_tests()[1].to_dict()
            assert test_dict["error"] is False, test_dict.get("exception")
            assert test_dict["expect_failure"] is True
            assert test_dict["request"] == {"taxid": "10386 f5"}

    def test_expect_failure_with_unknown_input_name_is_error(self):
        self._init_tool_for_xml(EXPECT_FAILURE_TEMPLATE.format(name="taxidd"))
        test_dict = self._parse_tests()[0].to_dict()
        assert test_dict["error"] is True
        assert "Invalid parameter name found taxidd" in test_dict["exception"]

    def test_field_collection_inputs(self):
        self._init_tool_for_path(functional_test_tool_path("collection_record_test_two_files.xml"))
        test_dicts = self._parse_tests()
        test_0 = test_dicts[0].to_dict()
        self._verify_each(test_0, RECORD_TWO_FILES_EXPECTATIONS)

    def test_collection_inputs(self):
        self._init_tool_for_path(functional_test_tool_path("collection_paired_test.xml"))
        test_dicts = self._parse_tests()
        test_0 = test_dicts[0].to_dict()
        self._verify_each(test_0, COLLECTION_TEST_PAIRED_EXPECTATIONS)

    def test_collection_inputs_from_yaml(self):
        self._init_tool_for_path(functional_test_tool_path("collection_paired_test_y.yml"))
        test_dicts = self._parse_tests()
        test_0 = test_dicts[0].to_dict()
        self._verify_each(test_0, COLLECTION_TEST_PAIRED_Y_EXPECTATIONS)

    def test_bigwigtowig_converter(self):
        # defines
        if in_packages():
            skip(
                "skipping this mode for now - we need a framework test tool that skips names and just specifies arguments"
            )
        tool_path = os.path.join(
            galaxy_directory(), "lib", "galaxy", "datatypes", "converters", "bigwig_to_wig_converter.xml"
        )
        self._init_tool_for_path(tool_path)
        test_dicts = self._parse_tests()
        self._verify_each(test_dicts[1].to_dict(), BIGWIG_TO_WIG_EXPECTATIONS)

    def test_harmonize_bare_ftype_output_check(self):
        if in_packages():
            skip("tool not available when running from packages")
        tool_path = os.path.join(galaxy_directory(), "lib", "galaxy", "tools", "harmonize_two_collections_list.xml")
        self._init_tool_for_path(tool_path)
        test_dicts = [td.to_dict() for td in self._parse_tests()]
        for td in test_dicts:
            assert not td.get("exception"), f"Test failed to parse: {td.get('exception')}"

    def _verify_each(self, target_dict: dict, expectations: list[Any]):
        exception = target_dict.get("exception")
        assert not exception, f"Test failed to generate with exception {exception}"
        dict_verify_each(target_dict, expectations)


FTPFILE_TOOL = """<tool id="ftpfile_test" name="ftpfile_test" version="1.0.0">
    <command>echo '$files' > '$out'</command>
    <inputs><param name="files" type="ftpfile"/></inputs>
    <outputs><data name="out" format="txt"/></outputs>
    <tests><test><param name="files" value="a.txt,b.txt"/></test></tests>
</tool>
"""


def test_ftpfile_value_split_on_commas():
    tool_source = get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=FTPFILE_TOOL)
    test_dicts = list(parse_tool_test_descriptions(tool_source))
    assert test_dicts[0].to_dict()["inputs"]["files"] == ["a.txt", "b.txt"]


# The tool loader supplies an empty false branch for this conditional.
MISSING_WHEN_TOOL = """<tool id="missing_when" name="missing_when" version="1.0.0" profile="24.2">
    <command>echo</command>
    <inputs>
        <param name="input" type="data" format="txt"/>
        <conditional name="cond">
            <param name="use" type="boolean" checked="false"/>
            <when value="true">
                <param name="extra" type="integer" value="1"/>
            </when>
        </conditional>
    </inputs>
    <outputs><data name="out" format="txt"/></outputs>
    <tests>
        <test><param name="input" value="simple_line.txt"/></test>
        <test>
            <param name="input" value="simple_line.txt"/>
            <conditional name="cond"><param name="use" value="false"/></conditional>
        </test>
    </tests>
</tool>
"""


def test_conditional_value_without_when_has_no_case_inputs():
    tool_source = get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=MISSING_WHEN_TOOL)
    implicit, declared = (test.to_dict() for test in parse_tool_test_descriptions(tool_source))
    assert implicit["error"] is False, implicit.get("exception")
    assert implicit["inputs"] == {"input": ["simple_line.txt"]}
    assert declared["error"] is False, declared.get("exception")
    assert declared["inputs"] == {"input": ["simple_line.txt"], "cond|use": [False]}


SELECT_LABEL_TOOL = """<tool id="select_label" name="select_label" version="1.0.0" profile="21.05">
    <command>echo</command>
    <inputs>
        <conditional name="cond">
            <param name="mode" type="select">
                <option value="basic">Basic mode</option>
                <option value="adv">Advanced mode</option>
            </param>
            <when value="basic"/>
            <when value="adv">
                <param name="extra" type="integer" value="1"/>
            </when>
        </conditional>
    </inputs>
    <outputs><data name="out" format="txt"/></outputs>
    <tests>
        <test>
            <conditional name="cond">
                <param name="mode" value="Advanced mode"/>
                <param name="extra" value="7"/>
            </conditional>
        </test>
    </tests>
</tool>
"""


def test_conditional_select_label_keeps_case_inputs():
    tool_source = get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=SELECT_LABEL_TOOL)
    test = list(parse_tool_test_descriptions(tool_source))[0].to_dict()
    assert test["error"] is False, test.get("exception")
    assert test["inputs"] == {"cond|mode": ["adv"], "cond|extra": ["7"]}
    assert test["request"] == {"cond": {"mode": "adv", "extra": 7}}


MISSING_SELECT_WHEN_TOOL = """<tool id="missing_select_when" name="missing_select_when" version="1.0.0" profile="{profile}">
    <command>echo</command>
    <inputs>
        <conditional name="cond">
            <param name="mode" type="select">
                <option value="basic">Basic mode</option>
                <option value="adv">Advanced mode</option>
            </param>
            <when value="adv">
                <param name="extra" type="integer" value="1"/>
            </when>
        </conditional>
    </inputs>
    <outputs><data name="out" format="txt"/></outputs>
    <tests>
        <test/>
        <test>
            <conditional name="cond"><param name="mode" value="basic"/></conditional>
        </test>
    </tests>
</tool>
"""


@mark.parametrize("profile", ["21.05", "24.2"])
def test_conditional_select_value_without_when_has_no_case_inputs(profile):
    raw_tool_source = MISSING_SELECT_WHEN_TOOL.format(profile=profile)
    tool_source = get_tool_source(tool_source_class="XmlToolSource", raw_tool_source=raw_tool_source)
    implicit, declared = (test.to_dict() for test in parse_tool_test_descriptions(tool_source))
    assert implicit["error"] is False, implicit.get("exception")
    assert implicit["inputs"] == {}
    assert declared["error"] is False, declared.get("exception")
    assert declared["inputs"] == {"cond|mode": ["basic"]}
    assert implicit["request"] == declared["request"] == {"cond": {"mode": "basic"}}
