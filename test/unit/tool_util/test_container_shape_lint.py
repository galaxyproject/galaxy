"""Tests for the ContainerImageShape linter and the lint_user_tool_source helper."""

from copy import deepcopy

import pytest
from pydantic import ValidationError

from galaxy.tool_util.lint import (
    get_lint_context_for_tool_source,
    lint_user_tool_source,
    lint_user_tool_source_messages,
    LintContext,
    LintLevel,
    NETWORK_LINTERS,
)
from galaxy.tool_util.linters.containers import ContainerImageShape
from galaxy.tool_util.parser.util import ParseException
from galaxy.tool_util.parser.yaml import YamlToolSource
from galaxy.tool_util_models import UserToolSource

VALID_TOOL = {
    "class": "GalaxyUserTool",
    "id": "my-cool-tool",
    "name": "My Cool Tool",
    "version": "0.1.0",
    "description": "A cool tool.",
    "container": "quay.io/biocontainers/python:3.13",
    "shell_command": "head -n '$(inputs.n_lines)' '$(inputs.data_input.path)' > out.txt",
    "inputs": [
        {"type": "integer", "name": "n_lines"},
        {"type": "data", "name": "data_input"},
    ],
    "outputs": [
        {"type": "data", "name": "out", "from_work_dir": "out.txt"},
    ],
    "citations": [
        {"type": "doi", "content": "10.1234/abc.def"},
    ],
}


def _doc(**overrides):
    base = deepcopy(VALID_TOOL)
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    "container",
    [
        "quay.io/biocontainers/samtools:1.17",
        "docker://my-registry/image:tag",
        "oras://example.org/image",
        "busybox",
        "ubuntu:latest",
        "library/python:3.11-slim",
        "python@sha256:" + "a" * 64,
        "ghcr.io/org/img@sha256:" + "a" * 64,
        "localhost:5000/x:1",
    ],
)
def test_valid_container_shapes_pass_lint(container):
    tool_source = YamlToolSource(_doc(container=container))
    ctx = get_lint_context_for_tool_source(tool_source)
    container_warns = [m for m in ctx.warn_messages if m.linter == ContainerImageShape.name()]
    assert container_warns == []


@pytest.mark.parametrize(
    "bad_container",
    ["definitely not a container", "foo bar baz", "docker://not an image", "quay.io/biocontainers/coreutils:9.5 "],
)
def test_invalid_container_shapes_warn(bad_container):
    tool_source = YamlToolSource(_doc(container=bad_container))
    ctx = get_lint_context_for_tool_source(tool_source)
    container_warns = [m for m in ctx.warn_messages if m.linter == ContainerImageShape.name()]
    assert len(container_warns) == 1
    assert "does not match a recognized shape" in container_warns[0].message


def test_lint_user_tool_source_returns_empty_on_clean_tool():
    user_tool = UserToolSource.model_validate(VALID_TOOL)
    assert lint_user_tool_source(user_tool) == []


def test_lint_user_tool_source_surfaces_container_shape_failure():
    user_tool = UserToolSource.model_validate(_doc(container="totally bogus value"))
    bullets = lint_user_tool_source(user_tool)
    assert any("does not match a recognized shape" in b for b in bullets)
    assert any(b.startswith(f"{ContainerImageShape.name()}:") for b in bullets)


def test_lint_user_tool_source_messages_carry_level_and_linter():
    user_tool = UserToolSource.model_validate(_doc(container="totally bogus value"))
    messages = lint_user_tool_source_messages(user_tool)
    assert [(m.level, m.linter) for m in messages] == [("warning", ContainerImageShape.name())]
    assert lint_user_tool_source(user_tool) == [f"{m.linter}: {m.message}" for m in messages]
    assert lint_user_tool_source_messages(UserToolSource.model_validate(VALID_TOOL)) == []


def test_lint_user_tool_source_messages_put_errors_first_and_skip_network_linters(monkeypatch):
    context = LintContext(level=LintLevel.SILENT)
    context.warn("a warning", linter="W")
    context.error("an error", linter="E")
    seen = {}

    def fake_context(tool_source, **kwds):
        seen.update(kwds)
        return context

    monkeypatch.setattr("galaxy.tool_util.lint.get_lint_context_for_tool_source", fake_context)
    messages = lint_user_tool_source_messages(UserToolSource.model_validate(VALID_TOOL))
    assert [(m.level, m.linter) for m in messages] == [("error", "E"), ("warning", "W")]
    assert seen["skip_types"] == list(NETWORK_LINTERS)


CONTAINER_REQUIREMENTS = [
    {
        "type": "container",
        "container": {"type": "docker", "container_id": "busybox"},
    },
    {"type": "container", "container_id": "busybox"},
    {"type": "container", "container": {"type": "docker"}},
    {"type": "container", "container": {"type": "docker", "container_id": " "}},
    {"type": "container", "container": "busybox"},
    {"type": "container"},
]


@pytest.mark.parametrize("requirement", CONTAINER_REQUIREMENTS)
def test_user_tool_model_rejects_container_requirements(requirement):
    with pytest.raises(ValidationError, match="set the top-level container field"):
        UserToolSource.model_validate(_doc(requirements=[requirement]))


def test_user_tool_model_requires_top_level_container():
    source = _doc()
    del source["container"]

    with pytest.raises(ValidationError, match="set the top-level container field"):
        UserToolSource.model_validate(source)


def test_user_tool_model_rejects_null_container():
    with pytest.raises(ValidationError, match="set the top-level container field"):
        UserToolSource.model_validate(_doc(container=None))


def test_parser_reads_top_level_container():
    _, containers, _, _, _ = YamlToolSource(_doc(requirements=None)).parse_requirements()

    assert len(containers) == 1
    assert containers[0].type == "docker"
    assert containers[0].identifier == "quay.io/biocontainers/python:3.13"


@pytest.mark.parametrize("requirement", CONTAINER_REQUIREMENTS)
def test_user_tool_parser_rejects_container_requirements(requirement):
    tool_source = YamlToolSource(_doc(requirements=[requirement]))

    with pytest.raises(ParseException, match="set the top-level container field"):
        tool_source.parse_requirements()


def test_linting_reports_unsupported_user_tool_container_requirement_once():
    tool_source = YamlToolSource(_doc(requirements=[CONTAINER_REQUIREMENTS[0]]))

    ctx = get_lint_context_for_tool_source(tool_source)

    assert [m.linter for m in ctx.error_messages] == ["ToolParse"]
    assert "set the top-level container field" in ctx.error_messages[0].message


@pytest.mark.parametrize("requirements", [[None], ["container"], {"type": "container"}])
def test_user_tool_parser_rejects_malformed_requirements_shape(requirements):
    tool_source = YamlToolSource(_doc(requirements=requirements))

    with pytest.raises(ParseException, match="requirements must be a list of mappings"):
        tool_source.parse_requirements()

    ctx = get_lint_context_for_tool_source(tool_source)
    assert [message.linter for message in ctx.error_messages] == ["ToolParse"]


NULL_EXPRESSION_LIB = [{"type": "javascript", "expression_lib": None}]


def test_user_tool_lint_reports_a_null_expression_lib_instead_of_raising():
    user_tool = UserToolSource.model_validate(_doc(requirements=NULL_EXPRESSION_LIB))
    messages = lint_user_tool_source_messages(user_tool)
    assert [(m.level, m.linter) for m in messages] == [("error", "ToolParse")]
    assert "must set expression_lib" in messages[0].message


def test_stored_user_tool_with_null_expression_lib_still_parses():
    user_tool = UserToolSource.model_validate(_doc(requirements=NULL_EXPRESSION_LIB))
    _, _, _, javascript, _ = YamlToolSource(user_tool.model_dump(by_alias=True)).parse_requirements()
    assert [requirement.expression_lib for requirement in javascript] == [None]


@pytest.mark.parametrize("requirement", CONTAINER_REQUIREMENTS)
def test_regular_yaml_ignores_container_requirements(requirement):
    source = _doc(container=None, requirements=[requirement])
    source["class"] = "GalaxyTool"
    tool_source = YamlToolSource(source)

    _, containers, _, _, _ = tool_source.parse_requirements()

    assert containers == []
