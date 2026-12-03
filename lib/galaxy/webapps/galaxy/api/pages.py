"""
API for updating Galaxy Pages
"""

import io
import logging

from fastapi import (
    Body,
    Query,
    Response,
    status,
)
from starlette.responses import StreamingResponse

from galaxy.managers.context import (
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.schema import (
    AsyncFile,
    CreatePagePayload,
    PageDetails,
    PageIndexQueryPayload,
    PageRevisionDetails,
    PageRevisionList,
    PageSortByEnum,
    PageSummaryList,
    SetSlugPayload,
    ShareWithPayload,
    ShareWithStatus,
    SharingStatus,
    UpdatePagePayload,
)
from galaxy.schema.workflows import WorkflowExtractionSummary
from galaxy.webapps.base.api import GalaxyStreamingResponse
from galaxy.webapps.galaxy.api import (
    depends,
    DependsOnTrans,
    IndexQueryTag,
    Router,
    search_query_param,
)
from galaxy.webapps.galaxy.api.common import PageIdPathParam
from galaxy.webapps.galaxy.services.pages import PagesService
from galaxy.work.context import SessionRequestContext

log = logging.getLogger(__name__)

router = Router(tags=["pages"])

DeletedQueryParam: bool = Query(
    default=False, title="Display deleted", description="Whether to include deleted pages in the result."
)

UserIdQueryParam: DecodedDatabaseIdField | None = Query(
    default=None,
    title="Encoded user ID to restrict query to, must be own id if not an admin user",
)

ShowOwnQueryParam: bool = Query(default=True, title="Show pages owned by user.", description="")

ShowPublishedQueryParam: bool = Query(default=True, title="Include published pages.", description="")

ShowSharedQueryParam: bool = Query(default=False, title="Include pages shared with authenticated user.", description="")


SortByQueryParam: PageSortByEnum = Query(
    default="update_time",
    title="Sort attribute",
    description="Sort page index by this specified attribute on the page model",
)


SortDescQueryParam: bool = Query(
    default=False,
    title="Sort Descending",
    description="Sort in descending order?",
)

LimitQueryParam: int = Query(default=100, ge=1, lt=1000, title="Limit number of queries.")

OffsetQueryParam: int = Query(
    default=0,
    ge=0,
    title="Number of pages to skip in sorted query (to enable pagination).",
)

InvocationIdQueryParam: DecodedDatabaseIdField | None = Query(
    default=None, title="Invocation ID", description="Filter pages by this workflow invocation ID."
)

HistoryIdQueryParam: DecodedDatabaseIdField | None = Query(
    default=None,
    title="Filter pages by history ID.",
)

PageIdRevisionPathParam = DecodedDatabaseIdField

query_tags = [
    IndexQueryTag("title", "The page's title."),
    IndexQueryTag("slug", "The page's slug.", "s"),
    IndexQueryTag("tag", "The page's tags.", "t"),
    IndexQueryTag("user", "The page's owner's username.", "u"),
    IndexQueryTag("type", "Page type filter: 'standalone', 'history_attached', or 'all'."),
]

SearchQueryParam: str | None = search_query_param(
    model_name="Page",
    tags=query_tags,
    free_text_fields=["title", "slug", "tag", "user"],
)


@router.cbv
class FastAPIPages:
    service: PagesService = depends(PagesService)

    @router.get(
        "/api/pages",
        summary="Lists all Pages viewable by the user.",
        response_description="A list with summary page information.",
    )
    def index(
        self,
        response: Response,
        trans: ProvidesUserContext = DependsOnTrans,
        deleted: bool = DeletedQueryParam,
        limit: int = LimitQueryParam,
        offset: int = OffsetQueryParam,
        search: str | None = SearchQueryParam,
        show_own: bool = ShowOwnQueryParam,
        show_published: bool = ShowPublishedQueryParam,
        show_shared: bool = ShowSharedQueryParam,
        sort_by: PageSortByEnum = SortByQueryParam,
        sort_desc: bool = SortDescQueryParam,
        user_id: DecodedDatabaseIdField | None = UserIdQueryParam,
        invocation_id: DecodedDatabaseIdField | None = InvocationIdQueryParam,
        history_id: DecodedDatabaseIdField | None = HistoryIdQueryParam,
    ) -> PageSummaryList:
        """Get a list with summary information of all Pages available to the user."""
        payload = PageIndexQueryPayload.model_construct(
            deleted=deleted,
            limit=limit,
            offset=offset,
            search=search,
            show_own=show_own,
            show_published=show_published,
            show_shared=show_shared,
            sort_by=sort_by,
            sort_desc=sort_desc,
            user_id=user_id,
            invocation_id=invocation_id,
            history_id=history_id,
        )
        pages, total_matches = self.service.index(trans, payload, include_total_count=True)
        response.headers["total_matches"] = str(total_matches)
        return pages

    @router.post(
        "/api/pages",
        summary="Create a page and return it.",
        response_description="The page including the content of its latest revision.",
    )
    def create(
        self,
        trans: SessionRequestContext = DependsOnTrans,
        payload: CreatePagePayload = Body(...),
    ) -> PageDetails:
        """Creates a new Page."""
        return self.service.create(trans, payload)

    @router.delete(
        "/api/pages/{id}",
        summary="Marks the specific Page as deleted.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def delete(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ):
        """Marks the Page with the given ID as deleted."""
        self.service.delete(trans, id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.put(
        "/api/pages/{id}/undelete",
        summary="Undelete the specific Page.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def undelete(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ):
        """Marks the Page with the given ID as undeleted."""
        self.service.undelete(trans, id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.get(
        "/api/pages/{id}.pdf",
        summary="Return a PDF document of the last revision of the Page.",
        response_class=StreamingResponse,
        responses={
            200: {
                "description": "PDF document with the last revision of the page.",
                "content": {"application/pdf": {}},
            },
            501: {"description": "PDF conversion service not available."},
        },
    )
    def show_pdf(
        self,
        id: PageIdPathParam,
        trans: SessionRequestContext = DependsOnTrans,
    ):
        """Return a PDF document of the last revision of the Page.

        This feature may not be available in this Galaxy. Only available when Celery tasks are
        disabled; otherwise use `POST /api/pages/{id}/prepare_download`.
        """
        pdf_bytes = self.service.show_pdf(trans, id)
        return GalaxyStreamingResponse(io.BytesIO(pdf_bytes), media_type="application/pdf")

    @router.post(
        "/api/pages/{id}/prepare_download",
        summary="Return a PDF document of the last revision of the Page.",
        responses={
            200: {
                "description": "Short term storage reference for async monitoring of this download.",
            },
            501: {"description": "PDF conversion service not available."},
        },
    )
    def prepare_pdf(
        self,
        id: PageIdPathParam,
        trans: SessionRequestContext = DependsOnTrans,
    ) -> AsyncFile:
        """Return a STS download link for this page to be downloaded as a PDF.

        This feature may not be available in this Galaxy.
        """
        return self.service.prepare_pdf(trans, id)

    @router.get(
        "/api/pages/{id}",
        summary="Return a page summary and the content of the last revision.",
        response_description="The page summary information.",
    )
    def show(
        self,
        id: PageIdPathParam,
        trans: SessionRequestContext = DependsOnTrans,
    ) -> PageDetails:
        """Return summary information about a specific Page and the content of the last revision."""
        return self.service.show(trans, id)

    @router.get(
        "/api/pages/{id}/extraction_summary",
        summary="Summarize the page's history for workflow extraction, seeded from referenced outputs.",
        response_description="The history's extraction summary with seeded rows and exposed outputs.",
    )
    def extraction_summary(
        self,
        id: PageIdPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> WorkflowExtractionSummary:
        """Summarize the jobs in the page's history, preselecting the subgraph that
        produced the datasets/collections the page references."""
        return self.service.get_workflow_extraction_summary(trans, id)

    @router.get(
        "/api/pages/{id}/sharing",
        summary="Get the current sharing status of the given Page.",
    )
    def sharing(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Return the sharing status of the item."""
        return self.service.shareable_service.sharing(trans, id)

    @router.put(
        "/api/pages/{id}/enable_link_access",
        summary="Makes this item accessible by a URL link.",
    )
    def enable_link_access(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item accessible by a URL link and return the current sharing status."""
        return self.service.shareable_service.enable_link_access(trans, id)

    @router.put(
        "/api/pages/{id}/disable_link_access",
        summary="Makes this item inaccessible by a URL link.",
    )
    def disable_link_access(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item inaccessible by a URL link and return the current sharing status."""
        return self.service.shareable_service.disable_link_access(trans, id)

    @router.put(
        "/api/pages/{id}/publish",
        summary="Makes this item public and accessible by a URL link.",
    )
    def publish(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Makes this item publicly available by a URL link and return the current sharing status."""
        return self.service.shareable_service.publish(trans, id)

    @router.put(
        "/api/pages/{id}/unpublish",
        summary="Removes this item from the published list.",
    )
    def unpublish(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> SharingStatus:
        """Removes this item from the published list and return the current sharing status."""
        return self.service.shareable_service.unpublish(trans, id)

    @router.put(
        "/api/pages/{id}/share_with_users",
        summary="Share this item with specific users.",
    )
    def share_with_users(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: ShareWithPayload = Body(...),
    ) -> ShareWithStatus:
        """Shares this item with specific users and return the current sharing status."""
        return self.service.shareable_service.share_with_users(trans, id, payload)

    @router.put(
        "/api/pages/{id}/unshare_with_me",
        summary="Remove this item from the items shared with the current user.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def unshare_with_me(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
    ) -> Response:
        """Removes the current user's own share of this item. Other users' shares are left unchanged."""
        self.service.shareable_service.unshare_with_me(trans, id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.put(
        "/api/pages/{id}/slug",
        summary="Set a new slug for this shared item.",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    def set_slug(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
        payload: SetSlugPayload = Body(...),
    ):
        """Sets a new slug to access this item by URL. The new slug must be unique."""
        self.service.shareable_service.set_slug(trans, id, payload)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @router.put(
        "/api/pages/{id}",
        summary="Update a page and return it.",
        response_description="The page including the content of its latest revision.",
    )
    def update(
        self,
        id: PageIdPathParam,
        trans: SessionRequestContext = DependsOnTrans,
        payload: UpdatePagePayload = Body(...),
    ) -> PageDetails:
        """Updates an existing Page."""
        return self.service.update(trans, id, payload)

    @router.get(
        "/api/pages/{id}/revisions",
        summary="List all revisions of a page.",
    )
    def list_revisions(
        self,
        id: PageIdPathParam,
        trans: ProvidesUserContext = DependsOnTrans,
        sort_desc: bool = Query(
            default=False,
            title="Sort Descending",
            description="Sort by creation time descending (newest first) when true.",
        ),
    ) -> PageRevisionList:
        """List all revisions of a page, ordered by creation time."""
        return self.service.list_revisions(trans, id, sort_desc=sort_desc)

    @router.get(
        "/api/pages/{id}/revisions/{revision_id}",
        summary="Get a specific revision of a page.",
    )
    def show_revision(
        self,
        id: PageIdPathParam,
        revision_id: PageIdRevisionPathParam,
        trans: SessionRequestContext = DependsOnTrans,
    ) -> PageRevisionDetails:
        """Return the details of a specific page revision."""
        return self.service.show_revision(trans, id, revision_id)

    @router.post(
        "/api/pages/{id}/revisions/{revision_id}/revert",
        summary="Revert page to a specific revision.",
    )
    def revert_revision(
        self,
        id: PageIdPathParam,
        revision_id: PageIdRevisionPathParam,
        trans: SessionRequestContext = DependsOnTrans,
    ) -> PageRevisionDetails:
        """Restore a page to the content of a specific revision."""
        return self.service.revert_revision(trans, id, revision_id)
