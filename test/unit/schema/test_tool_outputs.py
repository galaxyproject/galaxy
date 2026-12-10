import pytest
from pydantic import ValidationError

from galaxy.schema.tool_outputs import (
    MAX_OUTPUT_TAGS,
    ToolOutputActions,
)


@pytest.mark.parametrize(
    "rename, expected",
    [
        ("  sorted reads ", "sorted reads"),
        ("   ", None),
        ("", None),
    ],
)
def test_rename_is_stripped_and_blank_keeps_the_name(rename, expected):
    assert ToolOutputActions(rename=rename).rename == expected


@pytest.mark.parametrize("tag", ["two words", "name:", ".hidden", "group:x\ny"])
def test_rejects_invalid_tags(tag):
    with pytest.raises(ValidationError):
        ToolOutputActions(add_tags=[tag])


def test_rejects_too_long_rename():
    with pytest.raises(ValidationError):
        ToolOutputActions(rename="x" * 256)


@pytest.mark.parametrize("field", ["add_tags", "remove_tags"])
def test_limits_the_length_and_number_of_tags(field):
    longest = "x" * 255
    tags = [f"tag{i}" for i in range(MAX_OUTPUT_TAGS)]

    assert getattr(ToolOutputActions(**{field: [longest]}), field) == [longest]
    assert getattr(ToolOutputActions(**{field: tags}), field) == tags
    with pytest.raises(ValidationError):
        ToolOutputActions(**{field: [longest + "x"]})
    with pytest.raises(ValidationError):
        ToolOutputActions(**{field: [*tags, "one_more"]})
