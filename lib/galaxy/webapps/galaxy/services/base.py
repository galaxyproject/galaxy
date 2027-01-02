import logging
import mimetypes
from tempfile import NamedTemporaryFile
from typing import (
    Any,
    cast,
    NamedTuple,
)

from galaxy.exceptions import (
    AdminRequiredException,
    AuthenticationRequired,
    ConfigDoesNotAllowException,
)
from galaxy.managers.base import (
    decode_with_security,
    encode_with_security,
    get_class,
    get_object,
    SortableManager,
)
from galaxy.managers.context import ProvidesUserContext
from galaxy.managers.model_stores import create_objects_from_store
from galaxy.model import (
    ToolExecution,
    ToolRequest,
    ToolSource,
    User,
)
from galaxy.model.store import (
    get_export_store_factory,
    ModelExportStore,
)
from galaxy.schema.fields import EncodedDatabaseIdField
from galaxy.schema.schema import (
    ToolExecutionModel,
    ToolRequestDetailedModel,
    ToolRequestModel,
)
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.short_term_storage import (
    ShortTermStorageAllocator,
    ShortTermStorageTarget,
)
from galaxy.tool_util.parameters import (
    encode as encode_request,
    input_models_for_tool_source,
)
from galaxy.tool_util.parameters.state import RequestInternalToolState
from galaxy.tool_util.parser import get_tool_source
from galaxy.util import ready_name_for_url

log = logging.getLogger(__name__)


def public_galaxy_url(trans) -> str | None:
    """Galaxy base URL for emailed links, preferring the configured ``instance_access_url``."""
    if instance_access_url := trans.app.config.instance_access_url:
        return instance_access_url.rstrip("/")
    return str(trans.url_builder("/", qualified=True)).rstrip("/") if trans.url_builder else None


def ensure_celery_tasks_enabled(config):
    if not config.enable_celery_tasks:
        raise ConfigDoesNotAllowException(
            "This operation requires asynchronous tasks to be enabled on the Galaxy server and they are not, please contact the server admin."
        )


def ensure_synchronous_pdf_allowed(config, prepare_route: str):
    """Reject rendering a PDF in the web process when Celery tasks are enabled.

    With Celery tasks enabled, a Celery worker renders PDFs, and ``prepare_route`` starts that render.
    """
    if config.enable_celery_tasks:
        raise ConfigDoesNotAllowException(
            f"This Galaxy server renders PDFs in background tasks. Use {prepare_route} to prepare the PDF for download."
        )


class SecurityNotProvidedError(Exception):
    pass


class ServiceBase:
    """Base class with common logic and utils reused by other services.

    A service class:
     - Provides top level operations (`Index`, `Show`, `Delete`...) that are usually
       consumed directly by the API controllers or other services.
     - Uses a combination of managers to perform the operations and
       avoids accessing the database layer directly.
     - Can speak 'pydantic' and has rich type annotations to be explicit about
       the required parameters and outputs of each operation.
    """

    def __init__(self, security: IdEncodingHelper | None = None):
        self._security = security

    @property
    def security(self) -> IdEncodingHelper:
        if self._security is None:
            raise SecurityNotProvidedError(
                "Security encoding helper must be set in the service constructor to encode/decode ids."
            )
        return self._security

    def decode_id(self, id: EncodedDatabaseIdField, kind: str | None = None) -> int:
        """Decodes a previously encoded database ID."""
        return decode_with_security(self.security, id, kind=kind)

    def encode_id(self, id: int, kind: str | None = None) -> EncodedDatabaseIdField:
        """Encodes a raw database ID."""
        return encode_with_security(self.security, id, kind=kind)

    def decode_ids(self, ids: list[EncodedDatabaseIdField]) -> list[int]:
        """
        Decodes all encoded IDs in the given list.
        """
        return [self.decode_id(id) for id in ids]

    def encode_all_ids(self, rval, recursive: bool = False):
        """
        Encodes all integer values in the dict rval whose keys are 'id' or end with '_id'

        It might be useful to turn this in to a decorator
        """
        return self.security.encode_all_ids(rval, recursive=recursive)

    def build_order_by(self, manager: SortableManager, order_by_query: str | None = None):
        """Returns an ORM compatible order_by clause using the order attribute and the given manager.

        The manager has to implement the `parse_order_by` function to support all the sortable model attributes."""
        ORDER_BY_SEP_CHAR = ","
        if order_by_query and ORDER_BY_SEP_CHAR in order_by_query:
            return [manager.parse_order_by(o) for o in order_by_query.split(ORDER_BY_SEP_CHAR)]
        return manager.parse_order_by(order_by_query)

    def get_class(self, class_name):
        """
        Returns the class object that a string denotes. Without this method, we'd have to do eval(<class_name>).
        """
        return get_class(class_name)

    def get_object(
        self, trans: ProvidesUserContext, id, class_name, check_ownership=False, check_accessible=False, deleted=None
    ):
        """
        Convenience method to get a model object with the specified checks.
        """
        return get_object(
            trans, id, class_name, check_ownership=check_ownership, check_accessible=check_accessible, deleted=deleted
        )

    def check_user_is_authenticated(self, trans: ProvidesUserContext):
        """Raises an exception if the request is anonymous."""
        if trans.anonymous:
            raise AuthenticationRequired("API authentication required for this request")

    def get_authenticated_user(self, trans: ProvidesUserContext) -> User:
        """Gets the authenticated user and prevents access from anonymous users."""
        self.check_user_is_authenticated(trans)
        return cast(User, trans.user)


class ServedExportStore(NamedTuple):
    export_store: ModelExportStore
    export_target: Any


def model_store_storage_target(
    short_term_storage_allocator: ShortTermStorageAllocator, file_name: str, model_store_format: str
) -> ShortTermStorageTarget:
    cleaned_filename = ready_name_for_url(file_name)
    filename_with_extension = f"{cleaned_filename}.{model_store_format}"
    mime_type = mimetypes.guess_type(filename_with_extension)[0] or "application/octet-stream"

    return short_term_storage_allocator.new_target(
        filename_with_extension,
        mime_type,
    )


class ServesExportStores:
    def serve_export_store(self, app, download_format: str):
        export_target = NamedTemporaryFile("wb")
        export_store = get_export_store_factory(app, download_format)(export_target.name)
        return ServedExportStore(export_store, export_target)


class ConsumesModelStores:
    def create_objects_from_store(
        self,
        trans: ProvidesUserContext,
        payload,
        history=None,
        for_library=False,
    ):
        self.ensure_store_source_allowed(trans, payload)
        galaxy_user = None
        if isinstance(trans.user, User):
            galaxy_user = trans.user
        return create_objects_from_store(
            app=trans.app,
            galaxy_user=galaxy_user,
            payload=payload,
            history=history,
            for_library=for_library,
        )

    def ensure_store_source_allowed(self, trans, payload) -> None:
        """Only admins may import a model store from a path on the Galaxy server."""
        uri = (payload.store_content_uri or "").strip()
        if not uri or trans.user_is_admin:
            return
        scheme, separator, _ = uri.partition("://")
        if not separator or scheme.lower() == "file":
            raise AdminRequiredException("Only admins can import a model store from a path on the Galaxy server.")


def _encode_tool_state(tool_source_model: ToolSource, tool_state: Any, security: IdEncodingHelper) -> dict[str, Any]:
    """Encode request IDs using strongly-typed parameter walking.

    The state recorded for a workflow tool step may not satisfy the tool's
    strict typed model — legacy ``.ga`` workflows store numeric params as
    strings, for instance. In that case the strict walk would 400 the entire endpoint, blocking consumers
    (e.g. the History Graph UI) that only need the structural shape. Fall
    back to the raw payload so the endpoint stays usable.
    """
    raw_tool_source = cast(str, tool_source_model.source)
    try:
        parsed_tool_source = get_tool_source(
            tool_source_class=tool_source_model.source_class,
            raw_tool_source=raw_tool_source,
        )
        parameter_bundle = input_models_for_tool_source(parsed_tool_source)
        internal_state = RequestInternalToolState(tool_state)
        encoded_state = encode_request(internal_state, parameter_bundle, security.encode_id)
        return encoded_state.input_state
    except Exception as e:
        log.debug("Falling back to raw tool state: %s", e)
        return tool_state if isinstance(tool_state, dict) else {}


def _encode_tool_request(tool_request: ToolRequest, security: IdEncodingHelper) -> dict[str, Any]:
    return _encode_tool_state(tool_request.tool_source, tool_request.request, security)


def tool_request_to_model(tool_request: ToolRequest, security: IdEncodingHelper) -> ToolRequestModel:
    encoded_request = _encode_tool_request(tool_request, security)
    as_dict = {
        "id": tool_request.id,
        "request": encoded_request,
        "state": tool_request.state,
        "state_message": tool_request.state_message,
    }
    return ToolRequestModel.model_validate(as_dict)


def tool_request_detailed_to_model(tool_request: ToolRequest, security: IdEncodingHelper) -> ToolRequestDetailedModel:
    encoded_request = _encode_tool_request(tool_request, security)
    jobs = [{"src": "job", "id": job.id} for job in tool_request.jobs]
    implicit_collections = [
        {"src": "hdca", "id": assoc.dataset_collection.id, "output_name": assoc.output_name}
        for assoc in tool_request.implicit_collections
    ]
    as_dict = {
        "id": tool_request.id,
        "request": encoded_request,
        "state": tool_request.state,
        "state_message": tool_request.state_message,
        "jobs": jobs,
        "implicit_collections": implicit_collections,
    }
    model = ToolRequestDetailedModel.model_validate(as_dict)
    return model


def tool_execution_to_model(tool_execution: ToolExecution, security: IdEncodingHelper) -> ToolExecutionModel:
    as_dict = {
        "id": tool_execution.id,
        "tool_state": (
            None
            if tool_execution.tool_state is None
            else _encode_tool_state(tool_execution.tool_source, tool_execution.tool_state, security)
        ),
        "tool_state_validated": tool_execution.tool_state_validated,
        "tool_request_id": tool_execution.tool_request_id,
        "jobs": [{"src": "job", "id": job.id} for job in tool_execution.jobs],
    }
    return ToolExecutionModel.model_validate(as_dict)
