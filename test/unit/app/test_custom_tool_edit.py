"""Unit tests for editing a user-defined tool with the custom tool agent."""

import pytest

# Skip entire module if pydantic_ai is not installed
pydantic_ai = pytest.importorskip("pydantic_ai")
from pydantic import (
    TypeAdapter,
    ValidationError,
)

from galaxy.agents.custom_tool import (
    changed_container,
    check_user_tool_text_for_agent,
    checked_tool_text,
    CheckedToolText,
    edit_changes,
    judge_edit,
    script_check_binds,
)
from galaxy.managers.user_tool_yaml import (
    USER_TOOL_YAML_MAX_ALIASES,
    USER_TOOL_YAML_MAX_CHARS,
)
from galaxy.schema.agents import (
    CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS,
    CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS,
    CUSTOM_TOOL_EDIT_MAX_MARKERS,
    CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS,
    CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS,
    CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS,
    CustomToolEditChanges,
    CustomToolEditFailure,
    CustomToolEditNoChange,
    CustomToolEditProposal,
    CustomToolEditRequest,
    CustomToolEditResponse,
)
from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util_models.user_tool_check import (
    format_user_tool_problem,
    passes_all_checks,
    save_would_accept,
)

BIOCONTAINERS_ONLY = ContainerAllowlist(["quay.io/biocontainers/*"])
IMAGE = "quay.io/biocontainers/python:3.13"
OTHER_IMAGE = "docker.io/library/python:3.13"

# Passes every check, the script check included.
VALID = """\
class: GalaxyUserTool
id: column-summary
name: Column summary
version: 0.1.0
description: summarize one column of a table
# pinned on purpose
container: quay.io/biocontainers/python:3.13
shell_command: python summarize.py '$(inputs.table.path)' $(inputs.column) > summary.txt
configfiles:
  - filename: summarize.py
    content: |
      import sys

      def main(path, column):
          total = 0.0
          count = 0
          with open(path) as handle:
              for line in handle:
                  fields = line.rstrip("\\n").split("\\t")
                  total += float(fields[column])
                  count += 1
          print(total / count)

      main(sys.argv[1], int(sys.argv[2]) - 1)
inputs:
  - name: table
    type: data
    format: tabular
  - name: column
    type: integer
    value: 1
outputs:
  - name: summary
    type: data
    format: txt
    from_work_dir: summary.txt
"""


def _swap(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1
    return text.replace(old, new)


def _reworded(text: str) -> str:
    return _swap(text, "one column", "a column")


def _bad_type(text: str) -> str:
    return _swap(text, "type: integer", "type: intger")


def _no_id(text: str) -> str:
    return _swap(text, "id: column-summary\n", "")


def _bad_template(text: str) -> str:
    return _swap(text, "$(inputs.column)", "$(inputs.column")


def _other_script(text: str) -> str:
    return _swap(text, "python summarize.py", "python other.py")


def _off_list(text: str) -> str:
    return _swap(text, IMAGE, OTHER_IMAGE)


# Each is VALID with one change. Where checking stops for each is pinned by test_fixtures_stop_where_stated.
REWORDED = _reworded(VALID)
COMMENT_ONLY = _swap(VALID, "# pinned on purpose", "# pinned")
UNPARSABLE = _swap(VALID, "  - name: column", " - name: column")
BAD_TYPE = _bad_type(VALID)
NO_ID = _no_id(VALID)
BAD_TEMPLATE = _bad_template(VALID)
OTHER_SCRIPT = _other_script(VALID)
OFF_LIST = _off_list(VALID)
NO_CONTAINER = _swap(VALID, f"container: {IMAGE}", "container:")
LIST_CONTAINER = _swap(VALID, IMAGE, "[a]")
TOO_LARGE = VALID + "# " + "x" * USER_TOOL_YAML_MAX_CHARS
TOO_MANY_ALIASES = VALID + "x: &x 1\ny: [" + ", ".join(["*x"] * (USER_TOOL_YAML_MAX_ALIASES + 1)) + "]\n"


def _checked(text: str) -> CheckedToolText:
    return checked_tool_text(text, BIOCONTAINERS_ONLY)


class TestCustomToolEditModels:
    @pytest.mark.parametrize(
        "fields",
        [
            {"instruction": ""},
            {"instruction": "   "},
            {"instruction": "x" * (CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS + 1)},
            {"source": "x" * (CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS + 1)},
        ],
        ids=["empty_instruction", "blank_instruction", "long_instruction", "long_source"],
    )
    def test_request_rejects_over_limit(self, fields):
        with pytest.raises(ValidationError):
            CustomToolEditRequest(**{"instruction": "rename the output", "source": "class: GalaxyUserTool\n", **fields})

    def test_request_accepts_values_at_the_limits(self):
        request = CustomToolEditRequest(
            instruction="x" * CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS, source="x" * CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS
        )
        assert len(request.source) == CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS
        # An empty buffer is a source like any other.
        empty = CustomToolEditRequest(instruction="start a tool", source="")
        assert (empty.source, empty.markers, empty.run_error) == ("", [], None)

    def test_request_trims_what_it_does_not_reject(self):
        markers = [{"message": f"problem {number}", "start_line": number + 1} for number in range(60)]
        markers[0]["message"] = "m" * 600
        request = CustomToolEditRequest(
            instruction="fix it",
            source="class: GalaxyUserTool\n",
            markers=markers,
            run_error="a" * 9_000 + "END",
        )
        assert len(request.markers) == CUSTOM_TOOL_EDIT_MAX_MARKERS == 50
        assert [marker.start_line for marker in request.markers] == list(range(1, 51))
        assert request.markers[0].message == "m" * CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS
        assert len(request.markers[0].message) == 500
        assert request.markers[1].message == "problem 1"
        assert (request.markers[1].severity, request.markers[1].start_column) == ("error", 1)
        assert request.run_error is not None
        assert len(request.run_error) == CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS == 8_000
        assert request.run_error.endswith("END")

        blank = CustomToolEditRequest(instruction="fix it", source="", run_error="  \n")
        assert blank.run_error is None

    def test_response_union_discriminates(self):
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        no_change = adapter.validate_python({"outcome": "no_change", "summary": "s", "model_calls": 1})
        assert isinstance(no_change, CustomToolEditNoChange)
        failure = adapter.validate_python({"outcome": "failure", "reason": "apply", "message": "m", "model_calls": 2})
        assert isinstance(failure, CustomToolEditFailure)
        assert (failure.errors, failure.apply_failures, failure.check) == ([], [], None)

    @pytest.mark.parametrize(
        "position", [{"start_line": 0}, {"start_line": 1, "start_column": 0}], ids=["line", "column"]
    )
    def test_request_rejects_a_marker_before_the_first_line_or_column(self, position):
        first = CustomToolEditRequest(
            instruction="fix it", source="", markers=[{"message": "m", "start_line": 1, "start_column": 1}]
        )
        assert (first.markers[0].start_line, first.markers[0].start_column) == (1, 1)
        with pytest.raises(ValidationError):
            CustomToolEditRequest(instruction="fix it", source="", markers=[{"message": "m", **position}])

    @staticmethod
    def _answers() -> dict[str, dict]:
        return {
            "proposal": {
                "outcome": "proposal",
                "proposed_source": "class: GalaxyUserTool\n",
                "edits": [{"old_text": "a", "new_text": "b"}],
                "summary": "s",
                "status": "has_problems",
                "check": {"stage": "schema", "not_run": ["lint"]},
                "container_verification": "unknown",
                "representation": None,
                "changes": {"container": "unknown", "shell_command": "unknown", "scripts": "unknown"},
                "model_calls": 1,
            },
            "no_change": {"outcome": "no_change", "summary": "s", "model_calls": 1},
            "failure": {"outcome": "failure", "reason": "model", "message": "m", "model_calls": 1},
        }

    def test_a_proposal_always_says_what_was_checked(self):
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        fields = self._answers()["proposal"]
        proposal = adapter.validate_python(fields)
        assert isinstance(proposal, CustomToolEditProposal)
        assert (proposal.check.stage, proposal.check.not_run) == ("schema", ["lint"])
        assert (proposal.representation, proposal.container_note, proposal.edits[0].reason) == (None, None, "")
        # Only the note has a default. Leaving out the check, the server's reading (null included) or
        # what changed is an error, never an empty answer.
        for name in fields:
            with pytest.raises(ValidationError):
                adapter.validate_python({key: value for key, value in fields.items() if key != name})

    @pytest.mark.parametrize("outcome, fewest", [("proposal", 1), ("no_change", 0), ("failure", 0)])
    def test_model_calls_stay_within_bounds(self, outcome, fewest):
        # A proposal takes at least one request to the model; the others can be decided without any.
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        fields = self._answers()[outcome]
        for model_calls in (fewest, CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS):
            assert adapter.validate_python({**fields, "model_calls": model_calls}).model_calls == model_calls
        for model_calls in (fewest - 1, CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS + 1):
            with pytest.raises(ValidationError):
                adapter.validate_python({**fields, "model_calls": model_calls})

    def test_every_answer_is_told_apart_by_a_field_its_schema_requires(self):
        # What the API documents for a response. A discriminator that may be left out is no discriminator.
        for answer in (CustomToolEditProposal, CustomToolEditNoChange, CustomToolEditFailure):
            sent = answer.model_json_schema(mode="serialization")
            assert set(sent["required"]) == set(sent["properties"])
            assert "outcome" in sent["required"]
        # Reading one is unchanged: the defaults still apply.
        assert CustomToolEditNoChange.model_validate({"summary": "s", "model_calls": 1}).outcome == "no_change"

    def test_source_cap_matches_the_yaml_cap(self):
        # A source the request lets through must not then be too long to read.
        assert CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS == USER_TOOL_YAML_MAX_CHARS


class TestCustomToolEditRules:
    @pytest.mark.parametrize(
        "text, stage, checks, save_accepts",
        [
            pytest.param(VALID, "rest", [], True, id="VALID"),
            pytest.param(REWORDED, "rest", [], True, id="REWORDED"),
            pytest.param(COMMENT_ONLY, "rest", [], True, id="COMMENT_ONLY"),
            pytest.param(UNPARSABLE, "parse", ["yaml_parse"], False, id="UNPARSABLE"),
            pytest.param(BAD_TYPE, "schema", ["schema"], False, id="BAD_TYPE"),
            pytest.param(NO_ID, "rest", ["lint"], False, id="NO_ID"),
            pytest.param(BAD_TEMPLATE, "rest", ["templates"], False, id="BAD_TEMPLATE"),
            pytest.param(OTHER_SCRIPT, "rest", ["script_invocation"], True, id="OTHER_SCRIPT"),
            pytest.param(OFF_LIST, "rest", ["container_allowlist"], False, id="OFF_LIST"),
            pytest.param(NO_CONTAINER, "schema", ["schema"], False, id="NO_CONTAINER"),
            pytest.param(LIST_CONTAINER, "schema", ["schema"], False, id="LIST_CONTAINER"),
            pytest.param(TOO_LARGE, "parse", ["yaml_parse"], False, id="TOO_LARGE"),
            pytest.param(TOO_MANY_ALIASES, "parse", ["yaml_parse"], False, id="TOO_MANY_ALIASES"),
        ],
    )
    def test_fixtures_stop_where_stated(self, text, stage, checks, save_accepts):
        checked = _checked(text)
        assert checked.text == text
        assert checked.check.stage == stage
        assert [problem.check for problem in checked.check.problems] == checks
        assert save_would_accept(checked.check) is save_accepts
        assert passes_all_checks(checked.check) is (not checks)
        assert (checked.mapping is None) is (stage == "parse")

    @pytest.mark.parametrize(
        "snapshot, result, offer, outcome",
        [
            pytest.param(VALID, REWORDED, True, "checked", id="valid_to_valid"),
            pytest.param(VALID, COMMENT_ONLY, True, "checked", id="valid_comment_only"),
            pytest.param(VALID, UNPARSABLE, False, "check", id="valid_to_unparsable"),
            pytest.param(VALID, BAD_TYPE, False, "check", id="valid_to_schema_failure"),
            pytest.param(VALID, NO_ID, False, "check", id="valid_to_lint_failure"),
            pytest.param(VALID, BAD_TEMPLATE, False, "check", id="valid_to_template_error"),
            pytest.param(VALID, OTHER_SCRIPT, False, "check", id="valid_to_missing_script"),
            pytest.param(VALID, OFF_LIST, False, "container", id="valid_to_off_list"),
            pytest.param(VALID, NO_CONTAINER, False, "check", id="valid_to_empty_container"),
            pytest.param(VALID, LIST_CONTAINER, False, "check", id="valid_to_non_string_container"),
            pytest.param(VALID, TOO_LARGE, False, "check", id="valid_to_too_large"),
            pytest.param(VALID, _off_list(BAD_TYPE), False, "check", id="valid_to_schema_failure_off_list"),
            pytest.param(BAD_TYPE, _reworded(BAD_TYPE), True, "has_problems", id="schema_invalid_same_stage"),
            pytest.param(BAD_TYPE, VALID, True, "checked", id="schema_invalid_fixed"),
            pytest.param(BAD_TYPE, UNPARSABLE, False, "check", id="schema_invalid_made_worse"),
            pytest.param(BAD_TYPE, _off_list(BAD_TYPE), False, "container", id="schema_invalid_to_off_list"),
            pytest.param(NO_ID, _reworded(NO_ID), True, "has_problems", id="lint_invalid_same_stage"),
            pytest.param(NO_ID, _bad_type(NO_ID), False, "check", id="lint_invalid_to_schema_failure"),
            pytest.param(NO_CONTAINER, VALID, True, "checked", id="empty_container_filled"),
            pytest.param(UNPARSABLE, _reworded(UNPARSABLE), True, "has_problems", id="unparsable_still"),
            pytest.param(UNPARSABLE, VALID, True, "checked", id="unparsable_fixed_same_image"),
            pytest.param(UNPARSABLE, OFF_LIST, False, "container", id="unparsable_to_new_off_list"),
            pytest.param(UNPARSABLE, TOO_LARGE, False, "check", id="unparsable_to_too_large"),
            pytest.param(UNPARSABLE, TOO_MANY_ALIASES, False, "check", id="unparsable_to_too_many_aliases"),
            pytest.param(
                OTHER_SCRIPT, _reworded(OTHER_SCRIPT), True, "has_problems", id="script_problem_already_there"
            ),
            pytest.param(OTHER_SCRIPT, _bad_template(OTHER_SCRIPT), False, "check", id="script_problem_plus_new_error"),
        ],
    )
    def test_judge_edit(self, snapshot, result, offer, outcome):
        verdict = judge_edit(_checked(snapshot), _checked(result), BIOCONTAINERS_ONLY)
        assert verdict.offer is offer
        if offer:
            assert (verdict.status, verdict.reason, verdict.errors) == (outcome, None, [])
        else:
            assert (verdict.reason, verdict.status) == (outcome, None)
            assert verdict.errors

    def test_a_result_that_stops_earlier_names_both_stages(self):
        verdict = judge_edit(_checked(VALID), _checked(UNPARSABLE), BIOCONTAINERS_ONLY)
        assert "parse" in verdict.errors[0] and "rest" in verdict.errors[0]
        # Then what is wrong with the result, and last the checks that never got to run.
        assert verdict.errors[1].startswith("YAML syntax error")
        assert verdict.errors[2:] == [
            "These checks did not run: schema, lint, templates, container_allowlist, script_invocation."
        ]

    def test_a_result_that_stops_earlier_is_refused_for_that_before_its_container_is_asked_about(self):
        # The reason is handed to the retry, which has to hear about the earlier stage before the image.
        result = _checked(_off_list(BAD_TYPE))
        assert BIOCONTAINERS_ONLY.rejection(OTHER_IMAGE) is not None
        verdict = judge_edit(_checked(VALID), result, BIOCONTAINERS_ONLY)
        assert (verdict.offer, verdict.reason) == (False, "check")
        assert verdict.errors[0] == "The edited tool stops at the schema stage; the original reached rest."
        assert verdict.errors[1] == format_user_tool_problem(result.check.problems[0])

    @pytest.mark.parametrize(
        "result, code", [(TOO_LARGE, "too_large"), (TOO_MANY_ALIASES, "too_many_aliases")], ids=["size", "aliases"]
    )
    def test_a_result_past_the_reading_limits_is_refused_whatever_the_original_was(self, result, code):
        past_the_limits = _checked(result)
        assert [problem.code for problem in past_the_limits.check.problems] == [code]
        # An original that does not parse either would otherwise let this through as no worse than it was.
        verdict = judge_edit(_checked(UNPARSABLE), past_the_limits, BIOCONTAINERS_ONLY)
        assert (verdict.offer, verdict.reason) == (False, "check")
        assert verdict.errors[0] == format_user_tool_problem(past_the_limits.check.problems[0])

    def test_a_refused_result_lists_its_problems_as_the_checker_words_them(self):
        result = _checked(_bad_template(OTHER_SCRIPT))
        verdict = judge_edit(_checked(VALID), result, BIOCONTAINERS_ONLY)
        assert [problem.check for problem in result.check.problems] == ["templates", "script_invocation"]
        assert verdict.errors == [format_user_tool_problem(problem) for problem in result.check.problems]

    def test_a_container_off_the_allow_list_is_refused_in_the_allow_lists_words(self):
        rejection = BIOCONTAINERS_ONLY.rejection(OTHER_IMAGE)
        assert rejection is not None and "not allowed" in rejection
        for snapshot, result in ((VALID, OFF_LIST), (BAD_TYPE, _off_list(BAD_TYPE)), (UNPARSABLE, OFF_LIST)):
            verdict = judge_edit(_checked(snapshot), _checked(result), BIOCONTAINERS_ONLY)
            assert (verdict.offer, verdict.reason, verdict.errors) == (False, "container", [rejection])

    def test_an_image_that_was_already_off_the_allow_list_does_not_block_other_edits(self):
        verdict = judge_edit(_checked(OFF_LIST), _checked(_reworded(OFF_LIST)), BIOCONTAINERS_ONLY)
        assert (verdict.offer, verdict.status) == (True, "has_problems")

    def test_no_allow_list_leaves_the_container_rule_out(self):
        # Without one the allow-list check is listed as not run on both sides, and nothing is asked of it.
        snapshot, result = checked_tool_text(VALID, None), checked_tool_text(OFF_LIST, None)
        assert snapshot.check.not_run == result.check.not_run == ["container_allowlist"]
        verdict = judge_edit(snapshot, result, None)
        assert (verdict.offer, verdict.status) == (True, "has_problems")

    def test_script_check_binds(self):
        valid, other_script = _checked(VALID).check, _checked(OTHER_SCRIPT).check
        assert script_check_binds(valid) is True
        assert script_check_binds(other_script) is False
        assert save_would_accept(valid) and save_would_accept(other_script)

    def test_changed_container(self):
        assert changed_container(_checked(VALID), _checked(REWORDED)) is None
        assert changed_container(_checked(VALID), _checked(OFF_LIST)) == OTHER_IMAGE
        # A container left empty or holding something else mid-edit is not an image to test.
        assert changed_container(_checked(VALID), _checked(NO_CONTAINER)) is None
        assert changed_container(_checked(VALID), _checked(LIST_CONTAINER)) is None
        assert changed_container(_checked(NO_CONTAINER), _checked(VALID)) == IMAGE
        # With nothing parsed to compare against, an image counts as new when the old text never names it.
        assert changed_container(_checked(UNPARSABLE), _checked(VALID)) is None
        assert changed_container(_checked(UNPARSABLE), _checked(OFF_LIST)) == OTHER_IMAGE
        assert changed_container(_checked(VALID), _checked(UNPARSABLE)) is None

    @pytest.mark.parametrize(
        "result, changed",
        [
            pytest.param(REWORDED, [], id="reworded"),
            pytest.param(OFF_LIST, ["container"], id="container"),
            pytest.param(_swap(VALID, "> summary.txt", "> summary.txt 2> log.txt"), ["shell_command"], id="command"),
            pytest.param(_swap(VALID, "total = 0.0", "total = 0"), ["scripts"], id="script_line"),
            pytest.param(
                _swap(VALID, "inputs:\n", "  - filename: extra.py\n    content: print(1)\ninputs:\n"),
                ["scripts"],
                id="script_added",
            ),
            pytest.param(_swap(VALID, "filename: summarize.py", "filename: summary.py"), ["scripts"], id="renamed"),
        ],
    )
    def test_edit_changes(self, result, changed):
        changes = edit_changes(_checked(VALID), _checked(result))
        assert [name for name, change in changes.model_dump().items() if change == "changed"] == changed
        assert "unknown" not in changes.model_dump().values()

    @pytest.mark.parametrize(
        "snapshot, result",
        [
            pytest.param(UNPARSABLE, VALID, id="snapshot_unparsable"),
            pytest.param(VALID, UNPARSABLE, id="result_unparsable"),
            pytest.param("- a\n- b\n", VALID, id="snapshot_is_a_list"),
            pytest.param(VALID, "", id="result_is_empty"),
        ],
    )
    def test_edit_changes_are_unknown_without_two_mappings(self, snapshot, result):
        unknown = CustomToolEditChanges(container="unknown", shell_command="unknown", scripts="unknown")
        assert edit_changes(_checked(snapshot), _checked(result)) == unknown

    def test_check_user_tool_text_for_agent_parse_failure(self):
        result, parsed = check_user_tool_text_for_agent(UNPARSABLE, BIOCONTAINERS_ONLY)
        assert result.stage == "parse"
        assert result.problems == [parsed.problem]
        assert result.not_run == ["schema", "lint", "templates", "container_allowlist", "script_invocation"]
        # Asking twice must not grow the list.
        again, _ = check_user_tool_text_for_agent(UNPARSABLE, BIOCONTAINERS_ONLY)
        assert again.not_run == result.not_run

    def test_check_user_tool_text_for_agent_runs_the_script_check(self):
        result, parsed = check_user_tool_text_for_agent(OTHER_SCRIPT, BIOCONTAINERS_ONLY)
        assert parsed.problem is None and parsed.value["id"] == "column-summary"
        assert (result.stage, [problem.check for problem in result.problems]) == ("rest", ["script_invocation"])
