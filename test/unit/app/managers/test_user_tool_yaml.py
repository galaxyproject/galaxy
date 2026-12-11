import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from galaxy import version
from galaxy.managers.user_tool_check import check_user_tool_source
from galaxy.managers.user_tool_yaml import (
    check_user_tool_yaml,
    parse_user_tool_yaml,
    USER_TOOL_YAML_MAX_ALIASES,
    USER_TOOL_YAML_MAX_CHARS,
)
from galaxy.tool_util.deps.image_references import ContainerAllowlist

BIOCONTAINERS_ONLY = ContainerAllowlist(["quay.io/biocontainers/*"])

VALID_TOOL_YAML = """\
class: GalaxyUserTool
id: cat_user_tool
name: Cat user tool
version: 1.0.0
container: quay.io/biocontainers/coreutils:9.5
shell_command: cat '$(inputs.input.path)' > output.txt
inputs:
  - type: data
    name: input
    format: txt
outputs:
  - type: data
    name: output
    from_work_dir: output.txt
"""

# What parse() of the tool editor's yaml package (2.9.0) returns for each text, as saving receives it: the
# JSON of the parsed value read back. The expected values are that package's output and are not ours to adjust.
SAME_AS_CLIENT: list[tuple[str, Any]] = [
    # YAML 1.1 words stay strings
    ("a: yes", {"a": "yes"}),
    ("a: on", {"a": "on"}),
    ("a: NO", {"a": "NO"}),
    ("a: y", {"a": "y"}),
    ("a: true", {"a": True}),
    ("a: True", {"a": True}),
    ("a: TRUE", {"a": True}),
    ("a: tRUE", {"a": "tRUE"}),
    ("a: ~", {"a": None}),
    ("a: null", {"a": None}),
    ("a: Null", {"a": None}),
    ("a: NULL", {"a": None}),
    ("a:", {"a": None}),
    ("a: nULL", {"a": "nULL"}),
    # integers: decimal, 0o and 0x only, no underscores, no binary, no sign on 0o/0x
    ("a: 1_000", {"a": "1_000"}),
    ("a: 017", {"a": 17}),
    ("a: 0o17", {"a": 15}),
    ("a: 0O17", {"a": "0O17"}),
    ("a: +0o17", {"a": "+0o17"}),
    ("a: 0o8", {"a": "0o8"}),
    ("a: 0x1F", {"a": 31}),
    ("a: 0x1f", {"a": 31}),
    ("a: 0X1F", {"a": "0X1F"}),
    ("a: -0x1F", {"a": "-0x1F"}),
    ("a: 0b101", {"a": "0b101"}),
    ("a: +1", {"a": 1}),
    ("a: -0", {"a": 0}),
    ("a: -1", {"a": -1}),
    # numbers are doubles; a whole-valued one below 1e21 reaches save as an integer
    ("a: 1.5", {"a": 1.5}),
    ("a: .5", {"a": 0.5}),
    ("a: +.5", {"a": 0.5}),
    ("a: -1.50", {"a": -1.5}),
    ("a: 0.1", {"a": 0.1}),
    ("a: 1.0", {"a": 1}),
    ("a: 1.", {"a": 1}),
    ("a: -0.0", {"a": 0}),
    ("a: 1e3", {"a": 1000}),
    ("a: 1E3", {"a": 1000}),
    ("a: 1e+3", {"a": 1000}),
    ("a: 1.5e3", {"a": 1500}),
    ("a: 1e20", {"a": 100000000000000000000}),
    ("a: 1e21", {"a": 1e21}),
    ("a: 9007199254740991", {"a": 9007199254740991}),
    ("a: 9007199254740993", {"a": 9007199254740992}),
    ("a: 12345678901234567890", {"a": 12345678901234567000}),
    ("a: 123456789012345678901234567890", {"a": 1.2345678901234568e29}),
    ("a: -9007199254740993", {"a": -9007199254740992}),
    ("a: -12345678901234567890", {"a": -12345678901234567000}),
    ("a: -1e20", {"a": -100000000000000000000}),
    ("a: -1e21", {"a": -1e21}),
    ("a: -123456789012345678901234567890", {"a": -1.2345678901234568e29}),
    ("a: 1e", {"a": "1e"}),
    ("a: 0x", {"a": "0x"}),
    ("a: .", {"a": "."}),
    ("a: 1,000", {"a": "1,000"}),
    # no timestamps, no sexagesimals, no "=" value type
    ("a: 2001-12-14", {"a": "2001-12-14"}),
    ("a: 2001-12-14t21:59:43.10-05:00", {"a": "2001-12-14t21:59:43.10-05:00"}),
    ("a: 12:30:45", {"a": "12:30:45"}),
    ("a: 1:30", {"a": "1:30"}),
    ("a: =", {"a": "="}),
    # quoted and block scalars are strings
    ("a: 'yes'", {"a": "yes"}),
    ('a: "1_000"', {"a": "1_000"}),
    ("a: 'it''s'", {"a": "it's"}),
    ('a: "x\\ny"', {"a": "x\ny"}),
    ("a: ''", {"a": ""}),
    # quoting is how a tool keeps a number, a boolean or a null as text
    ('a: "1.0"', {"a": "1.0"}),
    ("a: '24.2'", {"a": "24.2"}),
    ("a: '1'", {"a": "1"}),
    ('a: "true"', {"a": "true"}),
    ('a: "null"', {"a": "null"}),
    ("a: '~'", {"a": "~"}),
    ("a: |\n  line1\n  line2\n", {"a": "line1\nline2\n"}),
    ("a: |-\n  line1\n  line2\n", {"a": "line1\nline2"}),
    ("a: |+\n  x\n\n", {"a": "x\n\n"}),
    ("a: >\n  line1\n  line2\n", {"a": "line1 line2\n"}),
    # a block scalar the text stops in still ends its last line, unless "-" strips the ending
    ("a: |\n  x", {"a": "x\n"}),
    ("a: |+\n  x", {"a": "x\n"}),
    ("a: |-\n  x", {"a": "x"}),
    ("a: |2-\n   x", {"a": " x"}),
    ("a: |-2\n   x", {"a": " x"}),
    ("a: |2\n   x", {"a": " x\n"}),
    ("a: >\n  x\n  y", {"a": "x y\n"}),
    ("a: >-\n  x\n  y", {"a": "x y"}),
    ("a: |\r\n  x\r\n  y", {"a": "x\ny\n"}),
    ("- |\n  x", ["x\n"]),
    ("a: &x |\n  x", {"a": "x\n"}),
    ("a: &x |-\n  x", {"a": "x"}),
    ("a: &a|- |\n  x", {"a": "x\n"}),
    ("shell_command: |\n  cat a |\n    sort", {"shell_command": "cat a |\n  sort\n"}),
    # a last line of nothing but indentation adds no line of its own, and one indented further does
    ("a: |\n  x\n  ", {"a": "x\n"}),
    ("a: |+\n  x\n  ", {"a": "x\n"}),
    ("a: |\n  x\n   ", {"a": "x\n \n"}),
    ("a: |", {"a": ""}),
    # a block scalar may open with lines of nothing but spaces, each with no more of them than its text has
    ("a:\n  content: |\n    \n      import sys\n", {"a": {"content": "\nimport sys\n"}}),
    ("a:\n  content: |\n      \n      import sys\n", {"a": {"content": "\nimport sys\n"}}),
    ("a: |\n \n   x\n", {"a": "\nx\n"}),
    ("a: |\n \n\n  \n   x\n", {"a": "\n\n\nx\n"}),
    ("a: |\n  \n \n   x\n", {"a": "\n\nx\n"}),
    ("a: |-\n \n   x\n   y\n", {"a": "\nx\ny"}),
    ("a: |+\n \n   x\n \n", {"a": "\nx\n\n"}),
    ("a: >\n \n   x\n   y\n", {"a": "\nx y\n"}),
    ("a: |\r\n \r\n   x\r\n", {"a": "\nx\n"}),
    ("a:\n  - b: |\n     \n        x\n          y\n", {"a": [{"b": "\nx\n  y\n"}]}),
    ("a: |\n \n   x\nb: |\n  \n    y\n", {"a": "\nx\n", "b": "\ny\n"}),
    ("a: |\n  \n   \nb: 1\n", {"a": "", "b": 1}),
    # inside the text such a line is an empty one, and spaces past the indentation are kept
    ("a: |\n   x\n \n   y\n", {"a": "x\n\ny\n"}),
    ("a: |\n   x\n     \n   y\n", {"a": "x\n  \ny\n"}),
    # "<<" is an ordinary key; aliases expand
    ("base: &b {x: 1}\nd:\n  <<: *b\n  y: 2", {"base": {"x": 1}, "d": {"<<": {"x": 1}, "y": 2}}),
    ("x: &a [1, 2]\ny: [*a, *a]", {"x": [1, 2], "y": [[1, 2], [1, 2]]}),
    ("? a\n: b", {"a": "b"}),
    # a character past the first 65,536 written as the two escapes JSON uses for it
    ('a: "\\uD83D\\uDE03"', {"a": "\U0001f603"}),
    ('a: "x\\uD83D\\uDE03y"', {"a": "x\U0001f603y"}),
    ('a: "\\U0001F603"', {"a": "\U0001f603"}),
    ("a: {}", {"a": {}}),
    ("a: []", {"a": []}),
    ("--- \na: 1\n...\n", {"a": 1}),
    # documents that are not mappings, and empty ones
    ("", None),
    ("# only a comment", None),
    ("- a\n- b", ["a", "b"]),
    ("just a string", "just a string"),
    ("true", True),
    ("12", 12),
]

# The client refuses these too.
REFUSED = [
    ("a: [1, 2", "syntax"),
    ("{a: 1", "syntax"),
    ("a: b: c", "syntax"),
    ("\ta: 1", "syntax"),
    ("a: - b", "syntax"),
    ("a: *nope", "syntax"),
    ("a: 1\na: 2", "syntax"),
    ("a: {b: 1, b: 2}", "syntax"),
    # an escape for a character past the last one Unicode has
    ('a: "\\U00110000"', "syntax"),
    ('a: "\\UFFFFFFFF"', "syntax"),
    # an opening line of spaces indented past the text of its block scalar
    ("a: |\n     \n   x\n", "syntax"),
    ("a:\n  content: |\n       \n      import sys\n", "syntax"),
    ("---\na: 1\n---\nb: 2", "multiple_documents"),
    ("a: 1\n...\nb: 2", "multiple_documents"),
]

# The client refuses these and the server reads them, so a value from the server does not show that the
# editor can read the text. Each row is the server's value.
READ_WHERE_THE_CLIENT_REFUSES: list[tuple[str, Any]] = [
    # a flow collection or a quoted scalar carried on to a line that is not indented past its key
    ("a: [a,\nb]", {"a": ["a", "b"]}),
    ("a: {b: 1,\nc: 2}", {"a": {"b": 1, "c": 2}}),
    ('a: "x\ny"', {"a": "x y"}),
    ("a:\n  b: 'x\n  y'", {"a": {"b": "x y"}}),
    # a comment straight after a closing quote or bracket
    ("a: 'x'#c", {"a": "x"}),
    ("a: [x]#c", {"a": ["x"]}),
    # a block scalar whose opening lines of spaces are indented past a first line that starts with "#"
    ("a: |\n  \n     \n    # c\n", {"a": ""}),
]

# The client returns a value for these; the server refuses instead of guessing.
STRICTER_THAN_CLIENT = [
    ("a: .inf", "unsupported_value"),
    ("a: -.INF", "unsupported_value"),
    ("a: +.inf", "unsupported_value"),
    ("a: .nan", "unsupported_value"),
    ("a: 1e400", "unsupported_value"),
    ("1: a", "unsupported_value"),
    ("true: b", "unsupported_value"),
    ("null: c", "unsupported_value"),
    ("[a, b]: c", "unsupported_value"),
    ("? [1, 2]\n: v", "unsupported_value"),
    ("a: !!str 123", "unsupported_value"),
    ("a: !!binary aGk=", "unsupported_value"),
    ("a: !custom x", "unsupported_value"),
    ("a: !!set {x, y}", "unsupported_value"),
    ("%YAML 1.1\n---\na: yes", "unsupported_value"),
    ("%YAML 1.3\n---\na: 1", "unsupported_value"),
    ("a:\t1", "syntax"),
    ("a: 1\t# c", "syntax"),
]


def _aliases(count: int) -> str:
    return "a: &x 1\nb: [" + ", ".join(["*x"] * count) + "]"


def _alias_bomb() -> str:
    # Ten entries per level and five levels of aliases: 50 aliases, over a million nodes once expanded.
    lines = ["l0: &l0 [" + ", ".join(["x"] * 10) + "]"]
    for level in range(1, 6):
        lines.append(f"l{level}: &l{level} [" + ", ".join([f"*l{level - 1}"] * 10) + "]")
    return "\n".join(lines) + "\n"


def _timed_code(text: str) -> tuple[str | None, float]:
    started = time.monotonic()
    parsed = parse_user_tool_yaml(text)
    elapsed = time.monotonic() - started
    assert parsed.value is None
    assert parsed.problem is not None
    return parsed.problem.code, elapsed


@pytest.mark.parametrize("text, expected", SAME_AS_CLIENT)
def test_same_as_client(text, expected):
    parsed = parse_user_tool_yaml(text)
    assert parsed.problem is None
    assert parsed.value == expected
    # Equality alone would let 1.0 stand in for 1, and the two are written differently.
    assert json.dumps(parsed.value) == json.dumps(expected)


@pytest.mark.parametrize("text, code", REFUSED + STRICTER_THAN_CLIENT)
def test_refused(text, code):
    parsed = parse_user_tool_yaml(text)
    assert parsed.value is None
    assert parsed.problem is not None
    assert parsed.problem.check == "yaml_parse"
    assert parsed.problem.severity == "error"
    assert parsed.problem.code == code
    assert parsed.problem.path is None


@pytest.mark.parametrize("text, expected", READ_WHERE_THE_CLIENT_REFUSES)
def test_read_where_the_client_refuses(text, expected):
    parsed = parse_user_tool_yaml(text)
    assert parsed.problem is None
    assert parsed.value == expected


def test_a_script_that_ends_the_text_reads_the_same_without_a_final_line_break():
    script = "configfiles:\n  - filename: count.py\n    content: |\n      import sys\n      print(len(sys.argv))"
    with_final_break = parse_user_tool_yaml(VALID_TOOL_YAML + script + "\n")
    assert with_final_break.value["configfiles"][0]["content"] == "import sys\nprint(len(sys.argv))\n"
    assert parse_user_tool_yaml(VALID_TOOL_YAML + script) == with_final_break
    windows = (VALID_TOOL_YAML + script).replace("\n", "\r\n")
    assert parse_user_tool_yaml(windows) == with_final_break


def test_syntax_problem_has_a_position():
    unclosed = parse_user_tool_yaml("a: 1\nb: [1, 2").problem
    assert unclosed is not None
    assert unclosed.line == 2
    assert unclosed.column is not None and unclosed.column >= 1
    # Text that stops early is reported where it stops, not on a line after it.
    for text in ("a: [", "a: 'x"):
        cut_short = parse_user_tool_yaml(text).problem
        assert cut_short is not None
        assert (cut_short.code, cut_short.line, cut_short.column) == ("syntax", 1, len(text) + 1)
    duplicate = parse_user_tool_yaml("a: 1\na: 2").problem
    assert duplicate is not None
    assert (duplicate.line, duplicate.column) == (2, 1)
    # The parser gives an offset and no line for a character it will not read at all.
    control_character = parse_user_tool_yaml("a: 1\nb: \x07").problem
    assert control_character is not None
    assert (control_character.code, control_character.line, control_character.column) == ("syntax", 2, 4)


def test_an_alias_is_a_copy_of_what_it_names():
    value = parse_user_tool_yaml("x: &a [1, 2]\ny: [*a, *a]").value
    assert value == {"x": [1, 2], "y": [[1, 2], [1, 2]]}
    # Three lists, as there are once the editor's value has been through JSON, not one list seen three times.
    assert value["y"][0] is not value["x"]
    assert value["y"][0] is not value["y"][1]


def test_nesting_cap():
    at_the_cap = parse_user_tool_yaml("[" * 100 + "]" * 100)
    assert at_the_cap.problem is None
    over_the_cap = parse_user_tool_yaml("[" * 101 + "]" * 101).problem
    assert over_the_cap is not None and over_the_cap.code == "too_large"

    # What an alias stands for nests as deep as if it were written out.
    sixty_deep = "a: &a " + "[" * 60 + "]" * 60 + "\n"
    within = parse_user_tool_yaml(sixty_deep + "b: " + "[" * 39 + "*a" + "]" * 39)
    assert within.problem is None
    beyond = parse_user_tool_yaml(sixty_deep + "b: " + "[" * 40 + "*a" + "]" * 40).problem
    assert beyond is not None and beyond.code == "too_large"


def test_caps():
    too_long = parse_user_tool_yaml("a" * (USER_TOOL_YAML_MAX_CHARS + 1))
    assert too_long.value is None
    assert too_long.problem is not None and too_long.problem.code == "too_large"

    at_the_alias_cap = parse_user_tool_yaml(_aliases(USER_TOOL_YAML_MAX_ALIASES))
    assert at_the_alias_cap.problem is None
    assert at_the_alias_cap.value == {"a": 1, "b": [1] * USER_TOOL_YAML_MAX_ALIASES}
    over_the_alias_cap = parse_user_tool_yaml(_aliases(USER_TOOL_YAML_MAX_ALIASES + 1))
    assert over_the_alias_cap.value is None
    assert over_the_alias_cap.problem is not None and over_the_alias_cap.problem.code == "too_many_aliases"

    bomb = _alias_bomb()
    assert len(bomb) < 1024 and bomb.count("*") == USER_TOOL_YAML_MAX_ALIASES
    code, elapsed = _timed_code(bomb)
    assert code == "too_many_aliases"
    assert elapsed < 1

    # Nothing but nesting, at the size cap. Reading has to stop at the depth cap: the parser slows with
    # the square of the depth, and reading all of this first would take minutes.
    half = USER_TOOL_YAML_MAX_CHARS // 2
    for text in ("[" * half + "]" * half, "[" * 99_000):
        code, elapsed = _timed_code(text)
        assert code == "too_large"
        assert elapsed < 2


def test_alias_expansion_counts_everything_inside_the_anchor():
    # Empty lists hold no characters, so only the count of nodes can refuse this.
    inner = "[" + ", ".join(["[]"] * 4) + "]"
    text = "a: &a [" + ", ".join([inner] * 3) + "]\nb: [" + ", ".join(["*a"] * 10) + "]"
    assert parse_user_tool_yaml(text).problem is None
    # Each alias stands for 16 nodes, so ten of them add more nodes than the text has characters.
    assert 16 * 10 > len(text)
    expanded = parse_user_tool_yaml(text, max_chars=len(text)).problem
    assert expanded is not None and expanded.code == "too_many_aliases"


def test_alias_expansion_counts_the_characters_it_repeats():
    text = "a: &a " + "x" * 1000 + "\nb: [" + ", ".join(["*a"] * 10) + "]"
    assert parse_user_tool_yaml(text).problem is None
    # Ten aliases add ten nodes, and ten thousand characters once the value is written out.
    expanded = parse_user_tool_yaml(text, max_chars=len(text)).problem
    assert expanded is not None and expanded.code == "too_many_aliases"


def test_caps_are_parameters():
    too_long = parse_user_tool_yaml("a: 1", max_chars=3).problem
    assert too_long is not None and too_long.code == "too_large"
    # A text exactly at the cap is read, whatever it ends in.
    at_the_cap = "a: |\n  x"
    assert parse_user_tool_yaml(at_the_cap, max_chars=len(at_the_cap)).value == {"a": "x\n"}
    one_alias = "a: &x 1\nb: *x"
    assert parse_user_tool_yaml(one_alias).value == {"a": 1, "b": 1}
    no_aliases_allowed = parse_user_tool_yaml(one_alias, max_aliases=0).problem
    assert no_aliases_allowed is not None and no_aliases_allowed.code == "too_many_aliases"


def test_check_user_tool_yaml_parse_failure():
    result, parsed = check_user_tool_yaml("a: [1, 2", BIOCONTAINERS_ONLY)
    assert result.stage == "parse"
    assert [problem.check for problem in result.problems] == ["yaml_parse"]
    assert result.problems == [parsed.problem]
    assert result.not_run == ["schema", "lint", "templates", "container_allowlist"]


def test_check_user_tool_yaml_delegates():
    result, parsed = check_user_tool_yaml(VALID_TOOL_YAML, BIOCONTAINERS_ONLY)
    assert parsed == parse_user_tool_yaml(VALID_TOOL_YAML)
    assert parsed.problem is None
    assert result == check_user_tool_source(parsed.value, BIOCONTAINERS_ONLY)
    assert (result.stage, result.problems, result.not_run) == ("rest", [], [])

    # An empty document parses; that it is not a tool is the schema's to say.
    empty, _ = check_user_tool_yaml("", BIOCONTAINERS_ONLY)
    assert empty.stage == "schema"


def test_module_does_not_load_agents():
    lib_dir = str(Path(version.__file__).resolve().parents[2])
    code = "import sys, galaxy.managers.user_tool_yaml; print('pydantic_ai' in sys.modules)"
    env = {**os.environ, "PYTHONPATH": lib_dir}
    result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"
