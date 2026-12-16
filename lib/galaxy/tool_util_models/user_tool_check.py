"""What the checks of a user-defined tool report: one problem, and one result for a whole run."""

from collections.abc import Sequence
from typing import (
    Any,
    Literal,
)

from pydantic import (
    BaseModel,
    field_validator,
)

from ._models import _navigable_path

UserToolCheckName = Literal["yaml_parse", "schema", "lint", "templates", "container_allowlist", "script_invocation"]
UserToolCheckStage = Literal["parse", "schema", "rest"]
UserToolProblemSeverity = Literal["error", "warning"]

USER_TOOL_CHECK_STAGES: tuple[UserToolCheckStage, ...] = ("parse", "schema", "rest")
USER_TOOL_CHECK_STAGE_OF: dict[UserToolCheckName, UserToolCheckStage] = {
    "yaml_parse": "parse",
    "schema": "schema",
    "lint": "rest",
    "templates": "rest",
    "container_allowlist": "rest",
    "script_invocation": "rest",
}
# Saving never runs the script check: a script the command names can ship inside the container.
SAVE_CHECKS: frozenset[UserToolCheckName] = frozenset(USER_TOOL_CHECK_STAGE_OF) - {"script_invocation"}


class UserToolProblem(BaseModel):
    """One thing a check found wrong with a user-defined tool."""

    check: UserToolCheckName
    severity: UserToolProblemSeverity
    message: str
    code: str | None = None
    # Keys and list indices into the parsed tool; None when the check has no location. Every step is
    # there to be found, except a last one naming a required field that is missing.
    path: list[str | int] | None = None
    # 1-based. With a path they count inside the string at that path, without one in the document text.
    line: int | None = None
    column: int | None = None

    @field_validator("message", mode="after")
    @classmethod
    def _escape_what_json_cannot_carry(cls, message: str) -> str:
        # A message can quote the tool, and one lone surrogate in it keeps the whole result from being written out.
        return message.encode("utf-8", "backslashreplace").decode("utf-8")


class UserToolCheckResult(BaseModel):
    """How far checking got, what it found, and which checks could not run."""

    stage: UserToolCheckStage
    problems: list[UserToolProblem] = []
    # A check listed here says nothing about the tool; it is never a pass.
    not_run: list[UserToolCheckName] = []


def stage_index(stage: UserToolCheckStage) -> int:
    return USER_TOOL_CHECK_STAGES.index(stage)


def save_would_accept(result: UserToolCheckResult) -> bool:
    """Whether saving the checked tool would go through; severity is not consulted, a warning refuses too."""
    if any(problem.check in SAVE_CHECKS for problem in result.problems):
        return False
    return not any(check in SAVE_CHECKS for check in result.not_run)


def passes_all_checks(result: UserToolCheckResult) -> bool:
    return not result.problems and not result.not_run


def schema_problem_path(
    validated: Any, loc: tuple[str | int, ...], missing_field: bool = False
) -> list[str | int] | None:
    """Where in ``validated`` a schema error at ``loc`` is, or None when it has no place there.

    ``validated`` is the mapping the model was given, after the model rewrote it, so mapping-form inputs
    and outputs get their list index. ``missing_field`` says the error is a required field that is not
    there, and only then may the path end at something ``validated`` does not have.
    """
    if not loc or not isinstance(validated, dict):
        return None
    parent, cleaned = _navigable_path(validated, loc)
    # Only the steps before the last have been matched against the tool, and for a value that fits no
    # member of a union the last one is the member's name.
    if not missing_field and not _holds(parent, cleaned[-1]):
        cleaned.pop()
    return cleaned or None


def _holds(container: Any, step: str | int) -> bool:
    if isinstance(container, dict):
        return step in container
    return isinstance(container, list) and isinstance(step, int) and 0 <= step < len(container)


def format_user_tool_problem(problem: UserToolProblem) -> str:
    # Only a schema message needs its path to make sense; the other checks name the spot in the message itself.
    if problem.check == "schema" and problem.path:
        return f"{_format_path(problem.path)}: {problem.message}"
    return problem.message


def format_user_tool_problems(problems: Sequence[UserToolProblem]) -> str:
    return "; ".join(format_user_tool_problem(problem) for problem in problems)


def _format_path(path: Sequence[str | int]) -> str:
    rendered = ""
    for segment in path:
        if isinstance(segment, int):
            rendered += f"[{segment}]"
        elif rendered:
            rendered += f".{segment}"
        else:
            rendered = segment
    return rendered
