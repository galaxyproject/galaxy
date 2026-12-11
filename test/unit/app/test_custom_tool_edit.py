"""Unit tests for editing a user-defined tool with the custom tool agent."""

import pytest

# Skip entire module if pydantic_ai is not installed
pydantic_ai = pytest.importorskip("pydantic_ai")
from pydantic import (
    TypeAdapter,
    ValidationError,
)

from galaxy.managers.user_tool_yaml import USER_TOOL_YAML_MAX_CHARS
from galaxy.schema.agents import (
    CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS,
    CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS,
    CUSTOM_TOOL_EDIT_MAX_MARKERS,
    CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS,
    CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS,
    CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS,
    CustomToolEditFailure,
    CustomToolEditNoChange,
    CustomToolEditProposal,
    CustomToolEditRequest,
    CustomToolEditResponse,
)


class TestCustomToolEditModels:
    @pytest.mark.parametrize(
        "fields",
        [
            {"instruction": ""},
            {"instruction": "   "},
            {"instruction": "x" * (CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS + 1)},
            {"source": "x" * (CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS + 1)},
        ],
        ids=["empty_instruction", "blank_instruction", "long_instruction", "long_source"],
    )
    def test_request_rejects_over_limit(self, fields):
        with pytest.raises(ValidationError):
            CustomToolEditRequest(**{"instruction": "rename the output", "source": "class: GalaxyUserTool\n", **fields})

    def test_request_accepts_values_at_the_limits(self):
        request = CustomToolEditRequest(
            instruction="x" * CUSTOM_TOOL_EDIT_MAX_INSTRUCTION_CHARS, source="x" * CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS
        )
        assert len(request.source) == CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS
        # An empty buffer is a source like any other.
        empty = CustomToolEditRequest(instruction="start a tool", source="")
        assert (empty.source, empty.markers, empty.run_error) == ("", [], None)

    def test_request_trims_what_it_does_not_reject(self):
        markers = [{"message": f"problem {number}", "start_line": number + 1} for number in range(60)]
        markers[0]["message"] = "m" * 600
        request = CustomToolEditRequest(
            instruction="fix it",
            source="class: GalaxyUserTool\n",
            markers=markers,
            run_error="a" * 9_000 + "END",
        )
        assert len(request.markers) == CUSTOM_TOOL_EDIT_MAX_MARKERS == 50
        assert [marker.start_line for marker in request.markers] == list(range(1, 51))
        assert request.markers[0].message == "m" * CUSTOM_TOOL_EDIT_MAX_MARKER_MESSAGE_CHARS
        assert len(request.markers[0].message) == 500
        assert request.markers[1].message == "problem 1"
        assert (request.markers[1].severity, request.markers[1].start_column) == ("error", 1)
        assert request.run_error is not None
        assert len(request.run_error) == CUSTOM_TOOL_EDIT_RUN_ERROR_TAIL_CHARS == 8_000
        assert request.run_error.endswith("END")

        blank = CustomToolEditRequest(instruction="fix it", source="", run_error="  \n")
        assert blank.run_error is None

    def test_response_union_discriminates(self):
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        no_change = adapter.validate_python({"outcome": "no_change", "summary": "s", "model_calls": 1})
        assert isinstance(no_change, CustomToolEditNoChange)
        failure = adapter.validate_python({"outcome": "failure", "reason": "apply", "message": "m", "model_calls": 2})
        assert isinstance(failure, CustomToolEditFailure)
        assert (failure.errors, failure.apply_failures, failure.check) == ([], [], None)

    @pytest.mark.parametrize(
        "position", [{"start_line": 0}, {"start_line": 1, "start_column": 0}], ids=["line", "column"]
    )
    def test_request_rejects_a_marker_before_the_first_line_or_column(self, position):
        first = CustomToolEditRequest(
            instruction="fix it", source="", markers=[{"message": "m", "start_line": 1, "start_column": 1}]
        )
        assert (first.markers[0].start_line, first.markers[0].start_column) == (1, 1)
        with pytest.raises(ValidationError):
            CustomToolEditRequest(instruction="fix it", source="", markers=[{"message": "m", **position}])

    @staticmethod
    def _answers() -> dict[str, dict]:
        return {
            "proposal": {
                "outcome": "proposal",
                "proposed_source": "class: GalaxyUserTool\n",
                "edits": [{"old_text": "a", "new_text": "b"}],
                "summary": "s",
                "status": "has_problems",
                "check": {"stage": "schema", "not_run": ["lint"]},
                "container_verification": "unknown",
                "representation": None,
                "changes": {"container": "unknown", "shell_command": "unknown", "scripts": "unknown"},
                "model_calls": 1,
            },
            "no_change": {"outcome": "no_change", "summary": "s", "model_calls": 1},
            "failure": {"outcome": "failure", "reason": "model", "message": "m", "model_calls": 1},
        }

    def test_a_proposal_always_says_what_was_checked(self):
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        fields = self._answers()["proposal"]
        proposal = adapter.validate_python(fields)
        assert isinstance(proposal, CustomToolEditProposal)
        assert (proposal.check.stage, proposal.check.not_run) == ("schema", ["lint"])
        assert (proposal.representation, proposal.container_note, proposal.edits[0].reason) == (None, None, "")
        # Only the note has a default. Leaving out the check, the server's reading (null included) or
        # what changed is an error, never an empty answer.
        for name in fields:
            with pytest.raises(ValidationError):
                adapter.validate_python({key: value for key, value in fields.items() if key != name})

    @pytest.mark.parametrize("outcome, fewest", [("proposal", 1), ("no_change", 0), ("failure", 0)])
    def test_model_calls_stay_within_bounds(self, outcome, fewest):
        # A proposal takes at least one request to the model; the others can be decided without any.
        adapter: TypeAdapter[CustomToolEditResponse] = TypeAdapter(CustomToolEditResponse)
        fields = self._answers()[outcome]
        for model_calls in (fewest, CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS):
            assert adapter.validate_python({**fields, "model_calls": model_calls}).model_calls == model_calls
        for model_calls in (fewest - 1, CUSTOM_TOOL_EDIT_MAX_MODEL_CALLS + 1):
            with pytest.raises(ValidationError):
                adapter.validate_python({**fields, "model_calls": model_calls})

    def test_every_answer_is_told_apart_by_a_field_its_schema_requires(self):
        # What the API documents for a response. A discriminator that may be left out is no discriminator.
        for answer in (CustomToolEditProposal, CustomToolEditNoChange, CustomToolEditFailure):
            sent = answer.model_json_schema(mode="serialization")
            assert set(sent["required"]) == set(sent["properties"])
            assert "outcome" in sent["required"]
        # Reading one is unchanged: the defaults still apply.
        assert CustomToolEditNoChange.model_validate({"summary": "s", "model_calls": 1}).outcome == "no_change"

    def test_source_cap_matches_the_yaml_cap(self):
        # A source the request lets through must not then be too long to read.
        assert CUSTOM_TOOL_EDIT_MAX_SOURCE_CHARS == USER_TOOL_YAML_MAX_CHARS
