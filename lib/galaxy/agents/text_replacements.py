"""Apply a batch of exact text replacements to a text, all or nothing."""

from collections.abc import Sequence
from dataclasses import dataclass

from galaxy.schema.agents import (
    TextReplacement,
    TextReplacementFailure,
    TextReplacementFailureKind,
)


@dataclass(frozen=True)
class AppliedTextReplacements:
    """A batch that applied. ``source`` and ``edits`` are the line-ending-normalized input."""

    source: str
    text: str
    edits: list[TextReplacement]


@dataclass(frozen=True)
class RejectedTextReplacements:
    """A batch that did not apply, with one failure per bad edit, ordered by index."""

    source: str
    failures: list[TextReplacementFailure]


def normalize_line_endings(text: str) -> str:
    """Turn CRLF into LF. A lone carriage return is content and stays."""
    return text.replace("\r\n", "\n")


def apply_text_replacements(
    source: str, edits: Sequence[TextReplacement]
) -> AppliedTextReplacements | RejectedTextReplacements:
    """Replace each edit's ``old_text`` in ``source`` with its ``new_text``.

    Every anchor is located in the same snapshot of the source, must occur there
    exactly once and must not overlap another edit's. One bad edit rejects the batch.
    """
    snapshot = normalize_line_endings(source)
    normalized = [
        TextReplacement(
            old_text=normalize_line_endings(edit.old_text),
            new_text=normalize_line_endings(edit.new_text),
            reason=edit.reason,
        )
        for edit in edits
    ]

    failures: list[TextReplacementFailure] = []
    # (start, end, index) of each edit that resolved, half-open, in batch order.
    ranges: list[tuple[int, int, int]] = []
    for index, edit in enumerate(normalized):
        located = _locate(snapshot, index, edit)
        if isinstance(located, TextReplacementFailure):
            failures.append(located)
        else:
            ranges.append((located, located + len(edit.old_text), index))

    # Every earlier range is compared, not just the neighbour by start: an edit
    # nested inside an earlier one is not adjacent to it once sorted.
    for position, (start, end, index) in enumerate(ranges):
        for earlier_start, earlier_end, earlier_index in ranges[:position]:
            if start < earlier_end and earlier_start < end:
                failures.append(
                    _failure(
                        index,
                        "overlap",
                        f"the text it replaces overlaps the text edits[{earlier_index}] replaces; "
                        "merge the two into one edit.",
                        conflicts_with=earlier_index,
                    )
                )
                break

    if failures:
        failures.sort(key=lambda failure: failure.index)
        return RejectedTextReplacements(source=snapshot, failures=failures)

    pieces: list[str] = []
    consumed = 0
    for start, end, index in sorted(ranges):
        pieces.append(snapshot[consumed:start])
        pieces.append(normalized[index].new_text)
        consumed = end
    pieces.append(snapshot[consumed:])
    return AppliedTextReplacements(source=snapshot, text="".join(pieces), edits=normalized)


def _locate(snapshot: str, index: int, edit: TextReplacement) -> int | TextReplacementFailure:
    """Where the edit's anchor starts in the snapshot, or why it has no single place."""
    if edit.old_text == "":
        return _failure(
            index, "empty_anchor", "old_text is empty; give the exact text to replace, copied from the source."
        )
    if edit.new_text == edit.old_text:
        return _failure(
            index,
            "no_op",
            "new_text is identical to old_text, so the edit changes nothing; drop it or change new_text.",
        )
    start = snapshot.find(edit.old_text)
    if start == -1:
        return _failure(
            index,
            "not_found",
            "old_text does not occur in the source; copy it exactly, including whitespace and indentation.",
            occurrences=0,
        )
    if snapshot.find(edit.old_text, start + 1) == -1:
        return start
    occurrences = _count_occurrences(snapshot, edit.old_text)
    return _failure(
        index,
        "ambiguous",
        f"old_text occurs {occurrences} times in the source; "
        "extend it with surrounding text until it occurs exactly once.",
        occurrences=occurrences,
    )


def _count_occurrences(text: str, pattern: str) -> int:
    """How often ``pattern`` occurs in ``text``, occurrences that overlap each other included.

    str.count skips overlapping hits ("aa" in "aaa"), and a str.find restarted one
    character after each hit compares the whole pattern again every time: on a long
    pattern that overlaps itself, a run of spaces say, that is hits times its length.
    This Knuth-Morris-Pratt pass reads each character of ``text`` once.
    """
    # borders[i] is the length of the longest proper prefix of pattern[: i + 1] that also ends it.
    borders = [0] * len(pattern)
    matched = 0
    for position in range(1, len(pattern)):
        while matched and pattern[position] != pattern[matched]:
            matched = borders[matched - 1]
        if pattern[position] == pattern[matched]:
            matched += 1
        borders[position] = matched

    occurrences = 0
    matched = 0
    for character in text:
        while matched and character != pattern[matched]:
            matched = borders[matched - 1]
        if character == pattern[matched]:
            matched += 1
        if matched == len(pattern):
            occurrences += 1
            # The next occurrence may start inside this one.
            matched = borders[matched - 1]
    return occurrences


def _failure(
    index: int,
    kind: TextReplacementFailureKind,
    detail: str,
    occurrences: int | None = None,
    conflicts_with: int | None = None,
) -> TextReplacementFailure:
    return TextReplacementFailure(
        index=index,
        kind=kind,
        message=f"edits[{index}]: {detail}",
        occurrences=occurrences,
        conflicts_with=conflicts_with,
    )
