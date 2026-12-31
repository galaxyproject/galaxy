import mimetypes
from tempfile import NamedTemporaryFile
from typing import (
    Any,
    cast,
    NamedTuple,
    Optional,
)

from celery.result import AsyncResult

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
    ToolRequest,
    User,
)
from galaxy.model.store import (
    get_export_store_factory,
    ModelExportStore,
)
from galaxy.schema.fields import EncodedDatabaseIdField
from galaxy.schema.schema import (
    AsyncTaskResultSummary,
    ToolRequestDetailedModel,
    ToolRequestModel,
)
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.short_term_storage import (
    ShortTermStorageAllocator,
    ShortTermStorageTarget,
)
from galaxy.util import ready_name_for_url


def public_galaxy_url(trans) -> Optional[str]:
    """Galaxy base URL for emailed links, preferring the configured ``instance_access_url``."""
    if instance_access_url := trans.app.config.instance_access_url:
        return instance_access_url.rstrip("/")
    return str(trans.url_builder("/", qualified=True)).rstrip("/") if trans.url_builder else None


def ensure_celery_tasks_enabled(config):
    if not config.enable_celery_tasks:
        raise ConfigDoesNotAllowException(
            "This operation requires asynchronous tasks to be enabled on the Galaxy server and they are not, please contact the server admin."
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

    def __init__(self, security: Optional[IdEncodingHelper] = None):
        self._security = security

    @property
    def security(self) -> IdEncodingHelper:
        if self._security is None:
            raise SecurityNotProvidedError(
                "Security encoding helper must be set in the service constructor to encode/decode ids."
            )
        return self._security

    def decode_id(self, id: EncodedDatabaseIdField, kind: Optional[str] = None) -> int:
        """Decodes a previously encoded database ID."""
        return decode_with_security(self.security, id, kind=kind)

    def encode_id(self, id: int, kind: Optional[str] = None) -> EncodedDatabaseIdField:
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

    def build_order_by(self, manager: SortableManager, order_by_query: Optional[str] = None):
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

    def get_object(self, trans, id, class_name, check_ownership=False, check_accessible=False, deleted=None):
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
        trans,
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


def async_task_summary(async_result: AsyncResult) -> AsyncTaskResultSummary:
    name = None
    try:
        name = async_result.name
    except AttributeError:
        # if backend is disabled, we won't have this
        pass
    queue = None
    try:
        queue = async_result.queue
    except AttributeError:
        # if backend is disabled, we won't have this
        pass

    return AsyncTaskResultSummary(
        id=str(async_result.id),
        ignored=async_result.ignored,
        name=name,
        queue=queue,
    )


def dispatched_task_summary(async_result: AsyncResult) -> AsyncTaskResultSummary:
    """Summarize a task from what the dispatching process knows, without querying the result backend.

    For requests that dispatch one task per item, where a backend lookup per task would add up.
    """
    return AsyncTaskResultSummary(id=str(async_result.id), ignored=async_result.ignored)


def tool_request_to_model(tool_request: ToolRequest) -> ToolRequestModel:
    as_dict = {
        "id": tool_request.id,
        "request": tool_request.request,
        "state": tool_request.state,
        "state_message": tool_request.state_message,
    }
    return ToolRequestModel.model_validate(as_dict)


def tool_request_detailed_to_model(tool_request: ToolRequest) -> ToolRequestDetailedModel:
    jobs = [{"src": "job", "id": job.id} for job in tool_request.jobs]
    implicit_collections = [
        {"src": "hdca", "id": assoc.dataset_collection.id, "output_name": assoc.output_name}
        for assoc in tool_request.implicit_collections
    ]
    as_dict = {
        "id": tool_request.id,
        "request": tool_request.request,
        "state": tool_request.state,
        "state_message": tool_request.state_message,
        "jobs": jobs,
        "implicit_collections": implicit_collections,
    }
    model = ToolRequestDetailedModel.model_validate(as_dict)
    return model
