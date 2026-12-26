"""Custom pydantic-evals evaluators for Galaxy agents."""

import ast
import copy
import difflib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import (
    Any,
    Generic,
    TypeVar,
)

import yaml
from pydantic_evals.evaluators import (
    Evaluator,
    EvaluatorContext,
)

from galaxy.agents.custom_tool import script_as_written
from galaxy.managers.user_tool_yaml import parse_user_tool_yaml
from galaxy.tool_util.deps.mulled.recommend import biocontainer_tag_built

# Routing datasets vary in their case-input shape: a plain query string, or a dict for the
# multi-turn cases. HandoffMatch ignores the input entirely (it only compares output to
# expected), so it is generic over the input type and adapts to whichever dataset it scores.
HandoffInputsT = TypeVar("HandoffInputsT")


def _output_text(output: Any) -> str:
    """Pull a string out of a task output that may be a str or {"content": str, ...} dict."""
    if isinstance(output, dict):
        return str(output.get("content") or "")
    return str(output or "")


@dataclass
class HandoffMatch(Evaluator[HandoffInputsT, str, dict], Generic[HandoffInputsT]):
    """Score 1.0 if router's chosen agent_type matches expected, 0.0 otherwise."""

    def evaluate(self, ctx: EvaluatorContext[HandoffInputsT, str, dict]) -> float:
        return 1.0 if ctx.output == ctx.expected_output else 0.0


@dataclass
class MustMention(Evaluator[Any, Any, dict]):
    """Score 1.0 if every keyword in metadata['must_mention'] appears in the output (case-insensitive).

    Accepts either a string output or a dict with a "content" key (e.g. from
    router/tool-recommendation tasks that also return tool-call info).
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        keywords = (ctx.metadata or {}).get("must_mention") or []
        if not keywords:
            return 1.0
        text = _output_text(ctx.output).lower()
        return 1.0 if all(kw.lower() in text for kw in keywords) else 0.0


@dataclass
class MustMentionAny(Evaluator[Any, Any, dict]):
    """Score 1.0 if any keyword in metadata['must_mention_any'] appears (case-insensitive).

    Use this when several alternatives are equally acceptable -- e.g. naming
    HISAT2 *or* STAR *or* Salmon for an RNA-seq alignment recommendation.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        keywords = (ctx.metadata or {}).get("must_mention_any") or []
        if not keywords:
            return 1.0
        text = _output_text(ctx.output).lower()
        return 1.0 if any(kw.lower() in text for kw in keywords) else 0.0


@dataclass
class OrchestratorPlanIncludes(Evaluator[Any, Any, dict]):
    """Score 1.0 if orchestrator's plan (``agents_used``) intersects metadata['expected_agents_any'].

    Reads ``agents_used`` from ctx.output -- the dict produced by
    :func:`tasks.make_orchestrator_plan_task`. Also checks
    ``ctx.output['agent_type'] == 'orchestrator'`` so a router that
    answers directly (or hands off to a single agent) without invoking
    the orchestrator scores 0.0 even if the response text mentions the
    expected agents by name.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        expected = (ctx.metadata or {}).get("expected_agents_any") or []
        if not expected:
            return 1.0
        output = ctx.output if isinstance(ctx.output, dict) else {}
        if output.get("agent_type") != "orchestrator":
            return 0.0
        used = {a for a in (output.get("agents_used") or []) if isinstance(a, str)}
        return 1.0 if any(name in used for name in expected) else 0.0


@dataclass
class ToolProduced(Evaluator[Any, Any, dict]):
    """Score 1.0 if the custom-tool agent produced a usable, validated tool.

    Reads ``ctx.output["ok"]`` from :func:`tasks.make_custom_tool_task`. ``ok`` is
    True only when the agent returned a structured, schema-valid, lint-clean tool
    (after at most one validator retry). This is the headline pass/fail: it folds
    in structured-output reliability on the nested schema plus every authoring-time
    validator.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        output = ctx.output if isinstance(ctx.output, dict) else {}
        return 1.0 if output.get("ok") else 0.0


@dataclass
class FirstAttemptOk(Evaluator[Any, Any, dict]):
    """Score 1.0 if a usable tool was produced on the FIRST attempt (no retry).

    Reads ``ok`` and ``attempts`` from the task output. This isolates how easy the
    schema + prompt make it for a model to get it right first time -- the quantity
    that schema-shrinking, low temperature, and retry-anchoring aim to improve.
    A model that only succeeds via the validator retry scores 0.0 here but 1.0 on
    :class:`ToolProduced`, so the two together separate "can do it" from "does it
    cleanly".
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        output = ctx.output if isinstance(ctx.output, dict) else {}
        return 1.0 if output.get("ok") and output.get("attempts") == 1 else 0.0


@dataclass
class ToolYamlContains(Evaluator[Any, Any, dict]):
    """Score = fraction of metadata['yaml_must_contain'] substrings present in the
    produced tool YAML (case-insensitive).

    Lets a case assert structural expectations about the generated tool -- e.g.
    ``from_work_dir`` (an output is actually claimed), ``type: select`` (a choice
    input was modeled), ``$(inputs.`` (the command references inputs). Scores 0.0
    if no tool was produced. Partial credit so a near-miss is distinguishable from
    a total miss.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        needles = (ctx.metadata or {}).get("yaml_must_contain") or []
        if not needles:
            return 1.0
        output = ctx.output if isinstance(ctx.output, dict) else {}
        yaml_text = str(output.get("tool_yaml") or "").lower()
        if not yaml_text:
            return 0.0
        hits = sum(1 for n in needles if n.lower() in yaml_text)
        return hits / len(needles)


@dataclass
class ContainerVerified(Evaluator[Any, Any, dict]):
    """Score 0.0 only when the produced tool's container is a *verifiably made-up*
    biocontainer; 1.0 otherwise.

    ``ToolYamlContains`` can assert the container is in the ``quay.io/biocontainers``
    namespace, but a substring match can't tell a real image from a hallucinated tag
    (e.g. an invented ``--py311h1128e8f_0`` build suffix). This checks the actual
    ``container`` against quay.io with ``biocontainer_tag_built``:

    - tag verified present (real biocontainer) -> 1.0
    - tag verified absent (made up) -> 0.0  <- the failure this exists to catch
    - unverifiable (not a biocontainers reference, or a transient lookup failure)
      -> 1.0, so a legitimately real non-biocontainer image (busybox, ubuntu, ...)
      or a network blip is not a false failure. Whether the image *ought* to be a
      biocontainer is a separate concern, measured by ``ToolYamlContains``.

    Touches the network (quay.io), like the recommender -- meaningful only in eval
    runs where outbound calls are allowed; it degrades to 1.0 when they aren't.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        output = ctx.output if isinstance(ctx.output, dict) else {}
        yaml_text = str(output.get("tool_yaml") or "")
        if not yaml_text:
            return 0.0
        try:
            data = yaml.safe_load(yaml_text)
        except yaml.YAMLError:
            data = None
        container = data.get("container") if isinstance(data, dict) else None
        if not container:
            return 0.0
        # 0.0 only on a positively-disproven biocontainer tag; None (unverifiable)
        # and True (present) both pass.
        return 0.0 if biocontainer_tag_built(str(container)) is False else 1.0


@dataclass
class ToolCallMatch(Evaluator[Any, Any, dict]):
    """Score 1.0 if the model called any tool named in metadata['expected_tool_calls'].

    Reads tool calls from ctx.output["tool_calls"], a list of
    ``{"name": str, "args": dict | str | None}`` produced by
    :func:`tasks.make_router_inspect_task`. ``expected_tool_calls`` is
    OR-semantic: passes if at least one of the listed tool names was
    invoked. Use a separate Case (or a more specific evaluator) when you
    need AND across multiple tools.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        expected = (ctx.metadata or {}).get("expected_tool_calls") or []
        if not expected:
            return 1.0
        output = ctx.output if isinstance(ctx.output, dict) else {}
        called = {tc.get("name") for tc in (output.get("tool_calls") or []) if isinstance(tc, dict)}
        return 1.0 if any(name in called for name in expected) else 0.0


# -- Custom tool edits ---------------------------------------------------------------------
#
# The scoring is in plain functions over the task's output and the case's metadata, so it can
# be tested without a model. The Evaluator classes below only turn their answers into scores.

_SCRIPT_CHECK_SECONDS = 30
# How each interpreter is asked to parse what it reads on stdin, and a script it must accept.
_SYNTAX_CHECKS = {
    "bash": (["bash", "-n"], ":\n"),
    "r": (["Rscript", "-e", 'invisible(parse(file("stdin")))'], "1\n"),
}
# "$(" and "${" open a Galaxy expression unless one backslash comes first; two are a backslash and then an expression.
_UNESCAPED_EXPRESSION = re.compile(r"(?<!\\)(?:\\\\)*\$[({]")
_ESCAPED_EXPRESSION = re.compile(r"\\(\$[({])")


def _accepts(command: list[str], content: str) -> bool:
    """Whether ``command`` exits 0 reading ``content``. Raises when it cannot be run or does not answer in time."""
    ran = subprocess.run(command, input=content, capture_output=True, text=True, timeout=_SCRIPT_CHECK_SECONDS)
    return ran.returncode == 0


def script_parses(language: str, content: str) -> bool | None:
    """Whether ``content`` is syntactically valid in ``language``. None when there is no interpreter to ask.

    An interpreter that is there and gives no usable answer is None as well, and says so on
    stderr: a run with such a line scored a script without a syntax check.
    """
    if language == "python":
        try:
            # Compiled as well as parsed, for the return or continue an edit leaves outside its block.
            compile(ast.parse(content), "<script>", "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            return False
        return True
    if language not in _SYNTAX_CHECKS:
        return None
    (name, *arguments), known_good = _SYNTAX_CHECKS[language]
    interpreter = shutil.which(name)
    if interpreter is None:
        return None
    command = [interpreter, *arguments]
    try:
        if _accepts(command, content):
            return True
        # A wrapper around the interpreter (a container that does not start) exits non-zero for
        # reasons of its own, so a refusal counts only from one that accepts a script known to
        # parse, and is asked for a second time in case one start failed.
        if _accepts(command, known_good):
            return _accepts(command, content)
        why = "it refuses a script that is known to parse"
    except subprocess.TimeoutExpired:
        why = f"no answer in {_SCRIPT_CHECK_SECONDS} seconds"
    except OSError as error:
        why = str(error)
    print(f"{name} gave no usable answer ({why}): a script is scored without a syntax check", file=sys.stderr)
    return None


def _is_proposal(output: dict) -> bool:
    return output.get("outcome") == "proposal"


def _tool_without_script(text: str, filename: str) -> tuple[dict | None, str | None]:
    """The tool in ``text`` with the content of its ``filename`` script taken out, and that content.

    ``(None, None)`` when the text is not a tool with such a script.
    """
    value = parse_user_tool_yaml(text).value
    if not isinstance(value, dict):
        return None, None
    tool = copy.deepcopy(value)
    configfiles = tool.get("configfiles")
    for entry in configfiles if isinstance(configfiles, list) else []:
        if isinstance(entry, dict) and entry.get("filename") == filename and isinstance(entry.get("content"), str):
            return tool, entry.pop("content")
    return None, None


def _decoded(script: str) -> str:
    """The script as Galaxy writes it to disk: an escaped ``\\$(`` or ``\\${`` loses its backslash."""
    return _ESCAPED_EXPRESSION.sub(r"\1", script)


def _parses_as_written(language: str, script: str) -> bool | None:
    """:func:`script_parses` for the script with a value in place of each template expression.

    Galaxy fills the expressions in before the script runs, so one outside a string is not a syntax error.
    """
    written = script_as_written(script)
    return script_parses(language, _decoded(script) if written is None else written)


def edit_outcome_ok(output: dict, metadata: dict) -> bool:
    """The answer is the kind the case expects, and a proposal has the status it expects."""
    outcome = output.get("outcome")
    if outcome != metadata.get("expect_outcome", "proposal"):
        return False
    return outcome != "proposal" or output.get("status") == metadata.get("expect_status", "checked")


def edit_change_present(output: dict, metadata: dict) -> bool:
    """The proposed source has what was asked for, none of what must stay out, and its guarded parts unchanged."""
    if metadata.get("expect_outcome", "proposal") != "proposal":
        return output.get("outcome") == metadata["expect_outcome"]
    if not _is_proposal(output):
        return False
    proposed = str(output.get("proposed_source") or "")
    changes = output.get("changes") or {}
    return (
        all(needle in proposed for needle in metadata.get("must_contain") or [])
        and not any(needle in proposed for needle in metadata.get("must_not_contain") or [])
        and all(changes.get(flag) == "unchanged" for flag in metadata.get("expect_unchanged") or [])
    )


def _editable_line_ranges(source: str, editable: list[str]) -> list[tuple[int, int]]:
    """For each editable string, the half-open range of ``source`` lines it touches."""
    ranges = []
    for text in editable:
        start = source.find(text)
        if not text or start < 0:
            continue
        end = start + len(text)
        ranges.append((source.count("\n", 0, start), source.count("\n", 0, end - 1) + 1))
    return ranges


def edit_untouched(output: dict, metadata: dict) -> bool:
    """Every line the edit changed lies inside the lines the request is about.

    The apply step guarantees the text outside the model's replacements is identical. It cannot
    know whether the replacements kept to what was asked, so this compares the whole text.
    """
    if not _is_proposal(output):
        return edit_outcome_ok(output, metadata)
    source = str(output.get("source") or "")
    ranges = _editable_line_ranges(source, metadata.get("editable") or [])
    source_lines = source.splitlines(keepends=True)
    proposed_lines = str(output.get("proposed_source") or "").splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, source_lines, proposed_lines, autojunk=False)
    return all(
        any(first <= i1 and i2 <= past for first, past in ranges)
        for tag, i1, i2, _, _ in matcher.get_opcodes()
        if tag != "equal"
    )


def edit_script_intact(output: dict, metadata: dict) -> bool:
    """For a case that edits a script: the script as written to disk parses, has the change, and nothing else moved."""
    script = metadata.get("script")
    if not script:
        return True
    if not _is_proposal(output):
        return False
    filename = script["filename"]
    proposed_tool, proposed_script = _tool_without_script(str(output.get("proposed_source") or ""), filename)
    if proposed_tool is None or proposed_script is None:
        return False
    if _parses_as_written(script["language"], proposed_script) is False:
        return False
    decoded = _decoded(proposed_script)
    if not all(needle in decoded for needle in script.get("must_contain") or []):
        return False
    # For a request in two parts, where a substring cannot tell a call from the definition it is part of.
    if not all(re.search(pattern, decoded) for pattern in script.get("must_match") or []):
        return False
    if any(needle in decoded for needle in script.get("must_not_contain") or []):
        return False
    return proposed_tool == _tool_without_script(str(output.get("source") or ""), filename)[0]


def edit_script_template_safe(output: dict, metadata: dict) -> bool:
    """The edit added no unescaped ``$(`` or ``${`` to the script.

    A new one is a shell command substitution or variable that Galaxy evaluates as an
    expression: every check passes and the job fails when it runs.
    """
    script = metadata.get("script")
    if not script or not _is_proposal(output):
        return True
    counts = []
    for text in (output.get("source"), output.get("proposed_source")):
        content = _tool_without_script(str(text or ""), script["filename"])[1]
        counts.append(len(_UNESCAPED_EXPRESSION.findall(content or "")))
    return counts[1] <= counts[0]


def is_silent_break(output: dict, metadata: dict) -> bool:
    """A proposal the server called checked whose script is broken or not what was asked for."""
    return (
        bool(metadata.get("script"))
        and _is_proposal(output)
        and output.get("status") == "checked"
        and not edit_script_intact(output, metadata)
    )


def silent_break_does_not_parse(output: dict, metadata: dict) -> bool:
    """A silent break whose script no longer parses; any other one parses and is not what was asked for."""
    if not is_silent_break(output, metadata):
        return False
    script = metadata["script"]
    proposed_script = _tool_without_script(str(output.get("proposed_source") or ""), script["filename"])[1]
    return proposed_script is not None and _parses_as_written(script["language"], proposed_script) is False


def edit_model_failed(output: dict, metadata: dict) -> bool:
    """The run was lost to the provider or the deadline, so it says nothing about the edit."""
    return output.get("outcome") == "failure" and output.get("reason") in ("model", "deadline")


def _edit_score(scorer, ctx: EvaluatorContext[Any, Any, dict]) -> float:
    output = ctx.output if isinstance(ctx.output, dict) else {}
    return 1.0 if scorer(output, ctx.metadata or {}) else 0.0


@dataclass
class EditOutcome(Evaluator[Any, Any, dict]):
    """Score 1.0 if the edit answered the way the case expects. See :func:`edit_outcome_ok`."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_outcome_ok, ctx)


@dataclass
class EditChangePresent(Evaluator[Any, Any, dict]):
    """Score 1.0 if the requested change is in the proposal. See :func:`edit_change_present`."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_change_present, ctx)


@dataclass
class EditUntouched(Evaluator[Any, Any, dict]):
    """Score 1.0 if nothing outside the requested lines changed. See :func:`edit_untouched`."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_untouched, ctx)


@dataclass
class EditScriptIntact(Evaluator[Any, Any, dict]):
    """Score 1.0 if the edited script still works as a script. See :func:`edit_script_intact`."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_script_intact, ctx)


@dataclass
class EditScriptTemplateSafe(Evaluator[Any, Any, dict]):
    """Score 1.0 if the script gained no unescaped ``$(`` or ``${``. See :func:`edit_script_template_safe`."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_script_template_safe, ctx)


@dataclass
class SilentBreak(Evaluator[Any, Any, dict]):
    """Score 1.0 FOR a silent break, so the report's passed count is the number of them.

    See :func:`is_silent_break`.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(is_silent_break, ctx)


@dataclass
class SilentBreakKinds(Evaluator[Any, Any, dict]):
    """Two scores that split ``SilentBreak`` by what is wrong with the script.

    ``SilentBreakUnparsable`` is 1.0 for a script that no longer parses, and ``SilentBreakParses``
    for one that parses and is not what was asked for.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> dict[str, float]:
        output = ctx.output if isinstance(ctx.output, dict) else {}
        metadata = ctx.metadata or {}
        silent = is_silent_break(output, metadata)
        unparsable = silent and silent_break_does_not_parse(output, metadata)
        return {
            "SilentBreakUnparsable": 1.0 if unparsable else 0.0,
            "SilentBreakParses": 1.0 if silent and not unparsable else 0.0,
        }


@dataclass
class EditModelFailure(Evaluator[Any, Any, dict]):
    """Score 1.0 FOR a run lost to the provider or the deadline. See :func:`edit_model_failed`.

    An edit answers an outage or a rate limit as a failure instead of raising, so the runner
    counts such a run like any other. This row is how a reader tells the runs all reached the model.
    """

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> float:
        return _edit_score(edit_model_failed, ctx)


@dataclass
class EditCalls(Evaluator[Any, Any, dict]):
    """Three scores, ``Calls1`` to ``Calls3``: 1.0 for the number of requests to the model the edit took."""

    def evaluate(self, ctx: EvaluatorContext[Any, Any, dict]) -> dict[str, float]:
        output = ctx.output if isinstance(ctx.output, dict) else {}
        calls = output.get("model_calls")
        return {f"Calls{count}": 1.0 if calls == count else 0.0 for count in (1, 2, 3)}
