"""Every problem the checks of a user-defined tool can find, collected into one result."""

from copy import deepcopy
from typing import Any

from pydantic import ValidationError

from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util.lint import lint_user_tool_source_messages
from galaxy.tool_util.linters.containers import ContainerImageShape
from galaxy.tool_util_models import UserToolSource
from galaxy.tool_util_models.user_tool_check import (
    schema_problem_path,
    UserToolCheckName,
    UserToolCheckResult,
    UserToolProblem,
)
from galaxy.tools.expressions import (
    ExpressionTemplateError,
    validate_expression_template,
)


def validate_user_tool_source(representation: Any) -> tuple[UserToolSource | None, list[UserToolProblem]]:
    """Run the schema stage alone: the model and no problems, or no model and what the schema reported."""
    # The model rewrites mapping-form inputs and outputs in place, and the caller's object is not ours to change.
    try:
        candidate = deepcopy(representation)
    except RecursionError:
        # deepcopy recurses once per level of nesting. The model copes without the copy, but not without rewriting.
        return None, [
            UserToolProblem(
                check="schema",
                severity="error",
                message="the tool is nested too deeply to check",
                code="dynamic_tool.nested_too_deeply",
            )
        ]
    try:
        return UserToolSource.model_validate(candidate), []
    except ValidationError as exc:
        return None, [
            UserToolProblem(
                check="schema",
                severity="error",
                message=error["msg"],
                code=error["type"],
                path=schema_problem_path(candidate, tuple(error["loc"]), missing_field=error["type"] == "missing"),
            )
            for error in exc.errors()
        ]


def check_user_tool_source(
    representation: UserToolSource | Any,
    container_allowlist: ContainerAllowlist | None,
) -> UserToolCheckResult:
    """Check a user-defined tool as saving it does, reporting every problem instead of the first.

    A tool that fails the schema gets its schema problems and the other checks listed as not run. Past the
    schema, lint, the container allow-list and the template check each run whatever the others found.
    """
    if isinstance(representation, UserToolSource):
        tool = representation
    else:
        validated, schema_problems = validate_user_tool_source(representation)
        if validated is None:
            return UserToolCheckResult(
                stage="schema",
                problems=schema_problems,
                not_run=["lint", "templates", "container_allowlist"],
            )
        tool = validated
    problems = _lint_problems(tool)
    not_run: list[UserToolCheckName] = []
    if container_allowlist is None:
        not_run.append("container_allowlist")
    elif any(problem.code == ContainerImageShape.name() for problem in problems):
        # Lint has refused the image's shape, and the allow-list would only say so again.
        pass
    elif rejection := container_allowlist.rejection(tool.container):
        problems.append(
            UserToolProblem(check="container_allowlist", severity="error", message=rejection, path=["container"])
        )
    problems.extend(_template_problems(tool))
    return UserToolCheckResult(stage="rest", problems=problems, not_run=not_run)


def _lint_problems(tool: UserToolSource) -> list[UserToolProblem]:
    problems = []
    for message in lint_user_tool_source_messages(tool):
        prefix = f"{message.linter}: " if message.linter else ""
        problems.append(
            UserToolProblem(
                check="lint",
                severity="error" if message.level == "error" else "warning",
                message=f"{prefix}{message.message}",
                code=message.linter or None,
                # A lint message has no place of its own; this check reads the one field.
                path=["container"] if message.linter == ContainerImageShape.name() else None,
            )
        )
    return problems


def _template_problems(tool: UserToolSource) -> list[UserToolProblem]:
    templates: list[tuple[str, str, list[str | int]]] = [(tool.shell_command, "shell_command", ["shell_command"])]
    for index, configfile in enumerate(tool.configfiles or []):
        name = configfile.name or configfile.filename or f"#{index + 1}"
        templates.append((configfile.content, f"configfile '{name}'", ["configfiles", index, "content"]))
    problems = []
    for template, description, path in templates:
        # Each template is tried on its own, so one that does not parse cannot hide the next.
        try:
            validate_expression_template(template, description)
        except ExpressionTemplateError as exc:
            problems.append(
                UserToolProblem(
                    check="templates",
                    severity="error",
                    message=str(exc),
                    path=path,
                    line=exc.line,
                    column=exc.column,
                )
            )
    return problems
