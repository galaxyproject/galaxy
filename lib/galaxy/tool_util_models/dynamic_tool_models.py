from typing import (
    Any,
    Literal,
)

from pydantic import BaseModel

from ._models import (
    DynamicToolSources,
    UserToolSource,
)


class BaseDynamicToolCreatePayload(BaseModel):
    active: bool | None = None
    hidden: bool | None = None


class DynamicToolCreatePayload(BaseDynamicToolCreatePayload):
    src: Literal["representation"] = "representation"
    representation: DynamicToolSources
    active: bool | None = True
    hidden: bool | None = False


class DynamicUnprivilegedToolCreatePayload(DynamicToolCreatePayload):
    representation: UserToolSource


class DynamicUnprivilegedToolValidatePayload(BaseDynamicToolCreatePayload):
    src: Literal["representation"] = "representation"
    # Untyped so that a tool the schema refuses reaches the checker instead of failing the request.
    representation: Any


class PathBasedDynamicToolCreatePayload(BaseDynamicToolCreatePayload):
    src: Literal["from_path"]
    path: str
    tool_directory: str | None = None


DynamicToolPayload = DynamicToolCreatePayload | PathBasedDynamicToolCreatePayload
