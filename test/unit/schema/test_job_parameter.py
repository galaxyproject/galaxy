import pytest

from galaxy.schema.jobs import JobParameter


@pytest.mark.parametrize("value", [1, "1", "007", "1.5", "true", True, False, 1.5, "", None])
def test_job_parameter_value_keeps_type(value):
    parameter = JobParameter(text="param", depth=1, value=value)
    assert parameter.value == value
    assert type(parameter.value) is type(value)
    assert parameter.model_dump(mode="json")["value"] == value
