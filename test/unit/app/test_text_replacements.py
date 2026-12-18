"""Unit tests for exact text replacements: the types and the apply step."""

import itertools

import pytest
from pydantic import ValidationError

from galaxy.agents.text_replacements import (
    AppliedTextReplacements,
    apply_text_replacements,
    normalize_line_endings,
    RejectedTextReplacements,
)
from galaxy.schema.agents import (
    TextReplacement,
    TextReplacementFailure,
)


def test_text_replacement_reason_is_optional():
    assert TextReplacement(old_text="a", new_text="b").reason == ""


def test_text_replacement_accepts_empty_and_unchanged_text():
    # The apply step reports these, so the model must not refuse them first.
    assert TextReplacement(old_text="", new_text="").old_text == ""


def test_text_replacement_schema_describes_itself():
    schema = TextReplacement.model_json_schema()
    assert schema["required"] == ["old_text", "new_text"]
    assert schema["description"]
    for name in ("old_text", "new_text", "reason"):
        assert schema["properties"][name]["description"]
        assert schema["properties"][name].keys() <= {"default", "description", "title", "type"}


def test_failure_optional_fields_default_to_none():
    failure = TextReplacementFailure(index=2, kind="not_found", message="m")
    assert (failure.occurrences, failure.conflicts_with) == (None, None)


def test_failure_kind_is_closed():
    with pytest.raises(ValidationError):
        TextReplacementFailure.model_validate({"index": 0, "kind": "fuzzy", "message": "m"})


SOURCE = (
    "# Count alignments; keep this comment.\n"
    "class: GalaxyUserTool\n"
    "id: samtools_flagstat\n"
    "container: quay.io/biocontainers/samtools:1.17--h00cdaf9_0\n"
    "shell_command: |\n"
    "  samtools flagstat $(inputs.bam.path) > stats.txt\n"
    "inputs:\n"
    "  - name: bam\n"
    "    type: data\n"
    "outputs:\n"
    "  - name: stats\n"
    "    type: data\n"
)
CRLF_SOURCE = SOURCE.replace("\n", "\r\n")
# SOURCE after TAG, TSV, RENAME and DROP below.
EDITED = (
    "class: GalaxyUserTool\n"
    "id: samtools_flagstat\n"
    "container: quay.io/biocontainers/samtools:1.21--h00cdaf9_0\n"
    "shell_command: |\n"
    "  samtools flagstat -O tsv $(inputs.bam.path) > stats.txt\n"
    "inputs:\n"
    "  - name: aligned\n"
    "    type: data\n"
    "outputs:\n"
    "  - name: stats\n"
    "    type: data\n"
)


def edit(old_text: str, new_text: str, reason: str = "") -> TextReplacement:
    return TextReplacement(old_text=old_text, new_text=new_text, reason=reason)


TAG = edit("samtools:1.17--h00cdaf9_0", "samtools:1.21--h00cdaf9_0", "newer samtools")
TSV = edit("samtools flagstat $(inputs", "samtools flagstat -O tsv $(inputs")
RENAME = edit("inputs:\n  - name: bam", "inputs:\n  - name: aligned")
DROP = edit("# Count alignments; keep this comment.\n", "")
MISSING = edit("id: fastqc", "id: x")
REPEATED = edit("    type: data\n", "    type: text\n")


def applied(source: str, edits: list[TextReplacement]) -> AppliedTextReplacements:
    result = apply_text_replacements(source, edits)
    assert isinstance(result, AppliedTextReplacements)
    return result


def rejected(source: str, edits: list[TextReplacement]) -> RejectedTextReplacements:
    result = apply_text_replacements(source, edits)
    assert isinstance(result, RejectedTextReplacements)
    return result


def outline(source: str, edits: list[TextReplacement]) -> list[tuple[int, str, int | None, int | None]]:
    return [(f.index, f.kind, f.occurrences, f.conflicts_with) for f in rejected(source, edits).failures]


def test_single_edit_replaces_only_its_range():
    result = applied(SOURCE, [TAG])
    assert result.text == SOURCE.replace("1.17", "1.21")
    assert result.source == SOURCE
    assert result.edits == [TAG]


def test_text_outside_the_edit_is_unchanged():
    source = "\tkey:  value  \n# caf\u00e9 \rnote\nTARGET\n\n  tail without newline"
    at = source.index("TARGET")
    result = applied(source, [edit("TARGET", "replaced twice as long")])
    assert result.text == source[:at] + "replaced twice as long" + source[at + len("TARGET") :]


def test_anchors_resolve_against_the_snapshot():
    # Applied one after the other this would give "C-C".
    assert applied("A-B", [edit("A", "B"), edit("B", "C")]).text == "B-C"


def test_edit_cannot_anchor_on_text_another_edit_inserts():
    assert outline("A", [edit("A", "B"), edit("B", "C")]) == [(1, "not_found", 0, None)]


def test_batch_order_does_not_change_the_text():
    for batch in itertools.permutations([TAG, TSV, RENAME, DROP]):
        result = applied(SOURCE, list(batch))
        assert result.text == EDITED
        assert result.edits == list(batch)


def test_ranges_that_only_touch_both_apply():
    assert applied("abcd", [edit("cd", "Y"), edit("ab", "X")]).text == "XY"


def test_empty_new_text_deletes_the_anchor():
    assert applied(SOURCE, [DROP]).text == SOURCE[len(DROP.old_text) :]


def test_anchor_may_be_the_whole_source():
    assert applied("abc", [edit("abc", "xyz")]).text == "xyz"


def test_empty_batch_returns_the_source():
    result = applied(SOURCE, [])
    assert (result.source, result.text, result.edits) == (SOURCE, SOURCE, [])


def test_edits_that_cancel_out_still_apply():
    # Each edit changes its own range, so neither is a no_op; only the caller can see the text did not move.
    result = applied("abc", [edit("ab", "a"), edit("c", "bc")])
    assert (result.text, len(result.edits)) == ("abc", 2)


def test_empty_anchor_is_refused():
    assert outline(SOURCE, [edit("", "x")]) == [(0, "empty_anchor", None, None)]


def test_unchanged_text_is_refused():
    assert outline(SOURCE, [edit("id: samtools_flagstat", "id: samtools_flagstat")]) == [(0, "no_op", None, None)]


def test_missing_anchor_is_not_found():
    assert outline(SOURCE, [MISSING]) == [(0, "not_found", 0, None)]


@pytest.mark.parametrize(
    "anchor",
    [
        "container:  quay.io/biocontainers/samtools",  # one space too many
        "container:quay.io/biocontainers/samtools",  # one too few
        "  - name: bam \n",  # a trailing space the source does not have
        "\t- name: bam",  # tab for two spaces
        "Container: quay.io",  # case
        "# cafe\u0301",  # the accent decomposed (NFD); the source has it precomposed
    ],
)
def test_near_miss_anchor_is_not_found(anchor: str):
    source = "# caf\u00e9\n" + SOURCE
    assert outline(source, [edit(anchor, "x")]) == [(0, "not_found", 0, None)]


def test_repeated_anchor_reports_how_often_it_occurs():
    assert outline(SOURCE, [REPEATED]) == [(0, "ambiguous", 2, None)]


def test_overlapping_occurrences_are_counted():
    assert outline("aaa", [edit("aa", "b")]) == [(0, "ambiguous", 2, None)]
    assert outline("aaaa", [edit("aa", "b")]) == [(0, "ambiguous", 3, None)]
    # Anchors that start to repeat themselves and break off: a count that reuses what it already compared must back out.
    assert outline("aabaaabaaa", [edit("aabaaa", "b")]) == [(0, "ambiguous", 2, None)]
    assert outline("aaabaaabaab", [edit("aaab", "b")]) == [(0, "ambiguous", 2, None)]


def test_occurrences_match_a_count_at_every_position():
    # Two letters are enough to give an anchor every way of overlapping itself ("aba", "aabaa", "abab").
    texts = ["".join(letters) for length in range(1, 9) for letters in itertools.product("ab", repeat=length)]
    for source in texts:
        for anchor in texts:
            if len(anchor) > 5:
                break
            expected = sum(source.startswith(anchor, at) for at in range(len(source)))
            if expected == 1:
                applied(source, [edit(anchor, "-")])
            else:
                kind = "ambiguous" if expected else "not_found"
                assert outline(source, [edit(anchor, "-")]) == [(0, kind, expected, None)], (source, anchor)


def test_long_anchor_that_overlaps_itself_is_counted_exactly():
    assert outline("a" * 100_000, [edit("a" * 20_000, "b")]) == [(0, "ambiguous", 80_001, None)]


def test_overlapping_ranges_fail_the_later_edit():
    assert outline("abcdef", [edit("abcd", "X"), edit("cdef", "Y")]) == [(1, "overlap", None, 0)]
    assert outline("abcdef", [edit("cdef", "Y"), edit("abcd", "X")]) == [(1, "overlap", None, 0)]
    assert outline("abcdef", [edit("abcdef", "X"), edit("cd", "Y")]) == [(1, "overlap", None, 0)]
    assert outline("abcdef", [edit("cd", "Y"), edit("abcdef", "X")]) == [(1, "overlap", None, 0)]


def test_same_anchor_twice_overlaps():
    batch = [edit("id: samtools_flagstat", "id: a"), edit("id: samtools_flagstat", "id: b")]
    assert outline(SOURCE, batch) == [(1, "overlap", None, 0)]


def test_overlap_is_pairwise_and_names_the_lowest_earlier_edit():
    chain = [edit("01234", "a"), edit("34567", "b"), edit("6789", "c")]
    assert outline("0123456789", chain) == [(1, "overlap", None, 0), (2, "overlap", None, 1)]
    both = [edit("0123", "a"), edit("5678", "b"), edit("34567", "c")]
    assert outline("0123456789", both) == [(2, "overlap", None, 0)]
    # The two inner ranges are not neighbours of each other once sorted by start; both sit inside the first.
    inside = [edit("0123456789", "a"), edit("12", "b"), edit("56", "c")]
    assert outline("0123456789", inside) == [(1, "overlap", None, 0), (2, "overlap", None, 0)]


def test_edit_without_a_range_takes_no_part_in_overlap():
    # "type: data\noutputs:" occurs once and overlaps the first occurrence of REPEATED's anchor.
    assert outline(SOURCE, [REPEATED, edit("type: data\noutputs:", "x")]) == [(0, "ambiguous", 2, None)]


@pytest.mark.parametrize(
    "old_text,new_text,kind",
    [
        ("", "", "empty_anchor"),  # not no_op
        ("id: fastqc", "id: fastqc", "no_op"),  # not not_found
        ("    type: data\n", "    type: data\n", "no_op"),  # not ambiguous
        ("inputs:\r\n  - name: bam", "inputs:\n  - name: bam", "no_op"),  # equal once normalized
    ],
)
def test_first_applicable_kind_wins(old_text: str, new_text: str, kind: str):
    failures = rejected(SOURCE, [edit(old_text, new_text)]).failures
    assert [f.kind for f in failures] == [kind]
    assert failures[0].occurrences is None


def test_one_failure_rejects_the_whole_batch():
    result = rejected(SOURCE, [TAG, MISSING, TSV])
    assert [(f.index, f.kind) for f in result.failures] == [(1, "not_found")]
    assert result.source == SOURCE
    assert not hasattr(result, "text")


BAD_BATCH = [
    edit("", "x"),
    TAG,
    edit("class: GalaxyUserTool", "class: GalaxyUserTool"),
    MISSING,
    REPEATED,
    edit("1.17", "1.21"),  # inside TAG's range
]


def test_every_bad_edit_is_reported_in_index_order():
    assert outline(SOURCE, BAD_BATCH) == [
        (0, "empty_anchor", None, None),
        (2, "no_op", None, None),
        (3, "not_found", 0, None),
        (4, "ambiguous", 2, None),
        (5, "overlap", None, 1),
    ]


def test_failures_are_ordered_by_index_whatever_their_kind():
    batch = [edit("abcd", "X"), edit("cdef", "Y"), edit("zz", "q")]
    assert outline("abcdef", batch) == [(1, "overlap", None, 0), (2, "not_found", 0, None)]


def test_failure_messages():
    assert [f.message for f in rejected(SOURCE, BAD_BATCH).failures] == [
        "edits[0]: old_text is empty; give the exact text to replace, copied from the source.",
        "edits[2]: new_text is identical to old_text, so the edit changes nothing; drop it or change new_text.",
        "edits[3]: old_text does not occur in the source; copy it exactly, including whitespace and indentation.",
        (
            "edits[4]: old_text occurs 2 times in the source; "
            "extend it with surrounding text until it occurs exactly once."
        ),
        "edits[5]: the text it replaces overlaps the text edits[1] replaces; merge the two into one edit.",
    ]


def test_normalize_line_endings():
    assert normalize_line_endings("a\r\nb\rc\n") == "a\nb\rc\n"
    assert normalize_line_endings("") == ""
    # One pass: the first "\r" is a lone one and stays.
    assert normalize_line_endings("\r\r\n") == "\r\n"


def test_crlf_source_matches_lf_edit():
    result = applied(CRLF_SOURCE, [RENAME])
    assert result.source == SOURCE
    assert result.text == SOURCE.replace("name: bam", "name: aligned")


def test_crlf_edit_matches_lf_source_and_is_returned_normalized():
    given = edit("inputs:\r\n  - name: bam", "inputs:\r\n  - name: aligned", "rename the input")
    result = applied(SOURCE, [given])
    assert result.text == SOURCE.replace("name: bam", "name: aligned")
    assert result.edits == [edit("inputs:\n  - name: bam", "inputs:\n  - name: aligned", "rename the input")]
    assert given.old_text == "inputs:\r\n  - name: bam"  # the caller's object is not touched


def test_empty_batch_on_crlf_source_returns_lf():
    result = applied(CRLF_SOURCE, [])
    assert (result.source, result.text) == (SOURCE, SOURCE)


def test_rejected_source_is_normalized():
    assert rejected(CRLF_SOURCE, [MISSING]).source == SOURCE


def test_lone_carriage_return_is_content():
    assert applied("a\rb\nc\n", [edit("c", "d")]).text == "a\rb\nd\n"
    assert applied("a\rb\nc\n", [edit("a\rb", "ab")]).text == "ab\nc\n"
    # Text before the edit is never touched, so an edit can leave a CRLF behind a lone "\r".
    assert applied("a\rb", [edit("b", "\nb")]).text == "a\r\nb"
