import copy
import sys
from typing import Any

import pytest

from galaxy.managers.user_tool_check import (
    check_user_tool_source,
    validate_user_tool_source,
)
from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util.lint import (
    lint_user_tool_source,
    LintMessage,
)
from galaxy.tool_util_models import UserToolSource
from galaxy.tool_util_models.user_tool_check import (
    passes_all_checks,
    save_would_accept,
    UserToolCheckResult,
)

VALID_TOOL = {
    "class": "GalaxyUserTool",
    "id": "cat_user_tool",
    "name": "Cat user tool",
    "version": "1.0.0",
    "container": "quay.io/biocontainers/coreutils:9.5",
    "shell_command": "cat '$(inputs.input.path)' > output.txt",
    "inputs": [{"type": "data", "name": "input", "format": "txt"}],
    "outputs": [{"type": "data", "name": "output", "from_work_dir": "output.txt"}],
}
UNTERMINATED_COMMAND = 'n="$(wc -l < "$INPUT)"\ncat out.txt > output.txt\n'  # line 1, column 4
UNTERMINATED_SCRIPT = 'echo ok\necho "$(date"\n'  # line 2, column 7
BIOCONTAINERS_ONLY = ContainerAllowlist(["quay.io/biocontainers/*"])  # the config default
ANY_IMAGE = ContainerAllowlist(["*"])
LONE_SURROGATE = "\ud800"  # JSON can spell it and json.loads keeps it, but it cannot be encoded


def _doc(**overrides):
    doc = copy.deepcopy(VALID_TOOL)
    doc.update(overrides)
    return doc


def test_clean_tool_passes_every_check():
    result = check_user_tool_source(_doc(), BIOCONTAINERS_ONLY)
    assert result == UserToolCheckResult(stage="rest", problems=[], not_run=[])
    assert save_would_accept(result) and passes_all_checks(result)


def test_two_broken_templates_are_reported_together():
    doc = _doc(
        shell_command=UNTERMINATED_COMMAND, configfiles=[{"filename": "script.sh", "content": UNTERMINATED_SCRIPT}]
    )
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert (result.stage, result.not_run) == ("rest", [])
    assert [(p.check, p.severity, p.path, p.line, p.column) for p in result.problems] == [
        ("templates", "error", ["shell_command"], 1, 4),
        ("templates", "error", ["configfiles", 0, "content"], 2, 7),
    ]
    assert "Unterminated expression in tool shell_command at line 1, column 4" in result.problems[0].message
    assert "Unterminated expression in tool configfile 'script.sh' at line 2, column 7" in result.problems[1].message
    assert check_user_tool_source(UserToolSource.model_validate(doc), BIOCONTAINERS_ONLY) == result


@pytest.mark.parametrize(
    "configfile, label",
    [
        ({"name": "conf", "filename": "script.sh"}, "configfile 'conf'"),
        ({"filename": "script.sh"}, "configfile 'script.sh'"),
        ({}, "configfile '#1'"),
    ],
)
def test_configfile_template_error_names_the_file_as_save_did(configfile, label):
    doc = _doc(configfiles=[{**configfile, "content": UNTERMINATED_SCRIPT}])
    (problem,) = check_user_tool_source(doc, BIOCONTAINERS_ONLY).problems
    assert f"in tool {label} at line 2, column 7" in problem.message


def test_schema_failure_lists_the_checks_that_did_not_run():
    doc = _doc(
        id="Bad ID",
        inputs=[{"type": "data", "format": "txt"}],
        container="busybox",
        shell_command=UNTERMINATED_COMMAND,
    )
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert result.stage == "schema"
    assert result.not_run == ["lint", "templates", "container_allowlist"]
    assert [(p.check, p.severity, p.code, p.path, p.message) for p in result.problems] == [
        ("schema", "error", "string_pattern_mismatch", ["id"], "String should match pattern '^[a-z][a-z0-9_-]*$'"),
        ("schema", "error", "missing", ["inputs", 0, "name"], "Field required"),
    ]
    assert not save_would_accept(result)


def test_missing_container_is_reported_alone():
    doc = _doc(id="Bad ID")
    del doc["container"]
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert [(p.code, p.path) for p in result.problems] == [("dynamic_tool.container_required", None)]


def test_cross_field_validator_has_no_path_and_is_hidden_by_a_field_error():
    undeclared = "cat '$(inputs.nope.path)' > output.txt"
    (problem,) = check_user_tool_source(_doc(shell_command=undeclared), BIOCONTAINERS_ONLY).problems
    assert (problem.check, problem.code, problem.path) == ("schema", "dynamic_tool.undeclared_input_ref", None)
    assert problem.message == "references inputs.nope but no input named 'nope' is declared"
    hidden = check_user_tool_source(_doc(id="Bad ID", shell_command=undeclared), BIOCONTAINERS_ONLY)
    assert [p.code for p in hidden.problems] == ["string_pattern_mismatch"]


def test_schema_path_stops_at_a_value_that_fits_no_member_of_a_union():
    # Pydantic ends such a path with the member's name, which is nowhere in the tool.
    result = check_user_tool_source(_doc(requirements=[5]), BIOCONTAINERS_ONLY)
    assert [(p.code, p.path) for p in result.problems] == [
        ("model_type", ["requirements", 0]),
        ("model_type", ["requirements", 0]),
    ]
    assert [p.message.rsplit(" ", 1)[-1] for p in result.problems] == ["JavascriptRequirement", "ResourceRequirement"]


def test_schema_path_names_a_missing_required_field():
    doc = _doc(inputs=[{"type": "data", "format": "txt"}], shell_command="echo hi > output.txt")
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert [(p.code, p.path) for p in result.problems] == [("missing", ["inputs", 0, "name"])]


def test_schema_paths_index_mapping_form_inputs_and_leave_the_input_alone():
    doc = _doc(inputs={"input": {"type": "data", "format": "txt"}, "n": {"type": "integer", "min": "abc"}})
    snapshot = copy.deepcopy(doc)
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert [(p.code, p.path) for p in result.problems] == [("int_parsing", ["inputs", 1, "min"])]
    assert doc == snapshot


def test_valid_mapping_form_input_is_not_mutated():
    doc = _doc(inputs={"input": {"type": "data", "format": "txt"}})
    snapshot = copy.deepcopy(doc)
    tool, problems = validate_user_tool_source(doc)
    assert isinstance(tool, UserToolSource) and problems == [] and doc == snapshot


def test_half_typed_mapping_form_input_is_a_schema_problem():
    result = check_user_tool_source(_doc(inputs={"input": None}), BIOCONTAINERS_ONLY)
    assert [(p.check, p.code, p.path) for p in result.problems] == [("schema", "model_attributes_type", ["inputs", 0])]


@pytest.mark.parametrize("representation", [None, "not a mapping", ["a", "list"], 5])
def test_non_mapping_is_one_schema_problem(representation):
    tool, problems = validate_user_tool_source(representation)
    assert tool is None
    assert [(p.check, p.code, p.path) for p in problems] == [("schema", "model_type", None)]


def test_off_list_container_is_reported_alongside_a_template_error():
    result = check_user_tool_source(_doc(container="busybox", shell_command=UNTERMINATED_COMMAND), BIOCONTAINERS_ONLY)
    assert [(p.check, p.severity, p.path) for p in result.problems] == [
        ("container_allowlist", "error", ["container"]),
        ("templates", "error", ["shell_command"]),
    ]
    assert result.problems[0].message == BIOCONTAINERS_ONLY.rejection("busybox")
    assert "Container 'busybox' is not allowed" in result.problems[0].message


def test_lint_warning_is_a_warning_and_save_still_refuses_it():
    doc = _doc(container="totally bogus value")
    result = check_user_tool_source(doc, ANY_IMAGE)
    (problem,) = result.problems
    assert (problem.check, problem.severity, problem.code, problem.path) == (
        "lint",
        "warning",
        "ContainerImageShape",
        ["container"],
    )
    assert [problem.message] == lint_user_tool_source(UserToolSource.model_validate(doc))
    assert not save_would_accept(result)


def test_a_malformed_container_is_reported_once():
    # The allow-list refuses a malformed reference in the same words lint has already used.
    result = check_user_tool_source(_doc(container="totally bogus value"), BIOCONTAINERS_ONLY)
    assert [(p.check, p.code, p.path) for p in result.problems] == [("lint", "ContainerImageShape", ["container"])]
    assert result.not_run == []


def test_lint_level_becomes_severity(monkeypatch):
    messages = [LintMessage("error", "an error", "E"), LintMessage("warning", "no linter")]
    monkeypatch.setattr("galaxy.managers.user_tool_check.lint_user_tool_source_messages", lambda tool: messages)
    result = check_user_tool_source(_doc(), ANY_IMAGE)
    assert [(p.severity, p.code, p.message) for p in result.problems] == [
        ("error", "E", "E: an error"),
        ("warning", None, "no linter"),
    ]


def test_problems_come_in_saves_order():
    doc = _doc(
        container="busybox",
        requirements=[{"type": "javascript", "expression_lib": None}],
        shell_command=UNTERMINATED_COMMAND,
        configfiles=[{"filename": "script.sh", "content": UNTERMINATED_SCRIPT}],
    )
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert [(p.check, p.path) for p in result.problems] == [
        ("lint", None),
        ("container_allowlist", ["container"]),
        ("templates", ["shell_command"]),
        ("templates", ["configfiles", 0, "content"]),
    ]


def test_without_an_allowlist_that_check_did_not_run():
    result = check_user_tool_source(_doc(container="busybox"), None)
    assert (result.stage, result.problems, result.not_run) == ("rest", [], ["container_allowlist"])
    assert not save_would_accept(result) and not passes_all_checks(result)


def test_the_script_check_is_not_part_of_the_shared_checker():
    result = check_user_tool_source(_doc(shell_command="Rscript boxplot.R"), BIOCONTAINERS_ONLY)
    assert passes_all_checks(result)


def test_null_expression_lib_is_a_lint_problem_not_a_crash():
    doc = _doc(requirements=[{"type": "javascript", "expression_lib": None}])
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert result.stage == "rest"
    assert [(p.check, p.severity, p.code) for p in result.problems] == [("lint", "error", "ToolParse")]
    assert "must set expression_lib" in result.problems[0].message


@pytest.mark.parametrize(
    "overrides, check",
    [
        ({"version": LONE_SURROGATE}, "lint"),
        ({"container": f"busybox{LONE_SURROGATE}"}, "lint"),
        ({"configfiles": [{"name": LONE_SURROGATE, "content": UNTERMINATED_SCRIPT}]}, "templates"),
    ],
    ids=["lint", "container", "templates"],
)
def test_a_message_quoting_a_lone_surrogate_can_still_be_written_as_json(overrides, check):
    doc = _doc(**overrides)
    result = check_user_tool_source(doc, BIOCONTAINERS_ONLY)
    assert check in [p.check for p in result.problems]
    assert "\\\\ud800" in result.model_dump_json()
    assert check_user_tool_source(UserToolSource.model_validate(doc), BIOCONTAINERS_ONLY) == result


def _nested(depth, innermost, key=None):
    value = innermost
    for _ in range(depth):
        value = [value] if key is None else {key: value}
    return value


@pytest.mark.parametrize("placement", ["the whole tool", "tests", "inputs"])
def test_a_tool_nested_too_deeply_to_copy_is_one_schema_problem(placement):
    # Deeper than the interpreter recurses, so no copy of it can be made. Only fields are compared: a failed
    # assertion that printed the value would recurse as well.
    too_deep = sys.getrecursionlimit()
    if placement == "the whole tool":
        representation = _nested(too_deep, {}, key="a")
    elif placement == "tests":
        representation = _doc(tests=_nested(too_deep, []))
    else:
        representation = _doc(inputs=_nested(too_deep, {}, key="a"))
    result = check_user_tool_source(representation, BIOCONTAINERS_ONLY)
    assert (result.stage, result.not_run) == ("schema", ["lint", "templates", "container_allowlist"])
    assert [(p.check, p.severity, p.code, p.path) for p in result.problems] == [
        ("schema", "error", "dynamic_tool.nested_too_deeply", None)
    ]
    assert result.problems[0].message == "the tool is nested too deeply to check"


MALFORMED = [None, 5, "x", [], {}, [None], {"a": 5}, {"a": None}, [{"a": 5}]]

# The sections lint and the template check read, so a bad value can be planted at every nested path of them.
FULL_TOOL = {
    **VALID_TOOL,
    "description": "Concatenate, with configfiles, requirements and a collection output",
    "shell_command": "bash script.sh '$(inputs.input.path)' $(inputs.n) > output.txt",
    "configfiles": [{"name": "script", "filename": "script.sh", "content": "echo $(inputs.n)"}],
    "requirements": [
        {"type": "javascript", "expression_lib": ["function one() { return 1; }"]},
        {"type": "resource", "cores_min": 1},
    ],
    "inputs": [
        {"type": "data", "name": "input", "format": "txt"},
        {"type": "integer", "name": "n", "min": 1, "max": 5, "value": 2},
        {"type": "select", "name": "mode", "options": [{"value": "a", "label": "A"}]},
    ],
    "outputs": [
        {"type": "data", "name": "output", "format": "txt", "from_work_dir": "output.txt"},
        {
            "type": "collection",
            "name": "parts",
            "structure": {"collection_type": "list"},
            "discover_datasets": [{"pattern": "__name__", "directory": "parts"}],
        },
    ],
    "citations": [{"type": "doi", "content": "10.1093/bioinformatics/btx123"}],
    "help": {"format": "markdown", "content": "Concatenates."},
    "tests": [
        {
            "inputs": {"input": {"class": "File", "path": "1.txt"}, "n": 2},
            "outputs": {
                "parts": {"class": "Collection", "collection_type": "list", "attributes": {"collection_type": "list"}}
            },
        }
    ],
}


def _paths(value, prefix=()):
    if prefix:
        yield prefix
    children = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, child in children:
        yield from _paths(child, (*prefix, key))


def test_full_tool_is_clean():
    # Otherwise the sweep below never gets past the schema stage.
    assert passes_all_checks(check_user_tool_source(FULL_TOOL, BIOCONTAINERS_ONLY))


def _stage_of_a_result_that_can_be_sent(representation):
    result = check_user_tool_source(representation, BIOCONTAINERS_ONLY)
    # A result that cannot be written as JSON is no better than a raise to whoever has to answer with it.
    result.model_dump_json()
    return result.stage


@pytest.mark.parametrize("value", MALFORMED, ids=repr)
def test_checker_never_raises_for_a_malformed_tool(value):
    assert _stage_of_a_result_that_can_be_sent(value) == "schema"
    assert _stage_of_a_result_that_can_be_sent(_doc(tests=value)) in ("schema", "rest")
    for path in _paths(FULL_TOOL):
        doc = copy.deepcopy(FULL_TOOL)
        parent: Any = doc
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = copy.deepcopy(value)
        assert _stage_of_a_result_that_can_be_sent(doc) in ("schema", "rest"), path
