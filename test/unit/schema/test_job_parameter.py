import pytest

from galaxy.schema.fields import Security
from galaxy.schema.jobs import JobParameter
from galaxy.security.idencoding import IdEncodingHelper


@pytest.fixture
def security() -> IdEncodingHelper:
    Security.security = IdEncodingHelper(id_secret="testing")
    return Security.security


@pytest.mark.parametrize("value", [1, "1", "007", "1.5", "true", True, False, 1.5, "", None])
def test_job_parameter_value_keeps_type(value):
    parameter = JobParameter(text="param", depth=1, value=value)
    assert parameter.value == value
    assert type(parameter.value) is type(value)
    assert parameter.model_dump(mode="json")["value"] == value


def test_job_parameter_value_encodes_history_items(security):
    value = [{"src": "hda", "id": 1, "hid": 2, "name": "input"}, None]
    parameter = JobParameter(text="param", depth=1, value=value)
    assert parameter.model_dump(mode="json")["value"] == [
        {"src": "hda", "id": security.encode_id(1), "hid": 2, "name": "input"},
        None,
    ]
