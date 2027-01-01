"""Tests for the problem and result types of the user-defined tool checks."""

import pytest

from galaxy.tool_util_models.user_tool_check import (
    format_user_tool_problem,
    format_user_tool_problems,
    passes_all_checks,
    SAVE_CHECKS,
    save_would_accept,
    UserToolCheckResult,
    UserToolProblem,
)


def _problem(check, message="m", severity="error", **kwds):
    return UserToolProblem(check=check, severity=severity, message=message, **kwds)


def test_save_would_accept_ignores_only_the_script_check():
    clean = UserToolCheckResult(stage="rest")
    assert save_would_accept(clean) and passes_all_checks(clean)
    for result in (
        UserToolCheckResult(stage="rest", problems=[_problem("script_invocation")]),
        UserToolCheckResult(stage="schema", not_run=["script_invocation"]),
    ):
        assert save_would_accept(result) and not passes_all_checks(result)


@pytest.mark.parametrize("check", sorted(SAVE_CHECKS))
def test_save_refuses_a_problem_or_a_not_run_entry_of_a_save_check(check):
    assert not save_would_accept(UserToolCheckResult(stage="rest", problems=[_problem(check, severity="warning")]))
    assert not save_would_accept(UserToolCheckResult(stage="rest", not_run=[check]))


def test_format_user_tool_problem():
    located = _problem("schema", "Field required", path=["inputs", 3, "name"])
    template = _problem("templates", "Unterminated ...", path=["configfiles", 0, "content"], line=2, column=7)
    assert format_user_tool_problem(located) == "inputs[3].name: Field required"
    assert (
        format_user_tool_problem(_problem("schema", "set the top-level container field"))
        == "set the top-level container field"
    )
    assert format_user_tool_problem(template) == "Unterminated ..."
    assert format_user_tool_problems([located, template]) == "inputs[3].name: Field required; Unterminated ..."
    assert format_user_tool_problems([]) == ""


def test_problem_path_survives_json():
    problem = _problem("templates", path=["configfiles", 0, "content"], line=2, column=7)
    assert UserToolProblem.model_validate(problem.model_dump(mode="json")) == problem
    assert problem.model_dump(mode="json")["path"] == ["configfiles", 0, "content"]


def test_problem_quoting_a_lone_surrogate_can_be_written_as_json():
    # JSON can spell a lone surrogate, json.loads keeps it, and a lint message quotes the tool's version.
    quoted = _problem("lint", "Tool version [\ud800] is not compliant with PEP 440.")
    assert quoted.message == "Tool version [\\ud800] is not compliant with PEP 440."
    assert "\\\\ud800" in UserToolCheckResult(stage="rest", problems=[quoted]).model_dump_json()
    assert _problem("lint", "na\u00efve \U0001f600").message == "na\u00efve \U0001f600"
