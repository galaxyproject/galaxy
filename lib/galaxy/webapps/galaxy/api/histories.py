"""
API operations on a history.

.. seealso:: :class:`galaxy.model.History`
"""

import logging
from typing import (
    Annotated,
    Any,
    Literal,
)

from fastapi import (
    Body,
    Depends,
    Header,
    Path,
    Query,
    Response,
    status,
)
from fastapi.exceptions import RequestValidationError
from pydantic import (
    Discriminator,
    Tag,
    ValidationError,
)
from pydantic.fields import Field
from pydantic.main import BaseModel

from galaxy.managers.context import (
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.schema import (
    FilterQueryParams,
    SerializationParams,
)
from galaxy.schema.citations import (
    CitationItem,
)
from galaxy.schema.fields import (
    AcceptHeaderValidator,
    DecodedDatabaseIdField,
)
from galaxy.schema.history import (
    HistoryIndexQueryPayload,
    HistorySortByEnum,
)
from galaxy.schema.history_graph import (
    HistoryGraphResponse,
    NodeSrc,
)
from galaxy.schema.schema import (
    AnyArchivedHistoryView,
    AnyHistoryView,
    ArchiveHistoryRequestPayload,
    AsyncFile,
    AsyncTaskResultSummary,
    CreateHistoryFromStore,
    CreateHistoryPayload,
    CustomBuildsMetadataResponse,
    ExportHistoryArchivePayload,
    ExportTaskListResponse,
    HistoryArchiveExportResult,
    JobExportHistoryArchiveListResponse,
    JobImportHistoryResponse,
    SetSlugPayload,
    ShareHistoryWithStatus,
    ShareWithPayload,
    SharingStatus,
    StoreExportPayload,
    ToolRequestModel,
    UpdateHistoryPayload,
    WriteStoreToPayload,
)
from galaxy.schema.types import LatestLiteral
from galaxy.schema.workflows import (
    WorkflowExtractionPayload,
    WorkflowExtractionResult,
    WorkflowExtractionSummary,
)
from galaxy.webapps.base.api import GalaxyFileResponse
from galaxy.webapps.galaxy.api import (
    as_form,
    depends,
    DependsOnTrans,
    IndexQueryTag,
    Router,
    search_query_param,
    try_get_request_body_as_json,
)
from galaxy.webapps.galaxy.api.common import (
    get_filter_query_params,
    LimitQueryParam,
    OffsetQueryParam,
    query_serialization_params,
)
from galaxy.webapps.galaxy.services.histories import HistoriesService
from galaxy.webapps.galaxy.services.workflows import WorkflowsService
from galaxy.work.context import SessionRequestContext
from .common import HistoryIDPathParam

log = logging.getLogger(__name__)

router = Router(tags=["histories"])

query_tags = [
    IndexQueryTag("name", "The history's name."),
    IndexQueryTag("annotation", "The history's annotation.", "a"),
    IndexQueryTag("tag", "The history's tags.", "t"),
]

AllHistoriesQueryParam = Query(
    default=False,
    title="All Histories",
    description=(
        "Whether all histories from other users in this Galaxy should be included. "
        "Only admins are allowed to query all histories."
    ),
)

JehaIDPathParam: DecodedDatabaseIdField | LatestLiteral = Path(
    title="Job Export History ID",
    description=(
        "The ID of the specific Job Export History Association or "
        "`latest` (default) to download the last generated archive."
    ),
    examples=["latest"],
)

SearchQueryParam: str | None = search_query_param(
    model_name="History",
    tags=query_tags,
    free_text_fields=["title", "description", "slug", "tag"],
)

ShowOwnQueryParam: bool = Query(default=True, title="Show histories owned by user.", description="")

ShowPublishedQueryParam: bool = Query(default=True, title="Include published histories.", description="")

ShowSharedQueryParam: bool = Query(
    default=False, title="Include histories shared with authenticated user.", description=""
)

ShowArchivedQueryParam: bool | None = Query(
    default=None,
    title="Show Archived",
    description="Whether to include archived histories.",
)

SortByQueryParam: HistorySortByEnum = Query(
    default="update_time",
    title="Sort attribute",
    description="Sort index by this specified attribute",
)

SortDescQueryParam: bool = Query(
    default=True,
    title="Sort Descending",
    description="Sort in descending order?",
)


class DeleteHistoryPayload(BaseModel):
    purge: bool = Field(
        default=False, title="Purge", description="Whether to definitely remove this history from disk."
    )


class DeleteHistoriesPayload(BaseModel):
    ids: Annotated[list[DecodedDatabaseIdField], Field(title="IDs", description="List of history IDs to be deleted.")]
    purge: Annotated[
        bool, Field(default=False, title="Purge", description="Whether to definitely remove this history from disk.")
    ]


class UndeleteHistoriesPayload(BaseModel):
    ids: Annotated[list[DecodedDatabaseIdField], Field(title="IDs", description="List of history IDs to be undeleted.")]


@as_form
class CreateHistoryFormData(CreateHistoryPayload):
    """Uses Form data instead of JSON"""


IndexExportsAcceptHeader = Annotated[
    Literal[
        "application/json",
        "application/vnd.galaxy.task.export+json",
    ],
    AcceptHeaderValidator,
    Header(description="Accept header to determine the response format. Default is 'application/json'."),
]


def _index_exports_response_discriminator(value: Any) -> str:
    return "tasks" if isinstance(value, ExportTaskListResponse) else "jobs"


IndexExportsResponse = Annotated[
    Annotated[JobExportHistoryArchiveListResponse, Tag("jobs")] | Annotated[ExportTaskListResponse, Tag("tasks")],
    Discriminator(_index_exports_response_discriminator),
]


@router.cbv
class FastAPIHistories:
    service: HistoriesService = depends(HistoriesService)
    workflows_service: WorkflowsService = depends(WorkflowsService)

    @router.get(
        "/api/histories",
        summary="Returns histories available to the current user.",
        response_model_exclude_unset=True,
    )
    def index(
        self,
        response: Response,
        trans: SessionRequestContext = DependsOnTrans,
        limit: int | None = LimitQueryParam,
        offset: int | None = OffsetQueryParam,
        show_own: bool = ShowOwnQueryParam,
        show_published: bool = ShowPublishedQueryParam,
        show_shared: bool = ShowSharedQueryParam,
        show_archived: bool | None = ShowArchivedQueryParam,
        sort_by: HistorySortByEnum = SortByQueryParam,
        sort_desc: bool = SortDescQueryParam,
        search: str | None = SearchQueryParam,
        filter_query_params: FilterQueryParams = Depends(get_filter_query_params),
        serialization_params: SerializationParams = Depends(query_serialization_params),
        all: bool | None = AllHistoriesQueryParam,
        deleted: bool | None = Query(  # This is for backward compatibility but looks redundant
            default=False,
            title="Deleted Only",
            description="Whether to return only deleted items.",
            deprecated=True,  # Marked as deprecated as it seems just like '/api/histories/deleted'
        ),
    ) -> list[AnyHistoryView]:
        """With `search`, `limit` defaults to 100 and must be less than 1000, and `sort_by=size`
        is accepted only for a listing of the caller's own histories.
        """
        if search is None:
            return self.service.index(
                trans, serialization_params, filter_query_params, deleted_only=deleted, all_histories=all
            )
        else:
            fields: dict[str, Any] = dict(
                show_own=show_own,
                show_published=show_published,
                show_shared=show_shared,
                show_archived=show_archived,
                sort_by=sort_by,
                sort_desc=sort_desc,
                limit=limit,
                offset=offset,
                search=search,
            )
            try:
                # Omitted values take the payload defaults, which cap the page size.
                payload = HistoryIndexQueryPayload(**{key: value for key, value in fields.items() if value is not None})
            except ValidationError as e:
                raise RequestValidationError(e.errors())
            entries, total_matches = self.service.index_query(
                trans, payload, serialization_params, include_total_count=True
            )
            response.headers["total_matches"] = str(total_matches)
            return entries

    @router.get(
        "/api/histories/count",
        summary="Returns number of histories for the current user.",
    )
    def count(
        self,
        trans: SessionRequestContext = DependsOnTrans,
    ) -> int:
        return self.service.count(trans)

    @router.get(
        "/api/histories/deleted",
        summary="Returns deleted histories for the current user.",
        response_model_exclude_unset=True,
    )
    def index_deleted(
        self,
        trans: SessionRequestContext = DependsOnTrans,
        filter_query_params: FilterQueryParams = Depends(get_filter_query_params),
        serialization_params: SerializationParams = Depends(query_serialization_params),
        all: bool | None = AllHistoriesQueryParam,
    ) -> list[AnyHistoryView]:
        return self.service.index(
            trans, serialization_params, filter_query_params, deleted_only=True, all_histories=all
        )

    @router.get(
        "/api/histories/published",
        summary="Return all histories that are published.",
        response_model_exclude_unset=True,
    )
    def published(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        filter_query_params: FilterQueryParams = Depends(get_filter_query_params),
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> list[AnyHistoryView]:
        return self.service.published(trans, serialization_params, filter_query_params)

    @router.get(
        "/api/histories/shared_with_me",
        summary="Return all histories that are shared with the current user.",
        response_model_exclude_unset=True,
    )
    def shared_with_me(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        filter_query_params: FilterQueryParams = Depends(get_filter_query_params),
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> list[AnyHistoryView]:
        return self.service.shared_with_me(trans, serialization_params, filter_query_params)

    @router.get(
        "/api/histories/archived",
        summary="Get a list of all archived histories for the current user.",
        response_model_exclude_unset=True,
    )
    def get_archived_histories(
        self,
        response: Response,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
        filter_query_params: FilterQueryParams = Depends(get_filter_query_params),
    ) -> list[AnyArchivedHistoryView]:
        """Get a list of all archived histories for the current user.

        Archived histories are histories are not part of the active histories of the user but they can be accessed using this endpoint.
        """
        archived_histories, total_matches = self.service.get_archived_histories(
            trans, serialization_params, filter_query_params, include_total_matches=True
        )
        response.headers["total_matches"] = str(total_matches)
        return archived_histories

    @router.get(
        "/api/histories/most_recently_used",
        summary="Returns the most recently used history of the user.",
        response_model_exclude_unset=True,
    )
    def show_recent(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> AnyHistoryView:
        return self.service.show(trans, serialization_params)

    @router.get(
        "/api/histories/{history_id}",
        name="history",
        summary="Returns the history with the given ID.",
        response_model_exclude_unset=True,
    )
    def show(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> AnyHistoryView:
        return self.service.show(trans, serialization_params, history_id)

    @router.get(
        "/api/histories/{history_id}/graph",
        summary="Returns a history-scoped structural graph.",
    )
    def graph(
        self,
        history_id: HistoryIDPathParam,
        limit: int = Query(
            default=500,
            description="Maximum number of nodes. Applied at history scope. Capped at MAX_LIMIT (1000) by the manager.",
            ge=1,
            le=1000,
        ),
        include_deleted: bool = Query(
            default=False,
            description="Include deleted datasets and collections.",
        ),
        seed_src: NodeSrc | None = Query(
            default=None,
            description="Optional: src of the node to focus the subgraph on. Provide with seed_id.",
        ),
        seed_id: str | None = Query(
            default=None,
            description="Optional: encoded id of the node to focus the subgraph on. Provide with seed_src.",
        ),
        direction: Literal["backward", "forward", "both"] = Query(
            default="both",
            description="Direction for seed-based subgraph extraction.",
        ),
        depth: int = Query(
            default=20,
            description="Max depth for seed-based subgraph extraction.",
            ge=1,
            le=20,
        ),
        seed_scope_src: Literal["hda", "hdca"] | None = Query(
            default=None,
            description="src of the item to center the selection window on. Required with seed_scope_id.",
        ),
        seed_scope_id: str | None = Query(
            default=None,
            description="Center the selection window on this encoded id. Provide with seed_scope_src.",
        ),
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> HistoryGraphResponse:
        return self.service.graph(
            trans,
            history_id,
            limit=limit,
            include_deleted=include_deleted,
            seed_src=seed_src,
            seed_id=seed_id,
            direction=direction,
            depth=depth,
            seed_scope_src=seed_scope_src,
            seed_scope_id=seed_scope_id,
        )

    @router.post(
        "/api/histories/{history_id}/prepare_store_download",
        summary="Return a short term storage token to monitor download of the history.",
    )
    def prepare_store_download(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: StoreExportPayload = Body(...),
    ) -> AsyncFile:
        return self.service.prepare_download(
            trans,
            history_id,
            payload=payload,
        )

    @router.post(
        "/api/histories/{history_id}/write_store",
        summary="Prepare history for export-style download and write to supplied URI.",
    )
    def write_store(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: WriteStoreToPayload = Body(...),
    ) -> AsyncTaskResultSummary:
        return self.service.write_store(
            trans,
            history_id,
            payload=payload,
        )

    @router.get(
        "/api/histories/{history_id}/citations",
        summary="Return all the references for the tools used to produce the datasets in the history.",
    )
    def citations(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> list[CitationItem]:
        return self.service.citations(trans, history_id)

    @router.get(
        "/api/histories/{history_id}/tool_requests",
        summary="Return all the tool requests for the tools submitted to this history.",
    )
    def tool_requests(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> list[ToolRequestModel]:
        return self.service.tool_requests(trans, history_id)

    @router.post(
        "/api/histories",
        summary="Creates a new history.",
        response_model_exclude_unset=True,
    )
    def create(
        self,
        trans: SessionRequestContext = DependsOnTrans,
        payload: CreateHistoryPayload = Depends(CreateHistoryFormData.as_form),  # type: ignore[attr-defined]
        payload_as_json: Any | None = Depends(try_get_request_body_as_json),
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> JobImportHistoryResponse | AnyHistoryView:
        """The new history can also be copied form a existing history or imported from an archive or URL."""
        # This action needs to work both with json and x-www-form-urlencoded payloads.
        # The way to support different content types on the same path operation is reading
        # the request directly and parse it depending on the content type.
        # We will assume x-www-form-urlencoded (payload) by default to deal with possible file uploads
        # and if the content type is explicitly JSON, we will use payload_as_json instead.
        # See https://github.com/tiangolo/fastapi/issues/990#issuecomment-639615888
        if payload_as_json:
            try:
                payload = CreateHistoryPayload.model_validate(payload_as_json)
            except ValidationError as e:
                # Answered as a bad request, as the form payload's validation errors are.
                raise RequestValidationError(e.errors())
        return self.service.create(trans, payload, serialization_params)

    @router.delete(
        "/api/histories/{history_id}",
        summary="Marks the history with the given ID as deleted.",
        response_model_exclude_unset=True,
    )
    def delete(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
        purge: bool = Query(default=False),
        payload: DeleteHistoryPayload | None = Body(default=None),
    ) -> AnyHistoryView:
        if payload:
            purge = payload.purge
        return self.service.delete(trans, history_id, serialization_params, purge)

    @router.put(
        "/api/histories/batch/delete",
        summary="Marks several histories with the given IDs as deleted.",
        response_model_exclude_unset=True,
    )
    def batch_delete(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
        purge: bool = Query(default=False),
        payload: DeleteHistoriesPayload = Body(...),
    ) -> list[AnyHistoryView]:
        if payload:
            purge = payload.purge
        results = []
        for history_id in payload.ids:
            result = self.service.delete(trans, history_id, serialization_params, purge)
            results.append(result)
        return results

    @router.post(
        "/api/histories/deleted/{history_id}/undelete",
        summary="Restores a deleted history with the given ID (that hasn't been purged).",
        response_model_exclude_unset=True,
    )
    def undelete(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> AnyHistoryView:
        return self.service.undelete(trans, history_id, serialization_params)

    @router.put(
        "/api/histories/batch/undelete",
        summary="Marks several histories with the given IDs as undeleted.",
        response_model_exclude_unset=True,
    )
    def batch_undelete(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
        payload: UndeleteHistoriesPayload = Body(...),
    ) -> list[AnyHistoryView]:
        results = []
        for history_id in payload.ids:
            result = self.service.undelete(trans, history_id, serialization_params)
            results.append(result)
        return results

    @router.put(
        "/api/histories/{history_id}",
        summary="Updates the values for the history with the given ID.",
        response_model_exclude_unset=True,
    )
    def update(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: UpdateHistoryPayload = Body(
            ...,
            description="Object containing any of the editable fields of the history.",
        ),
        serialization_params: SerializationParams = Depends(query_serialization_params),
    ) -> AnyHistoryView:
        data = payload.model_dump(exclude_unset=True)
        return self.service.update(trans, history_id, data, serialization_params)

    @router.post(
        "/api/histories/from_store",
        summary="Create histories from a model store.",
        response_model_exclude_unset=True,
    )
    def create_from_store(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        serialization_params: SerializationParams = Depends(query_serialization_params),
        payload: CreateHistoryFromStore = Body(...),
    ) -> AnyHistoryView:
        return self.service.create_from_store(trans, payload, serialization_params)

    @router.post(
        "/api/histories/from_store_async",
        summary="Launch a task to create histories from a model store.",
    )
    def create_from_store_async(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: CreateHistoryFromStore = Body(...),
    ) -> AsyncTaskResultSummary:
        return self.service.create_from_store_async(trans, payload)

    @router.get(
        "/api/histories/{history_id}/exports",
        name="get_history_exports",
        summary=("Get previous history exports."),
        responses={
            200: {
                "description": "A list of history exports",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/JobExportHistoryArchiveListResponse"},
                    },
                    ExportTaskListResponse.__accept_type__: {
                        "schema": {"$ref": "#/components/schemas/ExportTaskListResponse"},
                    },
                },
            },
        },
    )
    def index_exports(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        limit: int | None = LimitQueryParam,
        offset: int | None = OffsetQueryParam,
        accept: IndexExportsAcceptHeader = "application/json",
    ) -> IndexExportsResponse:
        """
        By default the legacy job-based history exports (jeha) are returned.

        Change the `accept` content type header to return the new task-based history exports.
        """
        if accept == ExportTaskListResponse.__accept_type__:
            return ExportTaskListResponse(root=self.service.index_task_exports(trans, history_id, limit, offset))
        return JobExportHistoryArchiveListResponse(root=self.service.index_job_exports(trans, history_id))

    @router.put(  # PUT instead of POST because multiple requests should just result in one object being created.
        "/api/histories/{history_id}/exports",
        summary=("Start job (if needed) to create history export for corresponding history."),
        responses={
            200: {
                "description": "Object containing url to fetch export from.",
            },
            202: {
                "description": "The exported archive file is not ready yet.",
            },
        },
        deprecated=True,
    )
    def archive_export(
        self,
        response: Response,
        history_id: HistoryIDPathParam,
        trans=DependsOnTrans,
        payload: ExportHistoryArchivePayload | None = Body(None),
    ) -> HistoryArchiveExportResult:
        """This will start a job to create a history export archive.

        Calling this endpoint multiple times will return the 202 status code until the archive
        has been completely generated and is ready to download. When ready, it will return
        the 200 status code along with the download link information.

        If the history will be exported to a `directory_uri`, instead of returning the download
        link information, the Job ID will be returned so it can be queried to determine when
        the file has been written.

        **Deprecation notice**: Please use `/api/histories/{id}/prepare_store_download` or
        `/api/histories/{id}/write_store` instead.
        """
        export_result, ready = self.service.archive_export(trans, history_id, payload)
        if not ready:
            response.status_code = status.HTTP_202_ACCEPTED
        return export_result

    @router.get(
        "/api/histories/{history_id}/exports/{jeha_id}",
        name="history_archive_download",
        summary=("If ready and available, return raw contents of exported history as a downloadable archive."),
        response_class=GalaxyFileResponse,
        responses={
            200: {
                "description": "The archive file containing the History.",
            }
        },
        deprecated=True,
    )
    def archive_download(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        jeha_id: DecodedDatabaseIdField | LatestLiteral = JehaIDPathParam,
    ):
        """
        See ``PUT /api/histories/{id}/exports`` to initiate the creation
        of the history export - when ready, that route will return 200 status
        code (instead of 202) and this route can be used to download the archive.

        **Deprecation notice**: Please use `/api/histories/{id}/prepare_store_download` or
        `/api/histories/{id}/write_store` instead.
        """
        jeha = self.service.get_ready_history_export(trans, history_id, jeha_id)
        media_type = self.service.get_archive_media_type(jeha)
        file_path = self.service.get_archive_download_path(trans, jeha)
        return GalaxyFileResponse(
            path=file_path,
            media_type=media_type,
            filename=jeha.export_name,
        )

    @router.get(
        "/api/histories/{history_id}/custom_builds_metadata",
        summary="Returns meta data for custom builds.",
    )
    def get_custom_builds_metadata(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> CustomBuildsMetadataResponse:
        return self.service.get_custom_builds_metadata(trans, history_id)

    @router.post(
        "/api/histories/{history_id}/archive",
        summary="Archive a history.",
        response_model_exclude_unset=True,
    )
    def archive_history(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: ArchiveHistoryRequestPayload | None = Body(default=None),
    ) -> AnyArchivedHistoryView:
        """Marks the given history as 'archived' and returns the history.

        Archiving a history will remove it from the list of active histories of the user but it will still be
        accessible via the `/api/histories/{id}` or the `/api/histories/archived` endpoints.

        Associating an export record:

        - Optionally, an export record (containing information about a recent snapshot of the history) can be associated with the
        archived history by providing an `archive_export_id` in the payload. The export record must belong to the history and
        must be in the ready state.
        - When associating an export record, the history can be purged after it has been archived using the `purge_history` flag.

        If the history is already archived, this endpoint will return a 409 Conflict error, indicating that the history is already archived.
        If the history was not purged after it was archived, you can restore it using the `/api/histories/{id}/archive/restore` endpoint.
        """
        return self.service.archive_history(trans, history_id, payload)

    @router.put(
        "/api/histories/{history_id}/archive/restore",
        summary="Restore an archived history.",
        response_model_exclude_unset=True,
    )
    def restore_archived_history(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
        force: bool | None = Query(
            default=None,
            description="If true, the history will be un-archived even if it has an associated archive export record and was purged.",
        ),
    ) -> AnyHistoryView:
        """Restores an archived history and returns it.

        Restoring an archived history will add it back to the list of active histories of the user (unless it was purged).

        **Warning**: Please note that histories that are associated with an archive export might be purged after export, so un-archiving them
        will not restore the datasets that were in the history before it was archived. You will need to import back the archive export
        record to restore the history and its datasets as a new copy. See `/api/histories/from_store_async` for more information.
        """
        return self.service.restore_archived_history(trans, history_id, force)

    @router.put(
        "/api/histories/{history_id}/resume_paused_jobs",
        summary="Resume the paused jobs of a history.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def resume_paused_jobs(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        """Resumes the paused jobs of the history, for example the ones paused because the user was over their
        quota, and the jobs waiting on their outputs. A job that still can't run is paused again."""
        self.service.resume_paused_jobs(trans, history_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get(
        "/api/histories/{history_id}/sharing",
        summary="Get the current sharing status of the given item.",
    )
    def sharing(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Return the sharing status of the item."""
        return self.service.shareable_service.sharing(trans, history_id)

    @router.put(
        "/api/histories/{history_id}/enable_link_access",
        summary="Makes this item accessible by a URL link.",
    )
    def enable_link_access(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item accessible by a URL link and return the current sharing status."""
        return self.service.shareable_service.enable_link_access(trans, history_id)

    @router.put(
        "/api/histories/{history_id}/disable_link_access",
        summary="Makes this item inaccessible by a URL link.",
    )
    def disable_link_access(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item inaccessible by a URL link and return the current sharing status."""
        return self.service.shareable_service.disable_link_access(trans, history_id)

    @router.put(
        "/api/histories/{history_id}/publish",
        summary="Makes this item public and accessible by a URL link.",
    )
    def publish(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item publicly available by a URL link and return the current sharing status."""
        return self.service.shareable_service.publish(trans, history_id)

    @router.put(
        "/api/histories/{history_id}/unpublish",
        summary="Removes this item from the published list.",
    )
    def unpublish(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Removes this item from the published list and return the current sharing status."""
        return self.service.shareable_service.unpublish(trans, history_id)

    @router.put(
        "/api/histories/{history_id}/share_with_users",
        summary="Share this item with specific users.",
    )
    def share_with_users(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: ShareWithPayload = Body(...),
    ) -> ShareHistoryWithStatus:
        """Shares this item with specific users and return the current sharing status."""
        return self.service.shareable_service.share_with_users(trans, history_id, payload)

    @router.put(
        "/api/histories/{history_id}/unshare_with_me",
        summary="Remove this item from the items shared with the current user.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def unshare_with_me(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> Response:
        """Removes the current user's own share of this item. Other users' shares are left unchanged."""
        self.service.shareable_service.unshare_with_me(trans, history_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.put(
        "/api/histories/{history_id}/slug",
        summary="Set a new slug for this shared item.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_slug(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: SetSlugPayload = Body(...),
    ):
        """Sets a new slug to access this item by URL. The new slug must be unique."""
        self.service.shareable_service.set_slug(trans, history_id, payload)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get(
        "/api/histories/{history_id}/extraction_summary",
        summary="Return jobs and dataset summary for extracting a workflow from a history.",
    )
    def extraction_summary(
        self,
        history_id: HistoryIDPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> WorkflowExtractionSummary:
        """Creates a summary of the jobs, datasets and dataset collections in the history
        that can be used to extract a workflow from the history.

        Returns the list of jobs with their associated input/output datasets, plus any
        implicit collections, which can be used to select steps for workflow extraction.
        """
        return self.service.create_workflow_extraction_summary(history_id, trans)

    @router.post(
        "/api/histories/{history_id}/extract_workflow",
        summary="Extract a workflow from a history.",
    )
    def extract_workflow_from_history(
        self,
        history_id: HistoryIDPathParam,
        payload: WorkflowExtractionPayload = Body(...),
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> WorkflowExtractionResult:
        """Extracts a workflow from a history based on the selected jobs and datasets provided in the payload.

        Takes the job IDs, dataset HIDs, and dataset collection HIDs along with a workflow name,
        and constructs a new stored workflow capturing the provenance of those steps.
        Returns the ID of the newly created workflow.
        """
        history = self.service.manager.get_accessible(history_id, trans.user, current_history=trans.history)
        return self.workflows_service.extract_from_history(trans, history, payload)
