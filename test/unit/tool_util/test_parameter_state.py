import pytest

from galaxy.exceptions import RequestParameterInvalidException
from galaxy.tool_util.parameters import (
    input_models_for_tool_source,
    JobInternalToolState,
    state as parameter_state,
)
from galaxy.tool_util_models.parameters import create_job_internal_model
from .test_parameter_test_cases import tool_source_for

MODEL_NAME = "select_comma_value (job internal model)"


@pytest.fixture
def model_builds(monkeypatch) -> list[str | None]:
    """Record the name of every job-internal model built while the test runs."""
    builds: list[str | None] = []

    def counting_create_job_internal_model(parameters, name=None):
        builds.append(name)
        return create_job_internal_model(parameters, name)

    monkeypatch.setattr(parameter_state, "create_job_internal_model", counting_create_job_internal_model)
    return builds


@pytest.fixture
def failing_model_builds(monkeypatch) -> list[str | None]:
    """Make every job-internal model build fail, recording each attempt."""
    attempts: list[str | None] = []

    def failing_create_job_internal_model(parameters, name=None):
        attempts.append(name)
        raise RequestParameterInvalidException("cannot model this tool")

    monkeypatch.setattr(parameter_state, "create_job_internal_model", failing_create_job_internal_model)
    return attempts


def test_lazy_parameter_model_builds_on_first_call_and_reuses_it(model_builds):
    job_internal_model = JobInternalToolState.lazy_parameter_model_for(_parameters(), name=MODEL_NAME)
    assert model_builds == []

    first, second = job_internal_model(), job_internal_model()

    assert first is second
    assert model_builds == [MODEL_NAME]


def test_lazy_parameter_model_raises_a_failed_build_on_every_call(failing_model_builds):
    job_internal_model = JobInternalToolState.lazy_parameter_model_for(_parameters(), name=MODEL_NAME)

    with pytest.raises(RequestParameterInvalidException, match="cannot model this tool"):
        job_internal_model()
    with pytest.raises(RequestParameterInvalidException, match="cannot model this tool"):
        job_internal_model()

    assert failing_model_builds == [MODEL_NAME, MODEL_NAME]


def _parameters():
    return input_models_for_tool_source(tool_source_for("select_comma_value"))
