"""
Custom tool creation agent for Galaxy.
"""

import ast
import asyncio
import logging
import re
import secrets
import shutil
import subprocess
from collections.abc import (
    Callable,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Literal,
)

import yaml
from cwl_utils.errors import SubstitutionError
from cwl_utils.expression import (
    needs_parsing,
    scanner,
)
from pydantic import (
    BaseModel,
    Field,
    field_validator,
    ValidationError,
)
from pydantic_ai import (
    Agent,
    capture_run_messages,
)
from pydantic_ai.exceptions import (
    AgentRunError,
    ModelAPIError,
    ModelHTTPError,
    UnexpectedModelBehavior,
)
from pydantic_ai.messages import (
    ModelResponse,
    ToolCallPart,
)

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.managers.user_tool_check import (
    check_user_tool_source,
    validate_user_tool_source,
)
from galaxy.managers.user_tool_yaml import (
    parse_user_tool_yaml,
    ParsedUserToolYaml,
    user_tool_yaml_parse_failure,
)
from galaxy.schema.agents import (
    ConfidenceLevel,
    ContainerVerification,
    CUSTOM_TOOL_EDIT_DEADLINE_SECONDS,
    CUSTOM_TOOL_EDIT_MAX_EDIT_CHARS,
    CUSTOM_TOOL_EDIT_MAX_EDITS,
    CUSTOM_TOOL_EDIT_MAX_SUMMARY_CHARS,
    CustomToolEditChange,
    CustomToolEditChanges,
    CustomToolEditFailure,
    CustomToolEditNoChange,
    CustomToolEditProposal,
    CustomToolEditRequest,
    CustomToolEditResponse,
    TextReplacement,
)
from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util.deps.mulled.recommend import (
    biocontainer_tag_built,
    ContainerRecommendation,
    MatchQuality,
    PackageSpec,
    QUAY_BIOCONTAINERS_PREFIX,
    recommend_container,
)
from galaxy.tool_util_models import (
    CondaPackage,
    format_validation_errors,
    UserToolSource,
    UserToolSourceAuthoringView,
)
from galaxy.tool_util_models.user_tool_check import (
    format_user_tool_problem,
    passes_all_checks,
    save_would_accept,
    stage_index,
    UserToolCheckResult,
    UserToolProblem,
)
from .base import (
    ActionSuggestion,
    ActionType,
    AgentResponse,
    AgentType,
    BaseGalaxyAgent,
    extract_structured_output,
    GalaxyAgentDependencies,
)
from .text_replacements import (
    apply_text_replacements,
    normalize_line_endings,
    RejectedTextReplacements,
)

log = logging.getLogger(__name__)

# Matches an interpreter invoking a script *file by name* in a shell_command, e.g.
# ``Rscript boxplot.R`` / ``python script.py`` / ``bash run.sh``. Deliberately
# conservative -- the script must immediately follow the interpreter (no flags in
# between), so inline-code forms like ``python -c "..."`` / ``Rscript -e "..."`` do
# NOT match (their flag isn't a filename). Under-matching is safe here (we'd just
# skip a check); over-matching would reject valid tools, so we don't.
_SCRIPT_INVOCATION_RE = re.compile(
    r"\b(?:python3?|Rscript|bash|sh|perl|ruby)\s+['\"]?(?P<script>[\w./-]+\.(?:py|R|r|sh|bash|pl|rb))\b"
)


def collect_script_invocation_problems(tool: UserToolSource) -> list[UserToolProblem]:
    """Report scripts ``shell_command`` hands to an interpreter by name that no configfile writes.

    ``Rscript boxplot.R`` with no ``configfiles`` entry for ``boxplot.R`` only runs if the image
    happens to ship that file, which neither the schema nor lint looks into. A script that comes
    in as an input (``$(inputs.script.path)``) is not reported.
    """
    command = tool.shell_command or ""
    provided = {
        name.strip().lstrip("./").rsplit("/", 1)[-1]
        for configfile in (tool.configfiles or [])
        for name in (configfile.filename, configfile.name)
        if name
    }
    problems: list[UserToolProblem] = []
    seen: set[str] = set()
    for match in _SCRIPT_INVOCATION_RE.finditer(command):
        token = match.group("script")
        if "$(" in token or "inputs." in token:
            continue
        base = token.lstrip("./").rsplit("/", 1)[-1]
        if base in seen:
            continue
        seen.add(base)
        if base not in provided:
            problems.append(
                UserToolProblem(
                    check="script_invocation",
                    severity="error",
                    message=(
                        f"shell_command runs '{token}' but no configfile creates it. Add a configfiles "
                        f"entry with filename '{base}' containing the script, or inline the script with an "
                        "interpreter flag (e.g. `python -c` / `Rscript -e`)."
                    ),
                    path=["shell_command"],
                )
            )
    return problems


def check_user_tool_source_for_agent(
    representation: UserToolSource | Any,
    container_allowlist: ContainerAllowlist | None,
) -> UserToolCheckResult:
    """The shared check of a user-defined tool with the agent's script check layered on.

    Saving cannot adopt the script check, because a script the command names may ship inside
    the container. A tool that fails the schema gets the script check listed as not run.
    """
    tool: UserToolSource | None
    if isinstance(representation, UserToolSource):
        tool = representation
    else:
        tool, _ = validate_user_tool_source(representation)
    result = check_user_tool_source(representation if tool is None else tool, container_allowlist)
    if tool is None:
        result.not_run.append("script_invocation")
    else:
        result.problems.extend(collect_script_invocation_problems(tool))
    return result


def _only_the_image_is_off_list(result: UserToolCheckResult) -> bool:
    return (
        bool(result.problems)
        and not result.not_run
        and all(problem.check == "container_allowlist" for problem in result.problems)
    )


def check_user_tool_text_for_agent(
    text: str, container_allowlist: ContainerAllowlist | None
) -> tuple[UserToolCheckResult, ParsedUserToolYaml]:
    """Read tool text as the editor does and run the agent's check on what it holds."""
    parsed = parse_user_tool_yaml(text)
    if parsed.problem is not None:
        result = user_tool_yaml_parse_failure(parsed.problem)
        result.not_run.append("script_invocation")
        return result, parsed
    return check_user_tool_source_for_agent(parsed.value, container_allowlist), parsed


@dataclass(frozen=True)
class CheckedToolText:
    """One version of a tool's text with what reading and checking it gave."""

    text: str
    parsed: ParsedUserToolYaml
    check: UserToolCheckResult

    @property
    def mapping(self) -> dict[str, Any] | None:
        """The parsed text when it holds a mapping, which is the only shape a tool can have."""
        value = self.parsed.value
        return value if isinstance(value, dict) else None


def checked_tool_text(text: str, container_allowlist: ContainerAllowlist | None) -> CheckedToolText:
    check, parsed = check_user_tool_text_for_agent(text, container_allowlist)
    return CheckedToolText(text=text, parsed=parsed, check=check)


def script_check_binds(snapshot: UserToolCheckResult) -> bool:
    """Whether an edit of this source has to pass the script check."""
    # A script the command names may ship inside the container, which is why saving skips this check. A
    # source that already fails it may be such a tool, so its edits are held to what saving accepts.
    return not any(problem.check == "script_invocation" for problem in snapshot.problems)


def changed_container(snapshot: CheckedToolText, result: CheckedToolText) -> str | None:
    """The image the edited text names, when the edit is what put it there."""
    edited = result.mapping
    if edited is None:
        return None
    container = edited.get("container")
    if not isinstance(container, str):
        return None
    original = snapshot.mapping
    if original is None:
        # With no parsed original to compare against, an image the original text never names counts as new.
        return container if container not in snapshot.text else None
    return container if original.get("container") != container else None


def edit_changes(snapshot: CheckedToolText, result: CheckedToolText) -> CustomToolEditChanges:
    """Which of the parts that decide what a tool runs differ between the two texts."""
    original, edited = snapshot.mapping, result.mapping

    def change(key: str) -> CustomToolEditChange:
        if original is None or edited is None:
            return "unknown"
        return "changed" if original.get(key) != edited.get(key) else "unchanged"

    return CustomToolEditChanges(
        container=change("container"), shell_command=change("shell_command"), scripts=change("configfiles")
    )


@dataclass(frozen=True)
class EditVerdict:
    """Whether an edited tool may be offered to the user."""

    offer: bool
    # Set when the edit is refused.
    reason: Literal["check", "container"] | None
    # Set when the edit is offered.
    status: Literal["checked", "has_problems"] | None
    # Why the edit was refused, in words fit for the model and the user alike; empty when it is offered.
    errors: list[str]
    # The sentence the user gets for a refusal that is not one of the reason's own checks.
    message: str | None = None


def judge_edit(
    snapshot: CheckedToolText, result: CheckedToolText, container_allowlist: ContainerAllowlist | None
) -> EditVerdict:
    """Decide whether ``result`` may be offered as an edit of ``snapshot``.

    An edit never stops at an earlier check stage than its source, never moves the container off the
    allow-list, and passes everything when its source would have saved. A source that was already broken
    can still get an offer, marked as having problems.
    """
    if _past_reading_limits(result.check):
        return _refused("check", _problem_lines(result.check))
    reached, original_reached = result.check.stage, snapshot.check.stage
    if stage_index(reached) < stage_index(original_reached):
        stopped_earlier = f"The edited tool stops at the {reached} stage; the original reached {original_reached}."
        return _refused("check", [stopped_earlier, *_problem_lines(result.check)])
    image = changed_container(snapshot, result)
    if image is not None and container_allowlist is not None:
        # Asked directly, because the checker never gets to the allow-list for a tool that fails the schema.
        rejection = container_allowlist.rejection(image)
        if rejection is not None:
            return _refused("container", [rejection])
    if save_would_accept(snapshot.check):
        required = passes_all_checks if script_check_binds(snapshot.check) else save_would_accept
        if not required(result.check):
            return _refused("check", _problem_lines(result.check))
    status: Literal["checked", "has_problems"] = "checked" if passes_all_checks(result.check) else "has_problems"
    return EditVerdict(offer=True, reason=None, status=status, errors=[])


def _refused(reason: Literal["check", "container"], errors: list[str], message: str | None = None) -> EditVerdict:
    return EditVerdict(offer=False, reason=reason, status=None, errors=errors, message=message)


_SCRIPT_SYNTAX_SECONDS = 5
# The tool's own checks never read a script, so their result lists nothing for this refusal.
_EDIT_BROKE_SCRIPT = "The edit left a script that no longer parses."


@dataclass(frozen=True)
class _ScriptSyntax:
    """What the server can tell about a script in the language its filename names."""

    # False when there is nothing here to ask or no answer came: an extension that is not Python or bash,
    # a template the expression scanner cannot read, a server with no bash, a check that ran out of time.
    judged: bool
    # What keeps the script from parsing. None when it parses, and when it was not judged.
    error: str | None = None


_NOT_JUDGED = _ScriptSyntax(judged=False)
_PARSES = _ScriptSyntax(judged=True)


def _script_syntax(filename: str, content: str) -> _ScriptSyntax:
    written = script_as_written(content)
    if written is None:
        return _NOT_JUDGED
    if filename.endswith(".py"):
        try:
            # Compiling runs none of it, and catches what parsing alone lets through: a return or a
            # continue left outside the block it belongs to.
            compile(ast.parse(written), filename, "exec", dont_inherit=True)
        except (SyntaxError, ValueError) as e:
            line = f" at line {e.lineno}" if isinstance(e, SyntaxError) and e.lineno else ""
            return _ScriptSyntax(judged=True, error=f"{getattr(e, 'msg', None) or e}{line}")
        except (MemoryError, RecursionError):
            # Nested deeper than this interpreter will follow, which says nothing about the tool's own.
            return _NOT_JUDGED
        return _PARSES
    if filename.endswith((".sh", ".bash")):
        bash = shutil.which("bash")
        if bash is None:
            return _NOT_JUDGED
        try:
            # -n reads the script without running any of it.
            checked = subprocess.run(
                [bash, "-n"], input=written, capture_output=True, text=True, timeout=_SCRIPT_SYNTAX_SECONDS
            )
        except (OSError, subprocess.TimeoutExpired):
            return _NOT_JUDGED
        if checked.returncode != 0:
            return _ScriptSyntax(judged=True, error=(checked.stderr.strip().splitlines() or ["syntax error"])[-1])
        return _PARSES
    return _NOT_JUDGED


def script_as_written(content: str) -> str | None:
    """A configfile's content as Galaxy writes it to disk, with a 0 where each template expression's value goes.

    None when the template does not scan. A 0 reads as a value inside a string and outside one. The rest
    follows ``cwl_utils.expression.interpolate``, which leaves content with no expression opener alone.
    """
    if not needs_parsing(content):
        return content
    parts = []
    scan = content.strip()
    try:
        while (window := scanner(scan)) is not None:
            start, end = window
            parts.append(scan[:start])
            if scan[start] == "$":
                parts.append("0")
            elif scan[start : end + 1] in ("\\$(", "\\${"):
                end += 1
                parts.append(scan[start + 1 : end])
            elif scan[start:end] == "\\\\":
                parts.append("\\")
            else:
                parts.append(scan[start:end])
            scan = scan[end:]
    except SubstitutionError:
        return None
    parts.append(scan)
    return "".join(parts)


def _scripts(tool: dict[str, Any] | None) -> dict[str, str]:
    scripts = {}
    configfiles = (tool or {}).get("configfiles")
    for configfile in configfiles if isinstance(configfiles, list) else []:
        if isinstance(configfile, dict):
            filename, content = configfile.get("filename"), configfile.get("content")
            if isinstance(filename, str) and isinstance(content, str):
                scripts[filename] = content
    return scripts


def broken_scripts(snapshot: CheckedToolText, result: CheckedToolText) -> list[str]:
    """One line for each script that parsed in its language before the edit and does not after it.

    The checks of a tool never read a script, so without this an edit that drops a quote or an
    indent comes back as passing everything. A script that did not parse to begin with is left
    alone, since it may be written for an interpreter this one is not. So is one the server could
    not judge before the edit, and one the edit adds, which has no earlier form to hold it to.
    """
    before = _scripts(snapshot.mapping)
    lines = []
    for filename, content in _scripts(result.mapping).items():
        original = before.get(filename)
        if original is None or original == content or _script_syntax(filename, original) != _PARSES:
            continue
        error = _script_syntax(filename, content).error
        if error is not None:
            lines.append(
                f"The edit breaks the script '{filename}': it parsed before and now does not ({error}). "
                "Check the quotes, brackets, line breaks and indentation of what you add."
            )
    return lines


def _past_reading_limits(check: UserToolCheckResult) -> bool:
    return any(
        problem.check == "yaml_parse" and problem.code in ("too_large", "too_many_aliases")
        for problem in check.problems
    )


def _problem_lines(check: UserToolCheckResult) -> list[str]:
    lines = [format_user_tool_problem(problem) for problem in check.problems]
    if check.not_run:
        lines.append(f"These checks did not run: {', '.join(check.not_run)}.")
    return lines


class CustomToolEditBatch(BaseModel):
    """The changes to make to a tool's source, as exact text replacements.

    Return only the replacements, never the whole tool.
    """

    edits: list[TextReplacement] = Field(
        max_length=CUSTOM_TOOL_EDIT_MAX_EDITS,
        description=(
            "The replacements to make in the source. Leave it empty when the source already does what "
            "was asked or the request cannot be done."
        ),
    )
    summary: str = Field(
        max_length=CUSTOM_TOOL_EDIT_MAX_SUMMARY_CHARS,
        description="One or two sentences for the user: what the replacements change, or why there are none.",
    )

    @field_validator("edits")
    @classmethod
    def _refuse_an_oversized_edit(cls, edits: list[TextReplacement]) -> list[TextReplacement]:
        for index, edit in enumerate(edits):
            if max(len(edit.old_text), len(edit.new_text)) > CUSTOM_TOOL_EDIT_MAX_EDIT_CHARS:
                raise ValueError(
                    f"edits[{index}] has an old_text or new_text longer than "
                    f"{CUSTOM_TOOL_EDIT_MAX_EDIT_CHARS} characters"
                )
        return edits


@dataclass(frozen=True)
class EditRetry:
    """An answer that was refused, and why, for the prompt that asks the model to try again."""

    rejected: CustomToolEditBatch
    errors: list[str]


class CustomToolEditModelError(Exception):
    """A call to the model gave no usable batch of edits."""


# What the user is told about such a call: fixed sentences, with nothing the provider or the model said.
_EDIT_REQUEST_FAILED = "The request to the model failed."
_EDIT_ANSWER_UNUSABLE = "The model did not answer with a usable list of edits."


_EDIT_RETRY_NOTE = (
    'In ERRORS, edits[N] is entry N of "edits" in REJECTED_EDITS, counting from 0. '
    "None of those edits was applied: return a complete new set of edits against SOURCE."
)


def build_edit_prompt(
    request: CustomToolEditRequest, snapshot: str, retry: EditRetry | None = None, *, nonce: str | None = None
) -> str:
    """The user prompt for one edit call: the request as delimited blocks of data.

    ``snapshot`` is the source as the edits will be matched against it. Every block opens and closes
    with a line that carries ``nonce``, which must not occur in any block; one is drawn when none is given.
    """
    blocks = [("INSTRUCTION", request.instruction), ("SOURCE", snapshot)]
    if request.markers:
        markers = (
            f"line {marker.start_line}, column {marker.start_column} [{marker.severity}]: {marker.message}"
            for marker in request.markers
        )
        blocks.append(("MARKERS", "\n".join(markers)))
    if request.run_error is not None:
        blocks.append(("RUN_ERROR", request.run_error))
    if retry is not None:
        blocks.append(("REJECTED_EDITS", retry.rejected.model_dump_json(indent=2)))
        blocks.append(("ERRORS", "\n".join(retry.errors)))

    def in_a_block(candidate: str) -> bool:
        return any(candidate in text for _, text in blocks)

    if nonce is None:
        # Drawn for every prompt, never kept for a request: the model has seen the marker of an earlier
        # call, and a source that carries instructions could have it echoed into the batch a retry quotes.
        nonce = secrets.token_hex(8)
        while in_a_block(nonce):
            nonce = secrets.token_hex(8)
    elif in_a_block(nonce):
        raise ValueError("The nonce occurs in the text it has to delimit.")

    # The text goes in as it is, with nothing stripped: the edits are matched against it character for character.
    parts = [f"<<<{label} {nonce}\n{text}\n{label} {nonce}>>>" for label, text in blocks]
    if retry is not None:
        parts.append(_EDIT_RETRY_NOTE)
    return "\n\n".join(parts)


@dataclass(frozen=True)
class _EditedContainer:
    """What can be said about the image named by an edit the rules would offer."""

    verification: ContainerVerification
    note: str | None = None
    # Set when the registry has no such tag, which refuses the edit after all.
    missing: str | None = None


# One sentence for the user per way an answer is refused; the detail travels beside it.
_EDIT_REFUSED = {
    "apply": "The model's edits could not be matched to the tool source.",
    "check": "The edited tool did not pass the checks it has to pass.",
    "container": "The edits change the container to an image that is not allowed or does not exist.",
}


def _log_edit(request: CustomToolEditRequest, response: CustomToolEditResponse, edit_count: int) -> None:
    # Counts only: the source, the instruction and the edits are the user's tool and stay out of the log.
    log.info(
        "CustomTool: edit outcome=%s reason=%s model_calls=%d source_chars=%d edits=%d",
        response.outcome,
        response.reason if isinstance(response, CustomToolEditFailure) else None,
        response.model_calls,
        len(request.source),
        edit_count,
    )


def _find_validation_error(exc: BaseException) -> ValidationError | None:
    """Walk the exception cause chain looking for a pydantic ValidationError.

    pydantic-ai wraps validation failures inside UnexpectedModelBehavior after
    exhausting retries; the original ValidationError surfaces via __cause__.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ValidationError):
            return current
        current = current.__cause__ or current.__context__
    return None


def _invalid_attempt_yaml(messages: list[Any]) -> str | None:
    """Best-effort render of the model's last ``final_result`` tool-call arguments
    (the attempt that just failed schema validation) as YAML.

    On a schema-validation failure there's no constructed model to show back, but
    the raw rejected arguments are still in the captured run messages. Recovering
    them lets a validation-failure retry show the model its own output to patch in
    place, instead of regenerating blind. Returns None if the args can't be
    recovered (malformed JSON, no tool call, etc.).
    """
    for message in reversed(messages):
        for part in getattr(message, "parts", None) or []:
            if getattr(part, "part_kind", None) != "tool-call":
                continue
            if getattr(part, "tool_name", None) != "final_result":
                continue
            try:
                args = part.args_as_dict()
            except (ValueError, TypeError):
                return None
            # pydantic-ai returns a {"INVALID_JSON": "<raw>"} sentinel rather than
            # raising when the tool-call args aren't valid JSON; that's not a usable
            # prior attempt, so treat it as unrecoverable.
            if not isinstance(args, dict) or not args or set(args) == {"INVALID_JSON"}:
                return None
            return yaml.dump(args, default_flow_style=False, sort_keys=False)
    return None


class InferredDependencies(BaseModel):
    """Output of the dedicated container critic.

    The container critic reads only a tool's ``shell_command`` and configfiles and
    returns the conda packages needed to run them, so a verified biocontainer can
    be resolved from ``packages`` without the producer guessing an image tag.
    """

    packages: list[CondaPackage] = Field(default_factory=list)


class ToolEdit(BaseModel):
    """A single field-level fix the critic supplies so it can be applied
    deterministically -- no full re-roll of the tool.

    ``target`` selects what to edit; ``name`` identifies the input/output by its
    declared ``name`` (ignored for ``tool``); ``attribute`` is the field to set and
    ``value`` its new (string) text. Only a fixed, safe set of (target, attribute)
    pairs is applied (see ``CustomToolAgent._apply_one_edit``) -- anything else is a
    structural change the critic must route through ``needs_full_refine`` instead.
    """

    target: Literal["tool", "input", "output"]
    name: str | None = None
    attribute: Literal["label", "help", "description", "name", "shell_command"]
    value: str
    reason: str = ""


class CritiqueReport(BaseModel):
    """Structured critique returned by the quality critic.

    Issues are split between *clarity* (text the user reads -- description,
    labels, help text) and *idiomaticity* (tool shape -- defaults, exposed
    options). Container choice is out of scope -- the dedicated container critic
    owns it.

    The critic also supplies the *fixes*, not just the diagnosis:

    - ``edits`` are field-level patches applied deterministically to the validated
      tool, so the common clarity polish (labels, help, description) needs no
      second producer call and cannot regress unflagged fields.
    - ``needs_full_refine`` signals a change that can't be expressed as a field
      edit (adding an input/output, exposing a new parameter, ...); those fall
      back to a full producer re-roll using ``clarity_issues``/``idiomaticity_issues``.
    """

    clarity_issues: list[str] = Field(default_factory=list)
    idiomaticity_issues: list[str] = Field(default_factory=list)
    edits: list[ToolEdit] = Field(default_factory=list)
    needs_full_refine: bool = False
    summary: str = ""


@dataclass
class _ProducerFailure:
    """A failed production attempt.

    Carries the distilled validation/lint ``errors`` and -- when we have it -- the
    rendered ``prior_yaml`` of the attempt. Lint failures validate cleanly first,
    so the YAML exists and can be shown back to the model on retry to anchor the
    error list to a concrete artifact ("fix these problems in the YAML below")
    rather than asking it to regenerate blind. Schema-validation failures don't
    yield a rendered model, so ``prior_yaml`` is None there (addressed separately
    by an in-context continuation retry).
    """

    errors: list[str]
    prior_yaml: str | None = None
    # The draft itself when it got past the schema, for telling its author everything wrong with it.
    tool: UserToolSource | None = None


class CustomToolAgent(BaseGalaxyAgent):
    """Agent that creates custom Galaxy tools using UserToolSource schema.

    Requires a model with structured output support. If the configured model
    doesn't support structured output, returns an error guiding the operator
    to configure an appropriate model.

    Reflection: ``UserToolSource``'s pydantic validators catch structural
    issues at construction time. Two opt-in loops handle the remainder:

    - **Validator-driven retry** (default on): if the producer's output
      fails validation, the producer is re-called once with the structured
      error list and asked to fix specifically those issues. Cap of one
      retry.
    - **Quality critic + refine** (default off): an LLM critic reviews the
      validated tool for clarity / idiomaticity issues that pydantic can't
      see. If the critic flags significant issues, the producer is
      re-rolled once with the critique. Cap of one refine; if refinement
      breaks validation, the original tool is kept.

    Container resolution is a separate, opt-in concern (default off): the
    producer prompt only asks for a plausible image. When enabled, a dedicated
    **container critic** infers the conda packages from the tool's
    ``shell_command``/configfiles alone, a verified ``quay.io/biocontainers``
    image is resolved from them, and a deterministic gate applies it.

    The loops are gated on per-deployment config under
    ``inference_services.custom_tool``: ``validator_retry_enabled``,
    ``quality_critic_enabled``, and ``container_recommendation_enabled``.
    Default to validator-only behavior -- operators turn the critics on when
    they're willing to pay for the extra model calls.
    """

    agent_type = AgentType.CUSTOM_TOOL
    capability_blurb = (
        "Generate a Galaxy tool definition (XML/YAML) when you explicitly ask to wrap a command-line program."
    )
    DEFAULT_MAX_TOKENS = 16384

    def __init__(
        self,
        deps: GalaxyAgentDependencies,
        recommender: Callable[[Sequence[PackageSpec]], ContainerRecommendation] = recommend_container,
        tag_verifier: Callable[[str], bool | None] = biocontainer_tag_built,
    ):
        super().__init__(deps)
        self._critic_agent: Agent[GalaxyAgentDependencies, CritiqueReport] | None = None
        self._container_critic_agent: Agent[GalaxyAgentDependencies, InferredDependencies] | None = None
        self._edit_agent: Agent[GalaxyAgentDependencies, CustomToolEditBatch] | None = None
        # Injected so tests can supply fakes instead of patching the module globals
        # (and to keep unit tests off the network).
        self._recommender = recommender
        self._tag_verifier = tag_verifier

    def _requires_structured_output(self) -> bool:
        return True

    def _get_temperature(self) -> float:
        # Tool generation is schema-constrained structured output, not creative
        # prose. A low temperature converges faster and produces fewer invalid
        # drafts, which directly cuts the validator-retry round-trips this agent
        # would otherwise pay for. Operators can still override via
        # inference_services.custom_tool.temperature.
        return self._get_agent_config("temperature", 0.2)

    def _create_agent(self) -> Agent[GalaxyAgentDependencies, Any]:
        """Create agent with ``UserToolSourceAuthoringView`` as the output type.

        The authoring view is ``UserToolSource`` minus the ``tests`` block, which
        is ~70% of the full JSON schema. Targeting it shrinks the structured-output
        schema the model must satisfy (~150 KB -> ~33 KB) without weakening any tool
        validation -- a produced view is promoted to a full ``UserToolSource`` in
        ``_produce_tool``.

        Defaults retries to 0 because the agent's explicit reflection loop owns the
        validation retry (to provide a better prompt); operators can still override
        via inference_services.
        """
        return Agent(
            self._get_model(),
            deps_type=GalaxyAgentDependencies,
            output_type=UserToolSourceAuthoringView,
            system_prompt=self.get_system_prompt(),
            retries=self._get_retries(default=0),
        )

    def get_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "custom_tool_structured.md"
        return prompt_path.read_text()

    def _get_critic_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "custom_tool_critic.md"
        return prompt_path.read_text()

    def _get_container_critic_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "custom_tool_container_critic.md"
        return prompt_path.read_text()

    def _get_critic_agent(self) -> Agent[GalaxyAgentDependencies, CritiqueReport]:
        """Lazily build the quality critic. Same model as the producer by default;
        operators can override via ``inference_services.custom_tool.critic_model``.

        The critic has no tools and stays single-shot: it reviews clarity /
        idiomaticity only. Container choice is owned by the dedicated container
        critic + deterministic recommender gate, not by this critic.
        """
        if self._critic_agent is None:
            self._critic_agent = Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                output_type=CritiqueReport,
                system_prompt=self._get_critic_system_prompt(),
                retries=self._get_retries(),
            )
        return self._critic_agent

    def _get_container_critic_agent(self) -> Agent[GalaxyAgentDependencies, InferredDependencies]:
        """Lazily build the container critic.

        A focused, single-shot agent: its only input is the tool's
        ``shell_command``/configfiles and its only output is the conda packages
        needed to run them. No tools -- the deterministic recommender does the
        quay.io resolution from its package list.
        """
        if self._container_critic_agent is None:
            self._container_critic_agent = Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                output_type=InferredDependencies,
                system_prompt=self._get_container_critic_system_prompt(),
                retries=self._get_retries(),
            )
        return self._container_critic_agent

    def _get_edit_system_prompt(self) -> str:
        prompt_path = Path(__file__).parent / "prompts" / "custom_tool_edit.md"
        return prompt_path.read_text()

    def _get_edit_agent(self) -> Agent[GalaxyAgentDependencies, CustomToolEditBatch]:
        """Lazily build the agent that answers an edit request with text replacements. No tools."""
        if self._edit_agent is None:
            self._edit_agent = Agent(
                self._get_model(),
                deps_type=GalaxyAgentDependencies,
                output_type=CustomToolEditBatch,
                system_prompt=self._get_edit_system_prompt(),
                # Not configurable: the caller counts requests to the model and holds them to a ceiling,
                # and a retry inside a run would be a request it never sees.
                retries=0,
            )
        return self._edit_agent

    async def _run_edit_model(self, prompt: str) -> CustomToolEditBatch:
        """Make one request to the model for a batch of edits.

        Raises ``CustomToolEditModelError`` when the request fails or its answer is not a usable batch.
        """
        agent = self._get_edit_agent()
        try:
            with capture_run_messages() as messages:
                result = await agent.run(
                    prompt,
                    deps=self.deps,
                    model_settings={
                        "temperature": self._get_temperature(),
                        "max_tokens": self._get_max_tokens(),
                        # The provider's own client sends a request that failed twice more unless told
                        # not to, and those are requests the caller could not count either.
                        "max_retries": 0,
                    },
                )
        except (AgentRunError, OSError, ValueError) as e:
            # Only the kind of failure and an HTTP status are logged. A provider's error body and a
            # validation error can both quote the prompt or the answer, which hold the user's tool.
            kind = type(e).__name__
            if isinstance(e, ModelHTTPError):
                log.warning("CustomTool: edit model call failed (%s, status %d)", kind, e.status_code)
            elif isinstance(e, UnexpectedModelBehavior):
                # The request went through and what came back was no batch: prose, too many edits, no summary.
                log.warning("CustomTool: edit model answer was not usable (%s)", kind)
                raise CustomToolEditModelError(_EDIT_ANSWER_UNUSABLE) from e
            else:
                log.warning("CustomTool: edit model call failed (%s)", kind)
            raise CustomToolEditModelError(_EDIT_REQUEST_FAILED) from e
        answers = sum(
            isinstance(part, ToolCallPart)
            for message in messages
            if isinstance(message, ModelResponse)
            for part in message.parts
        )
        if answers > 1:
            # The run keeps the first answer and drops the rest without a word, so the batch it hands
            # back may be part of what the model meant, and its summary would not say so.
            log.warning("CustomTool: edit model answer was not usable (%d answers in one response)", answers)
            raise CustomToolEditModelError(_EDIT_ANSWER_UNUSABLE)
        batch = extract_structured_output(result, CustomToolEditBatch, log)
        if batch is None:
            raise CustomToolEditModelError(_EDIT_ANSWER_UNUSABLE)
        return batch

    async def edit(self, request: CustomToolEditRequest) -> CustomToolEditResponse:
        """Change the tool source in ``request`` as its instruction asks.

        The model answers with text replacements, which are applied to the source as it was sent. The
        source and the edited text are both checked, and the answer is a proposal, no change, or a failure.
        A batch that does not apply gets one more request to the model, and so does an edited text that
        is refused, so a request makes at most three. Nothing is stored.
        """
        response: CustomToolEditResponse
        # Reading the capability table, building the provider client, and parsing, checking and editing a
        # source of up to 100 KB all block, so each runs in a worker thread.
        capability_error = await asyncio.to_thread(self._validate_model_capabilities)
        if capability_error:
            response = CustomToolEditFailure(reason="model", message=capability_error, model_calls=0)
            _log_edit(request, response, edit_count=0)
            return response

        allowlist = self.deps.container_allowlist
        # The only place a line ending is touched here. The pass is not idempotent ("\r\r\n" becomes
        # "\r\n"), and the apply step makes it too, so that step is handed the source as it was sent.
        snapshot = await asyncio.to_thread(checked_tool_text, normalize_line_endings(request.source), allowlist)
        if snapshot.parsed.problem is not None and _past_reading_limits(snapshot.check):
            raise RequestParameterInvalidException(snapshot.parsed.problem.message)
        await asyncio.to_thread(self._get_edit_agent)

        model_calls = edit_count = 0
        apply_retry_left = check_retry_left = True
        retry: EditRetry | None = None
        try:
            async with asyncio.timeout(CUSTOM_TOOL_EDIT_DEADLINE_SECONDS):
                while True:
                    # Counted before the call, so one cut short by the deadline is counted too.
                    model_calls += 1
                    try:
                        batch = await self._run_edit_model(build_edit_prompt(request, snapshot.text, retry))
                    except CustomToolEditModelError as e:
                        response = CustomToolEditFailure(reason="model", message=str(e), model_calls=model_calls)
                        break
                    edit_count = len(batch.edits)
                    if not batch.edits:
                        response = CustomToolEditNoChange(summary=batch.summary, model_calls=model_calls)
                        break

                    applied = await asyncio.to_thread(apply_text_replacements, request.source, batch.edits)
                    if isinstance(applied, RejectedTextReplacements):
                        errors = [failure.message for failure in applied.failures]
                        if apply_retry_left:
                            apply_retry_left = False
                            retry = EditRetry(rejected=batch, errors=errors)
                            continue
                        response = CustomToolEditFailure(
                            reason="apply",
                            message=_EDIT_REFUSED["apply"],
                            errors=errors,
                            apply_failures=applied.failures,
                            model_calls=model_calls,
                        )
                        break
                    if applied.text == applied.source:
                        response = CustomToolEditNoChange(summary=batch.summary, model_calls=model_calls)
                        break

                    result = await asyncio.to_thread(checked_tool_text, applied.text, allowlist)
                    verdict = judge_edit(snapshot, result, allowlist)
                    container = _EditedContainer(verification="unknown")
                    if verdict.offer:
                        container = await self._edited_container(snapshot, result)
                        if container.missing is not None:
                            verdict = _refused("container", [container.missing])
                    if verdict.offer:
                        broken = await asyncio.to_thread(broken_scripts, snapshot, result)
                        if broken:
                            verdict = _refused("check", broken, _EDIT_BROKE_SCRIPT)
                    if verdict.status is not None:
                        response = CustomToolEditProposal(
                            proposed_source=applied.text,
                            edits=applied.edits,
                            summary=batch.summary,
                            status=verdict.status,
                            check=result.check,
                            container_verification=container.verification,
                            container_note=container.note,
                            representation=result.mapping,
                            changes=edit_changes(snapshot, result),
                            model_calls=model_calls,
                        )
                        break
                    # A check the edit fails and a container it may not have share one more try.
                    if check_retry_left:
                        check_retry_left = False
                        retry = EditRetry(rejected=batch, errors=verdict.errors)
                        continue
                    reason = verdict.reason or "check"
                    response = CustomToolEditFailure(
                        reason=reason,
                        message=verdict.message or _EDIT_REFUSED[reason],
                        errors=verdict.errors,
                        check=result.check,
                        model_calls=model_calls,
                    )
                    break
        except TimeoutError:
            # Only the deadline gets here: a timeout of the provider's own is turned into a failed model
            # call where the call is made.
            response = CustomToolEditFailure(
                reason="deadline",
                message=f"No answer was ready within {CUSTOM_TOOL_EDIT_DEADLINE_SECONDS:g} seconds.",
                model_calls=model_calls,
            )
        _log_edit(request, response, edit_count)
        return response

    async def _edited_container(self, snapshot: CheckedToolText, result: CheckedToolText) -> _EditedContainer:
        """Report on the image of an edit the rules would offer, asking the registry when that is allowed."""
        original, edited = snapshot.mapping, result.mapping
        both_read = original is not None and edited is not None

        def state(verification: ContainerVerification) -> ContainerVerification:
            # Without a parsed form on both sides there is no container field to call changed or not.
            return verification if both_read else "unknown"

        image = changed_container(snapshot, result)
        if image is None:
            if original is not None and edited is not None and original.get("container") != edited.get("container"):
                # The edit took the image away or left something that is not one, so there is no tag to look up.
                return _EditedContainer(
                    "not_verified", note="The container was changed and no longer names an image to verify."
                )
            return _EditedContainer(state("unchanged"))
        if not self._container_recommendation_enabled():
            # The switch that lets generation reach the registry. With it off an edit makes no outbound call.
            return _EditedContainer(
                state("not_verified"),
                note="The container image was changed and its tag was not verified: this server does not look tags up.",
            )
        exists = await asyncio.to_thread(self._tag_verifier, image)
        if exists is False:
            return _EditedContainer(
                "unknown",
                missing=(
                    f"The container image '{image}' does not exist: its repository has no such tag. "
                    "Name an image and tag that exist, or leave the container as it was."
                ),
            )
        if exists is None:
            return _EditedContainer(
                state("unverifiable"),
                note="The container image was changed, and whether its tag exists could not be checked.",
            )
        return _EditedContainer(state("verified"))

    def _validator_retry_enabled(self) -> bool:
        return bool(self._get_agent_config("validator_retry_enabled", True))

    def _quality_critic_enabled(self) -> bool:
        return bool(self._get_agent_config("quality_critic_enabled", False))

    def _container_recommendation_enabled(self) -> bool:
        """Resolve the tool's container against quay.io biocontainers.

        Off by default and independent of the quality critic. When on, the
        dedicated container critic infers the conda packages from the tool's
        ``shell_command``/configfiles, the recommender resolves a verified image,
        and a deterministic gate applies it. Enabling it adds a focused model call
        plus an outbound network call (to quay.io) during the agent turn.
        """
        return bool(self._get_agent_config("container_recommendation_enabled", False))

    async def process(self, query: str, context: dict[str, Any] | None = None) -> AgentResponse:
        validation_error = self._validate_query(query)
        if validation_error:
            return self._validation_error_response(validation_error)

        capability_error = self._validate_model_capabilities()
        if capability_error:
            return self._capability_error_response(capability_error, query)

        try:
            attempts = 1
            # Changes a later stage made that failed the checker, so the tool it had was kept.
            dropped_changes: list[dict[str, Any]] = []
            produced = await self._produce_tool(query)
            if produced is None:
                return self._invalid_structured_output_response(query)

            if isinstance(produced, _ProducerFailure):
                # _produce_tool returns a _ProducerFailure when the producer hit a
                # pydantic ValidationError or lint failure. Retry once if enabled,
                # otherwise surface the issues to the user.
                if not self._validator_retry_enabled():
                    log.debug("CustomTool: validator retry disabled; failing with issues: %s", produced.errors)
                    return self._refused_draft_response(produced, query, attempts)
                attempts = 2
                log.info("CustomTool: model failed validation (%d issue(s)); retrying once", len(produced.errors))
                log.debug(
                    "CustomTool: first-attempt issues=%s; prior_yaml_available=%s",
                    produced.errors,
                    produced.prior_yaml is not None,
                )
                if produced.prior_yaml:
                    log.debug("CustomTool: rejected first attempt:\n%s", produced.prior_yaml)
                # Thread the prior attempt (when we have it) so the retry prompt can
                # anchor the error list to the YAML the model actually produced.
                retried = await self._produce_tool(query, retry_errors=produced.errors, prior_yaml=produced.prior_yaml)
                if retried is None:
                    log.warning(
                        "CustomTool: retry produced no usable structured output (issues fed back: %s)",
                        produced.errors,
                    )
                    return self._invalid_structured_output_response(query)
                if isinstance(retried, _ProducerFailure):
                    first, again = set(produced.errors), set(retried.errors)
                    log.warning(
                        "CustomTool: retry still invalid (%d issue(s)). "
                        "resolved=%s; persisted=%s; newly-introduced=%s",
                        len(retried.errors),
                        sorted(first - again) or "none",
                        sorted(first & again) or "none",
                        sorted(again - first) or "none",
                    )
                    return self._refused_draft_response(retried, query, attempts)
                log.info("CustomTool: retry recovered after %d first-attempt issue(s)", len(produced.errors))
                tool, tool_yaml, result = retried
            else:
                tool, tool_yaml, result = produced

            # Quality critic: clarity/idiomaticity only (container is resolved below).
            # The critic supplies the fixes, not just the diagnosis:
            #   - field-level ``edits`` are applied deterministically -- no second
            #     producer call, and they can't regress fields the critic didn't name.
            #     Edits that fail the checker are dropped, the shell_command ones first.
            #   - a structural change (``needs_full_refine``), or edits that don't apply
            #     or fail the schema, fall back to a full producer re-roll.
            # A re-roll is held to the attempt's gate, so it can trade an allowed image for one the
            # container stage then leaves alone. Keep the draft to return if that happens.
            draft = (tool, tool_yaml, result)
            if self._quality_critic_enabled():
                critique = await self._run_critic(tool_yaml, query)
                if critique is not None and critique.needs_full_refine:
                    log.info(
                        "CustomTool: critic requested full refine (%d clarity / %d idiomaticity issues)",
                        len(critique.clarity_issues),
                        len(critique.idiomaticity_issues),
                    )
                    tool, tool_yaml, result = await self._full_refine(
                        query, critique, tool, tool_yaml, result, dropped_changes
                    )
                elif critique is not None and critique.edits:
                    patched = self._apply_edits(tool, critique.edits)
                    if patched is None:
                        log.info("CustomTool: critic edits not applicable; falling back to full refine")
                        tool, tool_yaml, result = await self._full_refine(
                            query, critique, tool, tool_yaml, result, dropped_changes
                        )
                    else:
                        tool, tool_yaml = self._edits_that_pass(
                            (tool, tool_yaml), patched, critique.edits, dropped_changes
                        )

            # Container resolution (opt-in, critic-independent). The producer's own
            # image choice is a best guess; a dedicated container critic infers
            # the conda packages from the final tool's shell_command/configfiles, the
            # recommender resolves a verified quay.io image, and the deterministic
            # gate applies it. Run last so it sees the post-refine command.
            tool, tool_yaml = await self._resolve_container(tool, tool_yaml, dropped_changes)

            # The gates above leave an off-list image to the container stage, which may not replace
            # it, and none of them looks at a check that did not run.
            final_check = check_user_tool_source_for_agent(tool, self.deps.container_allowlist)
            if not passes_all_checks(final_check):
                messages = self._check_messages(final_check)
                draft_check = check_user_tool_source_for_agent(draft[0], self.deps.container_allowlist)
                if passes_all_checks(draft_check):
                    log.warning(
                        "CustomTool: refined tool failed the checker (%d issue(s)); returning the draft that passed",
                        len(messages),
                    )
                    tool, tool_yaml, result = draft
                    dropped_changes.append({"stage": "critic", "errors": messages})
                else:
                    # No version passed.
                    outcome: tuple[UserToolSource, str, Any] | _ProducerFailure
                    outcome = failure = _ProducerFailure(messages, prior_yaml=tool_yaml)
                    if attempts == 1 and self._validator_retry_enabled() and _only_the_image_is_off_list(final_check):
                        # The gates left the image to the container stage, so this problem has not had
                        # the retry it gets when that stage is off.
                        attempts = 2
                        log.info("CustomTool: the container stage left an off-list image; retrying once")
                        outcome = await self._retry_off_list_image(query, failure)
                    if isinstance(outcome, _ProducerFailure):
                        return self._refused_draft_response(outcome, query, attempts)
                    tool, tool_yaml, result = outcome
                    # A new draft: what the stages dropped, they dropped from the one it replaces.
                    dropped_changes.clear()

            return self._success_response(
                tool, tool_yaml, result, query, attempts=attempts, dropped_changes=dropped_changes
            )

        except (OSError, ValueError) as e:
            log.error(f"Tool creation error: {e}")
            return self._build_response(
                content=f"Failed to create tool: {str(e)}\n\nPlease try again with clear requirements.",
                confidence=ConfidenceLevel.LOW,
                method="error",
                query=query,
                error=str(e),
            )
        except ModelHTTPError as e:
            return self._handle_model_http_error(e, query)
        except UnexpectedModelBehavior as e:
            return self._handle_unexpected_model_behavior(e, query)

    async def _produce_tool(
        self,
        query: str,
        retry_errors: list[str] | None = None,
        critique: CritiqueReport | None = None,
        prior_yaml: str | None = None,
    ) -> tuple[UserToolSource, str, Any] | _ProducerFailure | None:
        """Run the producer agent. Returns (tool, yaml, raw_result), a
        ``_ProducerFailure``, or None.

        ``retry_errors`` and ``critique`` are mutually exclusive: each prepends a
        structured "fix specifically these issues" preamble to the original query.
        """
        prompt = self._build_producer_prompt(query, retry_errors=retry_errors, critique=critique, prior_yaml=prior_yaml)
        # Capture the run messages so that, on a schema-validation failure, we can
        # recover the model's rejected tool-call args and feed them back into the
        # retry (there's no constructed model to render in that case).
        with capture_run_messages() as messages:
            try:
                result = await self._run_with_retry(prompt)
                authored = extract_structured_output(result, UserToolSourceAuthoringView, log)
                if authored is None:
                    return None
                # The model authors against the slim view (no `tests`); promote to the
                # full UserToolSource so linting, serialization, and storage operate on
                # the canonical model. The view is a strict subset, so this never fails.
                tool = UserToolSource.model_validate(authored.model_dump(by_alias=True))
                tool_yaml = self._render_tool_yaml(tool)
                # Everything save checks (lint, the container allow-list, the templates), so a
                # tool handed back is one save takes, plus the agent's own check that a script
                # the command runs by name is materialized by a configfile.
                issues = self._draft_problem_messages(tool)
                if issues:
                    log.debug("CustomToolAgent check failure: %s", issues)
                    # The tool validated, so we have its rendered YAML -- carry it so a
                    # retry can show the model exactly what to fix in place.
                    return _ProducerFailure(issues, prior_yaml=tool_yaml, tool=tool)
                return tool, tool_yaml, result
            except UnexpectedModelBehavior as e:
                pydantic_error = _find_validation_error(e)
                if pydantic_error:
                    # No constructed model to show back, but recover the raw rejected
                    # args from the run messages so the retry can patch them in place.
                    return _ProducerFailure(
                        format_validation_errors(pydantic_error),
                        prior_yaml=_invalid_attempt_yaml(messages),
                    )
                raise e

    async def _retry_off_list_image(
        self, query: str, failure: _ProducerFailure
    ) -> tuple[UserToolSource, str, Any] | _ProducerFailure:
        """Ask the producer once more for a tool whose image the allow-list refused.

        Returns the new draft when it passes every check, and otherwise the failure to report.
        """
        try:
            retried = await self._produce_tool(query, retry_errors=failure.errors, prior_yaml=failure.prior_yaml)
        except (OSError, ValueError, ModelAPIError, UnexpectedModelBehavior) as e:
            # Without this call the draft came back with its problem, and a failed call must not cost it that.
            log.warning("CustomTool: the retry for an off-list image failed (%s); reporting the draft it was for", e)
            return failure
        if retried is None:
            # Nothing to read back, so the tool there is and its problems are still what to report.
            return failure
        if isinstance(retried, _ProducerFailure):
            return retried
        # The draft's own gate does not count an off-list image while the container stage is on.
        check = check_user_tool_source_for_agent(retried[0], self.deps.container_allowlist)
        if passes_all_checks(check):
            return retried
        return _ProducerFailure(self._check_messages(check), prior_yaml=retried[1])

    @staticmethod
    def _check_messages(result: UserToolCheckResult) -> list[str]:
        messages = [format_user_tool_problem(problem) for problem in result.problems]
        messages.extend(f"The '{name}' check did not run, so this tool cannot be confirmed." for name in result.not_run)
        return messages

    def _draft_problem_messages(self, tool: UserToolSource) -> list[str]:
        """One message per problem a draft is held to at its gate; none means the draft goes on.

        A retry lists these for the producer to fix. They are not everything: with container
        recommendation on an off-list image is left to the container stage, and checks that did
        not run are not consulted.
        """
        result = check_user_tool_source_for_agent(tool, self.deps.container_allowlist)
        # The container stage owns the image and runs later; counting an off-list one here
        # would spend the retry on something that stage is about to replace.
        image_is_pending = self._container_recommendation_enabled()
        return [
            format_user_tool_problem(problem)
            for problem in result.problems
            if not (image_is_pending and problem.check == "container_allowlist")
        ]

    @staticmethod
    def _build_producer_prompt(
        query: str,
        retry_errors: list[str] | None = None,
        critique: CritiqueReport | None = None,
        prior_yaml: str | None = None,
    ) -> str:
        if not retry_errors and not critique:
            return query

        # On a repair/refine turn, lead with the artifact being fixed so the error
        # list is anchored to something concrete, follow with the prominent,
        # numbered problems, and demote the original request to trailing reference
        # (it's secondary when patching a near-correct draft).
        sections: list[str] = []
        if prior_yaml:
            sections.append(
                "Your previous attempt is below. It is close -- fix it in place, do NOT "
                "rewrite it from scratch:\n\n"
                f"```yaml\n{prior_yaml}```"
            )

        if retry_errors:
            numbered = "\n".join(f"{i}. {e}" for i, e in enumerate(retry_errors, 1))
            target = "the YAML above" if prior_yaml else "your previous attempt"
            sections.append(
                f"That attempt failed validation. Fix every one of these problems in {target} "
                "and return the full corrected tool definition; leave everything else "
                f"unchanged:\n\n{numbered}"
            )
        elif critique:
            issue_lines: list[str] = []
            if critique.clarity_issues:
                issue_lines.append("Clarity issues:")
                issue_lines.extend(f"- {issue}" for issue in critique.clarity_issues)
            if critique.idiomaticity_issues:
                if issue_lines:
                    issue_lines.append("")
                issue_lines.append("Idiomaticity issues:")
                issue_lines.extend(f"- {issue}" for issue in critique.idiomaticity_issues)
            sections.append(
                "The previous attempt is structurally valid but a reviewer flagged "
                "the following quality issues:\n\n" + "\n".join(issue_lines) + "\n\n"
                "Re-generate the tool definition addressing those issues. Don't "
                "change parts the reviewer didn't flag."
            )

        sections.append("Original request (for reference):\n\n" + query)
        return "\n\n".join(sections)

    async def _run_critic(self, tool_yaml: str, query: str) -> CritiqueReport | None:
        """Run the quality critic. Returns None if the critic call fails."""
        critic = self._get_critic_agent()
        critic_prompt = (
            "Original request:\n\n"
            f"{query}\n\n"
            "Tool definition produced (already structurally validated):\n\n"
            f"```yaml\n{tool_yaml}```\n\n"
            "Critique this tool for clarity and idiomaticity, and supply the fixes: "
            "provide an `edits` entry for every field-level issue, or set "
            "`needs_full_refine` if a structural change is required."
        )
        try:
            result = await critic.run(critic_prompt, deps=self.deps)
            output = getattr(result, "output", None)
            if isinstance(output, CritiqueReport):
                return output
            log.warning("CustomTool: critic returned non-CritiqueReport output (%r); skipping refine", type(output))
            return None
        except (OSError, ValueError, ModelHTTPError, UnexpectedModelBehavior) as e:
            log.warning("CustomTool: critic call failed (%s); skipping refine", e)
            return None

    async def _full_refine(
        self,
        query: str,
        critique: CritiqueReport,
        tool: UserToolSource,
        tool_yaml: str,
        result: Any,
        dropped_changes: list[dict[str, Any]],
    ) -> tuple[UserToolSource, str, Any]:
        """Re-roll the whole tool to address ``critique``; keep the prior tool on failure.

        The fallback for changes the critic can't express as deterministic field
        edits (structural fixes) or when a patch fails to validate.
        """
        refined = await self._produce_tool(query, critique=critique, prior_yaml=tool_yaml)
        if isinstance(refined, tuple):
            return refined
        if isinstance(refined, _ProducerFailure):
            log.warning(
                "CustomTool: refinement broke validation (%d issue(s)); keeping pre-refine tool",
                len(refined.errors),
            )
            dropped_changes.append({"stage": "critic", "errors": refined.errors})
        return tool, tool_yaml, result

    def _apply_edits(self, tool: UserToolSource, edits: list[ToolEdit]) -> tuple[UserToolSource, str] | None:
        """Apply the critic's field-level ``edits`` deterministically.

        Mutates a dict copy of ``tool``, re-validates, and returns the patched
        ``(tool, yaml)``. Returns None if no edit applied or the result fails
        validation -- the caller then falls back to a full refine. Because only the
        named fields change, the patch can't regress anything the critic didn't flag.
        """
        data = tool.model_dump(by_alias=True)
        applied = sum(int(self._apply_one_edit(data, edit)) for edit in edits)
        if not applied:
            return None
        try:
            patched = UserToolSource.model_validate(data)
        except ValidationError as e:
            log.warning("CustomTool: critic edits failed validation (%s); falling back", e)
            return None
        return patched, self._render_tool_yaml(patched)

    def _edits_that_pass(
        self,
        unedited: tuple[UserToolSource, str],
        patched: tuple[UserToolSource, str],
        edits: list[ToolEdit],
        dropped_changes: list[dict[str, Any]],
    ) -> tuple[UserToolSource, str]:
        """The tool with all of the critic's edits, without its shell_command edits, or unedited.

        Whichever of those passes the checker first, in that order. No full refine follows a
        failure here: that is another model call for a change being dropped.
        """
        issues = self._draft_problem_messages(patched[0])
        if not issues:
            log.info("CustomTool: applied %d deterministic critic edit(s); no refine call", len(edits))
            return patched
        dropped_changes.append({"stage": "critic", "errors": issues})
        # shell_command is the one patchable field the template and script checks read, so a bad edit
        # to it should not cost the tool the edits to its labels and help.
        others = [edit for edit in edits if edit.attribute != "shell_command"]
        if others and len(others) < len(edits):
            without_command = self._apply_edits(unedited[0], others)
            if without_command is not None and not self._draft_problem_messages(without_command[0]):
                log.warning(
                    "CustomTool: critic's shell_command edit failed the checker (%d issue(s)); "
                    "applied its %d other edit(s)",
                    len(issues),
                    len(others),
                )
                return without_command
        log.warning("CustomTool: critic edits failed the checker (%d issue(s)); keeping the unedited tool", len(issues))
        return unedited

    # (target, attribute) pairs we apply deterministically. All are string-valued;
    # anything outside this set is a structural change the critic must route through
    # needs_full_refine instead.
    _PATCHABLE = {
        ("tool", "description"),
        ("tool", "name"),
        ("tool", "shell_command"),
        ("input", "label"),
        ("input", "help"),
        ("output", "label"),
    }

    @classmethod
    def _apply_one_edit(cls, data: dict[str, Any], edit: ToolEdit) -> bool:
        """Set a single field on the tool dict in place. Returns True if applied."""
        if (edit.target, edit.attribute) not in cls._PATCHABLE:
            return False
        if edit.target == "tool":
            data[edit.attribute] = edit.value
            return True
        # input / output: locate the entry by its declared name.
        collection = data.get("inputs" if edit.target == "input" else "outputs") or []
        for entry in collection:
            if isinstance(entry, dict) and entry.get("name") == edit.name:
                entry[edit.attribute] = edit.value
                return True
        return False

    async def _resolve_container(
        self, tool: UserToolSource, tool_yaml: str, dropped_changes: list[dict[str, Any]]
    ) -> tuple[UserToolSource, str]:
        """Pick a verified biocontainer for ``tool`` and apply it if warranted.

        No-op unless ``container_recommendation_enabled``. Otherwise: the container
        critic infers the conda packages from the command/configfiles, the
        recommender resolves an image, and the deterministic gate
        (``_should_override_container``) decides whether to rewrite. Returns the
        possibly-updated ``(tool, tool_yaml)``; the original pair on any miss.
        """
        if not self._container_recommendation_enabled():
            return tool, tool_yaml

        packages = await self._infer_packages(tool)
        if not packages:
            return tool, tool_yaml

        recommendation = await self._lookup_container(packages)
        if (
            recommendation.image is not None
            and self._container_differs(tool.container, recommendation.image)
            and await self._should_override_container(tool.container, recommendation.match_quality)
        ):
            rewritten = self._rewrite_container(tool, recommendation.image, dropped_changes)
            if rewritten is not None:
                log.info("CustomTool: rewrote container to verified biocontainer %s", recommendation.image)
                return rewritten
        return tool, tool_yaml

    async def _infer_packages(self, tool: UserToolSource) -> list[CondaPackage]:
        """Infer the tool's conda packages via the dedicated container critic.

        The critic sees only the ``shell_command`` and configfiles -- nothing else
        about the tool. Returns an empty list on any failure or when the command
        wraps no recognizable package, in which case the container is left as the
        producer wrote it.
        """
        critic = self._get_container_critic_agent()
        sections = [f"shell_command:\n\n{tool.shell_command}"]
        for configfile in tool.configfiles or []:
            name = configfile.filename or configfile.name or "configfile"
            sections.append(f"configfile ({name}):\n\n{configfile.content}")
        prompt = "Infer the conda packages required to run the following.\n\n" + "\n\n".join(sections)
        try:
            result = await critic.run(prompt, deps=self.deps)
            output = getattr(result, "output", None)
            if isinstance(output, InferredDependencies):
                return output.packages
            log.warning("CustomTool: container critic returned %r; skipping container resolution", type(output))
        except (OSError, ValueError, ModelHTTPError, UnexpectedModelBehavior) as e:
            log.warning("CustomTool: container critic failed (%s); skipping container resolution", e)
        return []

    async def _lookup_container(self, packages: Sequence[CondaPackage]) -> ContainerRecommendation:
        """Resolve a verified biocontainer for ``packages`` off the event loop.

        ``recommend_container`` is synchronous (``requests``) and never raises for
        a missing container or transient network error, so it is safe to offload.
        """
        specs = [PackageSpec(p.name, p.version) for p in packages]
        return await asyncio.to_thread(self._recommender, specs)

    async def _should_override_container(self, current: str | None, match_quality: MatchQuality) -> bool:
        """Decide whether to deterministically replace ``current`` with the recommendation.

        An ``EXACT_VERSION`` match always wins. A ``NAME_ONLY`` match wins unless
        ``current`` is a *verified-present* biocontainer (a deliberate, working pin
        we respect). So it overrides both a broken biocontainer tag AND an image
        that isn't a biocontainer at all (``rocker/...``, ``ubuntu``, ...) -- when
        container resolution is on, a verified biocontainer is preferred over an
        arbitrary registry image.
        """
        if match_quality == MatchQuality.EXACT_VERSION:
            return True
        if match_quality == MatchQuality.NAME_ONLY:
            if not self._is_biocontainer_ref(current):
                return True
            return await self._container_tag_missing(current)
        return False

    @staticmethod
    def _is_biocontainer_ref(container: str | None) -> bool:
        """True if ``container`` is a ``quay.io/biocontainers`` image reference."""
        return container is not None and container.strip().startswith(f"{QUAY_BIOCONTAINERS_PREFIX}/")

    async def _container_tag_missing(self, container: str | None) -> bool:
        """True only when ``container`` is positively verified absent from biocontainers.

        Offloads the synchronous ``requests``-based verifier and collapses its
        tri-state result: an unverifiable container (non-biocontainer image or a
        transient lookup failure) yields ``False`` so we never override on a guess.
        """
        if not container:
            return False
        verified = await asyncio.to_thread(self._tag_verifier, container)
        return verified is False

    @staticmethod
    def _container_differs(current: str | None, recommended: str | None) -> bool:
        if not recommended:
            return False
        return (current or "").strip() != recommended.strip()

    def _rewrite_container(
        self, tool: UserToolSource, image: str, dropped_changes: list[dict[str, Any]]
    ) -> tuple[UserToolSource, str] | None:
        """Return ``(tool, yaml)`` with the container replaced, or None if the checker refuses the result."""
        updated = tool.model_copy(update={"container": image})
        # A recommended image the server refuses must not displace the one the tool had.
        if problems := check_user_tool_source_for_agent(updated, self.deps.container_allowlist).problems:
            log.warning(
                "CustomTool: recommended container %s failed validation (%d issue(s)); keeping original",
                image,
                len(problems),
            )
            dropped_changes.append(
                {"stage": "container", "errors": [format_user_tool_problem(problem) for problem in problems]}
            )
            return None
        return updated, self._render_tool_yaml(updated)

    @staticmethod
    def _render_tool_yaml(tool: UserToolSource) -> str:
        """Render a tool as the minimal YAML shown to and saved by the user.

        ``exclude_defaults`` drops fields left at their schema default
        (``optional: false``, ``multiple: false``, ``precreate_directory: false``,
        empty ``requirements``, default ``format``, ...) so the output carries only
        what the author actually chose. The defaults reapply on load, so the
        stripped YAML round-trips to an identical tool -- it's purely cosmetic.
        ``exclude_none`` additionally drops unset optional fields.
        """
        tool_dict = tool.model_dump(by_alias=True, exclude_none=True, exclude_defaults=True)
        return yaml.dump(tool_dict, default_flow_style=False, sort_keys=False)

    def _capability_error_response(self, message: str, query: str) -> AgentResponse:
        return self._build_response(
            content=message,
            confidence=ConfidenceLevel.LOW,
            method="capability_check",
            query=query,
            suggestions=[
                ActionSuggestion(
                    action_type=ActionType.CONTACT_SUPPORT,
                    description="Contact your Galaxy administrator to configure AI tool generation",
                    parameters={},
                    confidence=ConfidenceLevel.HIGH,
                    priority=1,
                )
            ],
            error="model_capability",
            agent_data={"requires": "structured_output"},
        )

    def _invalid_structured_output_response(self, query: str) -> AgentResponse:
        return self._build_response(
            content="The model did not generate a valid tool definition.",
            confidence=ConfidenceLevel.LOW,
            method="text_fallback",
            query=query,
            error="invalid_structured_output",
        )

    def _refused_draft_response(self, failure: _ProducerFailure, query: str, attempts: int) -> AgentResponse:
        """Hand a draft that failed back to its author, with everything that is wrong with it."""
        errors = failure.errors
        if failure.tool is not None:
            # A retry is told what it is held to. The author gets the tool to fix by hand, so they hear
            # about all of it, an image the gates were leaving to the container stage included.
            check = check_user_tool_source_for_agent(failure.tool, self.deps.container_allowlist)
            errors = self._check_messages(check)
        return self._validation_failed_response(errors, query, attempts=attempts, rejected_yaml=failure.prior_yaml)

    def _validation_failed_response(
        self,
        validation_errors: list[str],
        query: str,
        attempts: int = 1,
        rejected_yaml: str | None = None,
    ) -> AgentResponse:
        log.warning(
            "CustomToolAgent produced a UserToolSource that failed validation: %s",
            validation_errors,
        )
        bullet_list = "\n".join(f"- {issue}" for issue in validation_errors)
        content = (
            "The model produced a tool definition, but it has problems "
            "that need to be fixed before it can be saved:\n\n"
            f"{bullet_list}"
        )
        agent_data: dict[str, Any] = {
            "validation_errors": validation_errors,
            # Number of producer calls made (1 = first attempt, 2 = a retry was
            # spent). Surfaced for offline benchmarking of schema/model quality.
            "attempts": attempts,
        }
        if rejected_yaml:
            # What the errors are about, so its author can fix it by hand. Not ``tool_yaml``: that key
            # means a tool ready to save. There is none when the model's output could not be read back.
            agent_data["rejected_tool_yaml"] = rejected_yaml
        return self._build_response(
            content=content,
            confidence=ConfidenceLevel.LOW,
            method="validation_error",
            query=query,
            error="validation_failed",
            agent_data=agent_data,
        )

    def _success_response(
        self,
        tool: UserToolSource,
        tool_yaml: str,
        result: Any,
        query: str,
        attempts: int = 1,
        dropped_changes: list[dict[str, Any]] | None = None,
    ) -> AgentResponse:
        response_content = f"""I've created a custom Galaxy tool:

```yaml
{tool_yaml}
```

**Tool ID**: {tool.id}
**Name**: {tool.name}
**Version**: {tool.version}
**Container**: {tool.container}

The tool is ready to be saved and used in Galaxy."""

        suggestions = [
            ActionSuggestion(
                action_type=ActionType.SAVE_TOOL,
                description="Save this tool to Galaxy",
                parameters={"tool_yaml": tool_yaml, "tool_id": tool.id},
                confidence=ConfidenceLevel.HIGH,
                priority=1,
            ),
        ]

        agent_data: dict[str, Any] = {
            "tool_id": tool.id,
            "tool_name": tool.name,
            "tool_yaml": tool_yaml,
            # 1 = produced on the first attempt, 2 = a validator retry was needed.
            # Surfaced for offline benchmarking of schema/model quality.
            "attempts": attempts,
        }
        if dropped_changes:
            # The tool returned is the last version that passed; these are the later changes it lost.
            agent_data["dropped_changes"] = dropped_changes
        return self._build_response(
            content=response_content,
            confidence=ConfidenceLevel.HIGH,
            method="structured",
            result=result,
            query=query,
            suggestions=suggestions,
            agent_data=agent_data,
        )

    def _handle_model_http_error(self, e: ModelHTTPError, query: str) -> AgentResponse:
        # Schema/grammar errors from model backends (vLLM, LiteLLM, etc.)
        error_str = str(e).lower()
        if "grammar" in error_str or "$defs" in error_str or "pointer" in error_str:
            log.warning(f"Tool creation schema error (model may not support complex JSON schemas): {e}")
            model = self._get_agent_config("model", "unknown")
            return self._build_response(
                content=(
                    f"The model '{model}' failed to generate a tool definition due to JSON schema limitations. "
                    "This typically happens with local inference backends (vLLM, LiteLLM proxies) that don't "
                    "support complex nested JSON schemas.\n\n"
                    "To resolve this, configure a model that fully supports structured output "
                    "(e.g., gpt-4o, claude-3-sonnet) via their native APIs."
                ),
                confidence=ConfidenceLevel.LOW,
                method="error",
                query=query,
                suggestions=[
                    ActionSuggestion(
                        action_type=ActionType.CONTACT_SUPPORT,
                        description="Contact support for help configuring a compatible model",
                        parameters={},
                        confidence=ConfidenceLevel.HIGH,
                        priority=1,
                    )
                ],
                error="schema_limitation",
                agent_data={"model": model},
            )
        raise e

    def _handle_unexpected_model_behavior(self, e: UnexpectedModelBehavior, query: str) -> AgentResponse:
        log.warning(f"Model failed to produce valid tool definition: {e}")
        model = self._get_agent_config("model", "unknown")
        return self._build_response(
            content=(
                f"The model '{model}' was unable to generate a valid tool definition after multiple attempts. "
                "This may indicate the model doesn't fully support the required structured output format.\n\n"
                "Try using a model with better structured output support (e.g., gpt-4o, claude-3-sonnet)."
            ),
            confidence=ConfidenceLevel.LOW,
            method="error",
            query=query,
            suggestions=[
                ActionSuggestion(
                    action_type=ActionType.CONTACT_SUPPORT,
                    description="Contact support for help configuring a compatible model",
                    parameters={},
                    confidence=ConfidenceLevel.HIGH,
                    priority=1,
                )
            ],
            error="validation_failure",
            agent_data={"model": model},
        )
