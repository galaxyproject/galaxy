"""Unit tests for exact text replacements: the types and the apply step."""

import pytest
from pydantic import ValidationError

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
