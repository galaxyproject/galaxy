import inspect
import json
import typing

import pytest
from pydantic import BaseModel

import galaxy.schema.tasks
from galaxy.celery import (
    _serialization,
    tasks,
)
from galaxy.celery._serialization import (
    schema_dumps,
    schema_loads,
)
from galaxy.schema.tasks import (
    PurgeDatasetsTaskRequest,
    QueueJobs,
    RequestUser,
    ToolSource,
)


class ConstructionRecorder:
    constructed: list[dict] = []

    def __init__(self, **kwds):
        ConstructionRecorder.constructed.append(kwds)


@pytest.fixture
def recorder(monkeypatch):
    # Planted in a galaxy.schema module so the only thing stopping the decoder is the allowlist.
    monkeypatch.setattr(galaxy.schema.tasks, "ConstructionRecorder", ConstructionRecorder, raising=False)
    ConstructionRecorder.constructed = []
    return ConstructionRecorder


def _marker(class_name: str, payload: dict) -> dict:
    return {"__type__": "__pydantic_object__", "__class__": class_name, "__object__": payload}


def _queue_jobs(credentials_context) -> QueueJobs:
    return QueueJobs(
        tool_source=ToolSource(raw_tool_source="<tool/>"),
        tool_request_id=1,
        user=RequestUser(user_id=1),
        use_cached_jobs=False,
        rerun_remap_job_id=None,
        credentials_context=credentials_context,
    )


def test_task_model_round_trips():
    request = PurgeDatasetsTaskRequest(dataset_ids=[1, 2])
    decoded = schema_loads(schema_dumps([[], {"request": request}, {}]))
    assert decoded[1]["request"] == request


def test_queue_jobs_with_credentials_context_round_trips():
    credentials_context = [{"user_credentials_id": "f2db41e1fa331b3e", "name": "service", "version": "1.0"}]
    request = _queue_jobs(credentials_context)
    decoded = schema_loads(schema_dumps({"request": request}))
    assert decoded["request"] == request
    assert decoded["request"].credentials_context == credentials_context


def test_decoder_refuses_class_outside_allowlist(recorder):
    message = json.dumps({"request": _marker("galaxy.schema.tasks.ConstructionRecorder", {"value": 1})})
    with pytest.raises(ValueError, match="Refusing to decode"):
        schema_loads(message)
    assert recorder.constructed == []


def test_decoder_refuses_schema_model_that_is_not_a_task_payload():
    # ToolSource is valid but only ever travels nested inside QueueJobs.
    message = json.dumps({"request": _marker("galaxy.schema.tasks.ToolSource", {"raw_tool_source": "<tool/>"})})
    with pytest.raises(ValueError, match="Refusing to decode"):
        schema_loads(message)


def test_decoder_checks_nested_markers(recorder):
    # The decoder sees every dict in a message, not just top-level arguments.
    nested = _marker("galaxy.schema.tasks.ConstructionRecorder", {"value": 1})
    message = json.dumps({"request": {"items": [nested]}})
    with pytest.raises(ValueError, match="Refusing to decode"):
        schema_loads(message)
    assert recorder.constructed == []


def test_ordinary_type_keys_are_left_alone():
    value = {"__type__": "datetime", "__value__": "2026-01-01"}
    assert schema_loads(schema_dumps({"arg": value})) == {"arg": value}


def _models_in(annotation) -> typing.Iterator[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
    for arg in typing.get_args(annotation):
        yield from _models_in(arg)


def test_every_task_payload_model_is_allowed():
    # A task that takes a model missing from the list would fail to decode in the worker.
    task_models: set[type[BaseModel]] = set()
    for task in vars(tasks).values():
        if hasattr(task, "delay") and hasattr(task, "run"):
            for annotation in typing.get_type_hints(inspect.unwrap(task.run)).values():
                task_models.update(_models_in(annotation))
    assert task_models
    assert task_models == set(_serialization.TASK_PAYLOAD_MODELS)
