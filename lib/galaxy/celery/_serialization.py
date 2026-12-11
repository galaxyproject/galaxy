import json
from uuid import UUID

from pydantic import BaseModel

from galaxy.schema import (
    notifications,
    tasks,
)

# Models that Galaxy tasks take as arguments. A message names the class to
# rebuild, so the decoder must never resolve that name any other way. The test
# that keeps this in step only sees galaxy.celery.tasks, so a task defined
# elsewhere must also take a model from this list.
TASK_PAYLOAD_MODELS: tuple[type[BaseModel], ...] = (
    notifications.NotificationCreateRequest,
    tasks.ComputeDatasetHashTaskRequest,
    tasks.GenerateHistoryContentDownload,
    tasks.GenerateHistoryDownload,
    tasks.GenerateInvocationDownload,
    tasks.GeneratePdfDownload,
    tasks.ImportModelStoreTaskRequest,
    tasks.MaterializeDatasetInstanceTaskRequest,
    tasks.PrepareDatasetCollectionDownload,
    tasks.PurgeDatasetsTaskRequest,
    tasks.PurgeHistoryDatasetsTaskRequest,
    tasks.QueueJobs,
    tasks.SetupHistoryExportJob,
    tasks.WriteHistoryContentTo,
    tasks.WriteHistoryTo,
    tasks.WriteInvocationTo,
)
_TASK_PAYLOAD_MODELS_BY_NAME = {f"{clazz.__module__}.{clazz.__qualname__}": clazz for clazz in TASK_PAYLOAD_MODELS}


# https://stackoverflow.com/a/2020083
def fullname(o):
    klass = o.__class__
    module = klass.__module__
    if module == "builtins":
        return klass.__qualname__  # avoid outputs like 'builtins.str'
    return module + "." + klass.__qualname__


class SchemaEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, BaseModel):
            return {
                "__type__": "__pydantic_object__",
                "__class__": fullname(obj),
                "__object__": obj.model_dump(mode="json"),
            }
        if isinstance(obj, UUID):
            return str(obj)
        else:
            return json.JSONEncoder.default(self, obj)


def schema_decoder(obj):
    if obj.get("__type__") == "__pydantic_object__":
        clazz_str = obj["__class__"]
        clazz = _TASK_PAYLOAD_MODELS_BY_NAME.get(clazz_str)
        if clazz is None:
            raise ValueError(f"Refusing to decode {clazz_str!r}, it is not a task payload model")
        return clazz(**obj["__object__"])
    return obj


# Encoder function
def schema_dumps(obj):
    return json.dumps(obj, cls=SchemaEncoder)


# Decoder function
def schema_loads(obj):
    return json.loads(obj, object_hook=schema_decoder)
