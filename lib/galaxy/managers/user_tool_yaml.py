"""Read the text of a user-defined tool the way the tool editor reads it.

The editor parses its buffer as YAML 1.2 (core schema, one document) and posts the result as JSON. Anything
that checks tool text on the server has to arrive at the same value, so this reads the parser's events and
resolves scalars itself instead of using a YAML 1.1 loader, and refuses what JSON cannot carry.

A value from here does not show that the editor can read the text. The parser used here accepts some layouts
the editor's refuses, among them a flow collection or a quoted scalar carried on to a line that is not
indented past its key, and a comment straight after a closing quote or bracket.
"""

import math
import re
from collections.abc import (
    Generator,
    Iterator,
)
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import (
    AliasEvent,
    CollectionStartEvent,
    DocumentStartEvent,
    Event,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)
from ruamel.yaml.scanner import Scanner

from galaxy.managers.user_tool_check import check_user_tool_source
from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util_models.user_tool_check import (
    UserToolCheckResult,
    UserToolProblem,
)

USER_TOOL_YAML_MAX_CHARS: int = 100_000
USER_TOOL_YAML_MAX_ALIASES: int = 50
_MAX_DEPTH = 100
# The editor's numbers are doubles: integers are exact only up to here, and a whole value is written
# without an exponent only below the second bound.
_MAX_EXACT_INTEGER = 2**53
_MIN_EXPONENT_FORM = 1e21

_NULL = re.compile(r"~|[Nn]ull|NULL|")
_TRUE = re.compile(r"[Tt]rue|TRUE")
_FALSE = re.compile(r"[Ff]alse|FALSE")
_DECIMAL = re.compile(r"[-+]?[0-9]+")
_OCTAL = re.compile(r"0o[0-7]+")
_HEXADECIMAL = re.compile(r"0x[0-9a-fA-F]+")
_NOT_FINITE = re.compile(r"[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)")
_FLOAT = re.compile(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)[eE][-+]?[0-9]+|[-+]?(?:\.[0-9]+|[0-9]+\.[0-9]*)")
# How a block scalar opens: its style, then an indentation digit and a chomping sign in either order.
_BLOCK_SCALAR_HEADER = re.compile(r"\s*[|>]([-+1-9]*)")
_SURROGATE = re.compile("[\ud800-\udfff]")


@dataclass(frozen=True)
class ParsedUserToolYaml:
    """What a tool's text holds, or the one problem that kept it from being read."""

    # dict, list, str, int, float, bool or None only; None as well when there is a problem.
    value: Any = None
    problem: UserToolProblem | None = None


class _Refused(Exception):
    def __init__(self, code: str, message: str, line: int | None = None, column: int | None = None):
        super().__init__(message)
        if line is not None and column is not None:
            message = f"{message} (line {line}, column {column})"
        self.problem = UserToolProblem(
            check="yaml_parse", severity="error", message=message, code=code, line=line, column=column
        )


@dataclass
class _OpenCollection:
    anchor: str | None
    # Counted as the value will be built: an alias inside counts as everything it stands for.
    nodes: int = 1
    # The characters of the scalars inside, counted the same way.
    chars: int = 0
    levels_below: int = 0


def parse_user_tool_yaml(
    text: str,
    *,
    max_chars: int = USER_TOOL_YAML_MAX_CHARS,
    max_aliases: int = USER_TOOL_YAML_MAX_ALIASES,
) -> ParsedUserToolYaml:
    """Read ``text`` as one YAML 1.2 document. An empty document is ``None`` with no problem."""
    try:
        if len(text) > max_chars:
            raise _Refused("too_large", f"The tool source is longer than {max_chars} characters.")
        return ParsedUserToolYaml(value=_build(_read_events(text, max_chars, max_aliases)))
    except _Refused as refused:
        return ParsedUserToolYaml(problem=refused.problem)


def user_tool_yaml_parse_failure(problem: UserToolProblem) -> UserToolCheckResult:
    """The result for a text that could not be read, so none of the checks of a tool ran."""
    return UserToolCheckResult(
        stage="parse",
        problems=[problem],
        not_run=["schema", "lint", "templates", "container_allowlist"],
    )


def check_user_tool_yaml(
    text: str, container_allowlist: ContainerAllowlist | None
) -> tuple[UserToolCheckResult, ParsedUserToolYaml]:
    """Read ``text`` and check what it holds as saving a tool does."""
    parsed = parse_user_tool_yaml(text)
    if parsed.problem is not None:
        return user_tool_yaml_parse_failure(parsed.problem), parsed
    return check_user_tool_source(parsed.value, container_allowlist), parsed


class _Scanner(Scanner):
    def scan_block_scalar_indentation(self) -> tuple[list[str], int, Any]:
        # The parser's own version refuses a block scalar whose first line is a few spaces and nothing
        # else when its text is indented further. YAML 1.2 and the editor read that line as an empty one,
        # and an editor that indents each new line leaves one above a script. This is the same scan
        # without the refusal.
        breaks = []
        indent = 0
        end_mark = self.reader.get_mark()
        while (character := self.reader.peek()) in " \r\n\x85\u2028\u2029":
            if character == " ":
                self.reader.forward()
                indent = max(indent, self.reader.column)
            else:
                breaks.append(self.scan_line_break())
                end_mark = self.reader.get_mark()
        return breaks, indent, end_mark


def _events(text: str) -> Generator[Event, None, None]:
    yaml = YAML(typ="safe", pure=True)
    yaml.Scanner = _Scanner
    try:
        for event in yaml.parse(text):
            if isinstance(event, ScalarEvent) and event.style in ("|", ">"):
                event.value += _missing_final_break(event, text)
            yield event
    except YAMLError as exc:
        raise _syntax_error(text, exc) from None
    except AssertionError:
        # The parser has no error of its own for a %YAML directive naming a version it does not know.
        raise _Refused("unsupported_value", "The tool source could not be read as YAML 1.2.") from None
    except (OverflowError, ValueError):
        # Nor for an escape such as "\U00110000", which names a character past the last one there is.
        raise _Refused("syntax", "YAML syntax error: an escape names a character that does not exist.") from None


def _missing_final_break(event: ScalarEvent, text: str) -> str:
    """The line break the editor reads at the end of a block scalar when the text stops on its last line."""
    # To the editor a block scalar with anything in it ends in a line break unless its header strips that
    # with "-". The parser leaves the break off when the text ends before it.
    if not event.value or event.value.endswith("\n"):
        return ""
    # The event starts at the scalar's anchor when it has one, and the header comes after that.
    after_anchor = event.start_mark.index + (len(event.anchor) + 1 if event.anchor else 0)
    header = _BLOCK_SCALAR_HEADER.match(text, after_anchor)
    return "" if header is None or "-" in header.group(1) else "\n"


def _read_events(text: str, max_chars: int, max_aliases: int) -> list[Event]:
    """Collect the document's events, giving up at the first one that goes over a limit.

    The limits are applied as each event arrives because the parser slows with the square of the nesting
    depth: reading everything first would let a small text of nothing but brackets run for minutes.
    """
    events: list[Event] = []
    documents = 0
    aliases = 0
    added_by_aliases = 0
    open_collections: list[_OpenCollection] = []
    # For each anchor seen so far, the node count, the characters and the nesting depth of what it names.
    anchors: dict[str, tuple[int, int, int]] = {}
    with closing(_events(text)) as stream:
        for event in stream:
            events.append(event)
            if isinstance(event, DocumentStartEvent):
                documents += 1
                if documents > 1:
                    raise _refused("multiple_documents", "The tool source holds more than one YAML document.", event)
                if event.version not in (None, (1, 2)):
                    raise _refused("unsupported_value", "The tool source must be YAML 1.2.", event)
            elif isinstance(event, (MappingStartEvent, SequenceStartEvent)):
                if len(open_collections) >= _MAX_DEPTH:
                    raise _too_deep(event)
                open_collections.append(_OpenCollection(event.anchor))
            elif isinstance(event, (MappingEndEvent, SequenceEndEvent)):
                closed = open_collections.pop()
                levels = closed.levels_below + 1
                if closed.anchor:
                    anchors[closed.anchor] = (closed.nodes, closed.chars, levels)
                _count(open_collections, closed.nodes, closed.chars, levels)
            elif isinstance(event, ScalarEvent):
                chars = len(event.value)
                if event.anchor:
                    anchors[event.anchor] = (1, chars, 0)
                _count(open_collections, 1, chars, 0)
            elif isinstance(event, AliasEvent):
                aliases += 1
                if aliases > max_aliases:
                    raise _refused(
                        "too_many_aliases", f"The tool source uses more than {max_aliases} YAML aliases.", event
                    )
                if event.anchor not in anchors:
                    raise _refused("syntax", "This alias names an anchor that is not defined before it.", event)
                nodes, chars, levels = anchors[event.anchor]
                if len(open_collections) + levels > _MAX_DEPTH:
                    raise _too_deep(event)
                added_by_aliases += nodes + chars
                # Only what aliases add is counted: without them a value holds no more nodes or characters
                # than its text does.
                if added_by_aliases > max_chars:
                    raise _refused("too_many_aliases", "The YAML aliases in the tool source expand too far.", event)
                _count(open_collections, nodes, chars, levels)
    return events


def _count(open_collections: list[_OpenCollection], nodes: int, chars: int, levels: int) -> None:
    if open_collections:
        parent = open_collections[-1]
        parent.nodes += nodes
        parent.chars += chars
        parent.levels_below = max(parent.levels_below, levels)


def _build(events: list[Event]) -> Any:
    anchors: dict[str, Any] = {}
    stream = iter(events)
    value = None
    for event in stream:
        if isinstance(event, (AliasEvent, MappingStartEvent, ScalarEvent, SequenceStartEvent)):
            value = _node(event, stream, anchors)
    return value


def _node(event: Event, stream: Iterator[Event], anchors: dict[str, Any]) -> Any:
    if isinstance(event, AliasEvent):
        # Each use gets a copy of its own, as it has once the editor's value has been through JSON.
        return deepcopy(anchors[event.anchor])
    # The parser puts nothing else where a node belongs.
    assert isinstance(event, (ScalarEvent, CollectionStartEvent))
    if event.tag is not None:
        raise _refused("unsupported_value", "YAML tags are not supported in a tool source.", event)
    value: Any
    if isinstance(event, ScalarEvent):
        if event.style == '"':
            value = _join_surrogate_pairs(event.value)
        else:
            value = event.value if event.style else _plain_scalar(event)
    elif isinstance(event, SequenceStartEvent):
        value = []
        while not isinstance(item := next(stream), SequenceEndEvent):
            value.append(_node(item, stream, anchors))
    else:
        value = {}
        while not isinstance(key_event := next(stream), MappingEndEvent):
            key = _node(key_event, stream, anchors)
            if not isinstance(key, str):
                raise _refused("unsupported_value", "Mapping keys must be strings.", key_event)
            if key in value:
                raise _refused("syntax", "This key is already in the mapping.", key_event)
            value[key] = _node(next(stream), stream, anchors)
    if event.anchor:
        anchors[event.anchor] = value
    return value


def _join_surrogate_pairs(text: str) -> str:
    """A double-quoted scalar with each escaped pair, such as "\\uD83D\\uDE03", as the one character it spells."""
    # The parser leaves the two halves apart, which no JSON answer can carry. The editor joins them. Half a
    # pair on its own is left as it is.
    if not _SURROGATE.search(text):
        return text
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "surrogatepass")


def _plain_scalar(event: ScalarEvent) -> Any:
    text = event.value
    if _NULL.fullmatch(text):
        return None
    if _TRUE.fullmatch(text):
        return True
    if _FALSE.fullmatch(text):
        return False
    try:
        if _DECIMAL.fullmatch(text):
            return _as_double(int(text))
        if _OCTAL.fullmatch(text):
            return _as_double(int(text[2:], 8))
        if _HEXADECIMAL.fullmatch(text):
            return _as_double(int(text[2:], 16))
        if _NOT_FINITE.fullmatch(text):
            raise OverflowError(text)
        if _FLOAT.fullmatch(text):
            return _as_double(float(text))
    except (OverflowError, ValueError):
        # ValueError is int() turning down more digits than it will read; the rest is a number past the
        # range of a double. The editor has no finite number for either, and JSON cannot write any other kind.
        raise _refused(
            "unsupported_value", "A number that is not finite cannot be stored in a tool source.", event
        ) from None
    return text


def _as_double(number: int | float) -> int | float:
    """The number as it reaches the server from the editor, where every number is a double."""
    if isinstance(number, int) and abs(number) <= _MAX_EXACT_INTEGER:
        return number
    number = float(number)
    if not math.isfinite(number):
        raise OverflowError(number)
    if number.is_integer() and abs(number) < _MIN_EXPONENT_FORM:
        # Written out as the double's shortest digits padded with zeros, which is not always its exact value.
        return int(Decimal(repr(number)))
    return number


def _refused(code: str, message: str, event: Event) -> _Refused:
    mark = event.start_mark
    if mark is None:
        return _Refused(code, message)
    return _Refused(code, message, mark.line + 1, mark.column + 1)


def _too_deep(event: Event) -> _Refused:
    return _refused("too_large", f"The tool source nests collections more than {_MAX_DEPTH} levels deep.", event)


def _syntax_error(text: str, exc: YAMLError) -> _Refused:
    # str(exc) would quote lines of the tool; the parser's own description of the problem does not.
    problem = getattr(exc, "problem", None) or getattr(exc, "reason", None) or "the text could not be read"
    context = getattr(exc, "context", None)
    message = f"YAML syntax error: {problem} {context}." if context else f"YAML syntax error: {problem}."
    mark = getattr(exc, "problem_mark", None)
    if mark is not None:
        return _Refused("syntax", message, mark.line + 1, mark.column + 1)
    position = getattr(exc, "position", None)
    if isinstance(position, int) and 0 <= position <= len(text):
        line_start = text.rfind("\n", 0, position) + 1
        return _Refused("syntax", message, text.count("\n", 0, position) + 1, position - line_start + 1)
    return _Refused("syntax", message)
