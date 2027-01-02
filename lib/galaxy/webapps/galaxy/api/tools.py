import hashlib
import logging
import os
from collections.abc import Callable
from json import (
    dumps,
    loads,
)
from typing import (
    Any,
    cast,
)

from fastapi import (
    Body,
    Depends,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import UUID4
from starlette.datastructures import UploadFile as StarletteUploadFile
from starlette.responses import StreamingResponse

from galaxy import (
    exceptions,
    util,
    web,
)
from galaxy.datatypes.data import get_params_and_input_name
from galaxy.managers.citations import CitationsManager
from galaxy.managers.collections import DatasetCollectionManager
from galaxy.managers.context import (
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.managers.hdas import HDAManager
from galaxy.managers.histories import HistoryManager
from galaxy.managers.landing import LandingRequestManager
from galaxy.managers.tools import ToolRunReference
from galaxy.model import ToolRequest
from galaxy.model.dataset_collections.workbook_util import workbook_to_bytes
from galaxy.schema.fetch_data import (
    CreateDataLandingPayload,
    CreateFileLandingPayload,
    FetchDataFormPayload,
    FetchDataPayload,
)
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.schema import (
    ClaimLandingPayload,
    CreateToolLandingRequestPayload,
    ToolLandingRequest,
    ToolRequestDetailedModel,
)
from galaxy.schema.tool_outputs import (
    ToolOutputsPreview,
    ToolOutputsPreviewRequest,
)
from galaxy.tool_util.parameters import (
    LandingRequestToolState,
    RequestToolState,
    TestCaseToolState,
    ToolParameterT,
)
from galaxy.tool_util.parameters.data_inputs import ToolDataInput
from galaxy.tool_util.verify import ToolTestDescriptionDict
from galaxy.tool_util_models import (
    lift_user_tool_source,
    ParsedTool,
    UserToolSource,
)
from galaxy.tools.evaluation import global_tool_errors
from galaxy.tools.fetch.workbooks import (
    FetchWorkbookCollectionType,
    FetchWorkbookType,
    generate,
    GenerateFetchWorkbookRequest,
    parse,
    ParsedFetchWorkbook,
    ParseFetchWorkbook,
)
from galaxy.tools.help_images import HELP_IMAGE_SECURITY_HEADERS
from galaxy.tools.job_parameters import TARGET_DATATYPE
from galaxy.tools.parameters.pagination import OptionsPaginationT
from galaxy.util.json import safe_dumps
from galaxy.util.zipstream import ZipstreamWrapper
from galaxy.web import (
    expose_api,
    expose_api_anonymous,
    expose_api_anonymous_and_sessionless,
    expose_api_raw_anonymous_and_sessionless,
    format_return_as_json,
)
from galaxy.webapps.base.api import (
    cached_file_response,
    etag_matches,
)
from galaxy.webapps.base.controller import UsesVisualizationMixin
from galaxy.webapps.base.webapp import GalaxyWebTransaction
from galaxy.webapps.galaxy.api.common import (
    lift_headers,
    serve_workbook,
)
from galaxy.webapps.galaxy.services.base import tool_request_detailed_to_model
from galaxy.webapps.galaxy.services.tools import (
    get_tool,
    PROTECTED_TOOLS,
    ToolsService,
)
from . import (
    APIContentTypeRoute,
    as_form,
    BaseGalaxyAPIController,
    depends,
    DependsOnTrans,
    json_schema_response_for_tool_state_model,
    LandingCorsRoute,
    LandingUuidPathParam,
    Router,
)
from .biotools import json_formatter

log = logging.getLogger(__name__)

# Tool search bypasses the fulltext for the following list of terms
SEARCH_RESERVED_TERMS_FAVORITES = ["#favs", "#favorites", "#favourites"]

# The icon URL is not versioned, so the icon may change under the same URL.
ICON_HEADERS = {"Cache-Control": "public, max-age=86400"}  # 1 day
HELP_IMAGE_HEADERS = {
    # Private: the tool may be access controlled.
    "Cache-Control": "private, max-age=3600",
    **HELP_IMAGE_SECURITY_HEADERS,
}

# Tool listings depend on who is asking, so shared caches must not keep them,
# but browsers may, provided they revalidate with the ETag on every use.
TOOL_LISTING_CACHE_CONTROL = "private, no-cache"


class FormDataApiRoute(APIContentTypeRoute):
    match_content_type = "multipart/form-data"


class JsonApiRoute(APIContentTypeRoute):
    match_content_type = "application/json"


class PNGIconResponse(FileResponse):
    media_type = "image/png"


def _conditional_json_response(trans: GalaxyWebTransaction, etag: str, body: Callable[[], bytes]) -> bytes:
    """Answer with ``body()`` or, if the client holds this version already, a bodiless 304."""
    trans.response.headers["Cache-Control"] = TOOL_LISTING_CACHE_CONTROL
    trans.response.headers["ETag"] = etag
    if_none_match = trans.request.headers.get("If-None-Match")
    if if_none_match is not None and etag_matches(if_none_match, etag.strip('"')):
        trans.response.status = 304
        return b""
    return body()


FetchWorkbookTypeQueryParam: FetchWorkbookType = Query(
    default="datasets",
    title="Workbook Type",
    description="Generate a workbook for simple datasets or a collection.",
)
FetchWorkbookCollectionTypeQueryParam: FetchWorkbookCollectionType = Query(
    default="list",
    title="Collection Type",
    description="Generate workbook for specified collection type (not all collection types are supported)",
)
FetchWorkbookFilenameQueryParam: str | None = Query(
    None,
    description="Filename of the workbook download to generate",
)


router = Router(tags=["tools"])

FetchDataForm = as_form(FetchDataFormPayload)

ToolIDPathParam: str = Path(
    ...,
    title="Tool ID",
    description="The tool ID for the lineage stored in Galaxy's toolbox.",
)
ToolVersionPathParam: str = Path(
    ...,
    title="Tool Version",
    description="The full version string defined on the Galaxy tool wrapper.",
)
ToolVersionQueryParam: str | None = Query(default=None, title="Tool Version", description="")
ToolIdsQueryParam: list[str] | None = Query(
    default=None,
    title="Tool IDs",
    description="Full ids of the tools to return, including the version of tool shed tools.",
)
ToolTypeQueryParam: str | None = Query(
    default=None,
    title="Tool Type",
    description="Only include tools of this `tool_type`, e.g. `interactive`.",
)


async def get_files(request: Request, files: list[UploadFile] | None = None):
    # FastAPI's UploadFile is a very light wrapper around starlette's UploadFile
    files2: list[StarletteUploadFile] = cast(list[StarletteUploadFile], files or [])
    if not files2:
        data = await request.form()
        for value in data.values():
            if isinstance(value, StarletteUploadFile):
                files2.append(value)
    return files2


@router.cbv
class FetchTools:
    service: ToolsService = depends(ToolsService)
    landing_manager: LandingRequestManager = depends(LandingRequestManager)

    @router.post("/api/tools/fetch", summary="Upload files to Galaxy", route_class_override=JsonApiRoute)
    def fetch_json(self, payload: FetchDataPayload = Body(...), trans: ProvidesHistoryContext = DependsOnTrans):
        return self.service.create_fetch(trans, payload)

    @router.post(
        "/api/tools/fetch",
        summary="Upload files to Galaxy",
        route_class_override=FormDataApiRoute,
    )
    def fetch_form(
        self,
        payload: FetchDataFormPayload = Depends(FetchDataForm.as_form),
        trans: ProvidesHistoryContext = DependsOnTrans,
        files: list[StarletteUploadFile] = Depends(get_files),
    ):
        return self.service.create_fetch(trans, payload, files)

    @router.post(
        "/api/tools/outputs_preview",
        operation_id="tools__outputs_preview",
        summary="Describe the outputs a tool request would create, without running the tool",
        unstable=True,
    )
    def outputs_preview(
        self,
        payload: ToolOutputsPreviewRequest = Body(...),
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> ToolOutputsPreview:
        return self.service.preview_outputs(trans, payload)

    @router.get(
        "/api/tools/fetch/workbook",
        summary="Generate a template workbook to use with the activity builder UI",
        response_class=StreamingResponse,
        operation_id="tools__fetch_workbook_download",
    )
    def fetch_workbook(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        type: FetchWorkbookType = FetchWorkbookTypeQueryParam,
        collection_type: FetchWorkbookCollectionType = FetchWorkbookCollectionTypeQueryParam,
        filename: str | None = FetchWorkbookFilenameQueryParam,
    ):
        generate_request = GenerateFetchWorkbookRequest(
            type=type,
            collection_type=collection_type,
        )
        workbook = generate(generate_request)
        contents = workbook_to_bytes(workbook)
        return serve_workbook(contents, filename)

    @router.post(
        "/api/tools/fetch/workbook/parse",
        summary="Generate a template workbook to use with the activity builder UI",
        operation_id="tools__fetch_workbook_parse",
    )
    def parse_workbook(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        payload: ParseFetchWorkbook = Body(...),
    ) -> ParsedFetchWorkbook:
        return parse(payload)

    @router.get(
        "/api/tools/{tool_id:path}/icon",
        summary="Get the icon image associated with a tool",
        response_class=PNGIconResponse,
        responses={
            200: {
                "content": {"image/png": {}},
                "description": "Tool icon image in PNG format",
            },
            304: {
                "description": "Tool icon image has not been modified since the last request",
            },
            404: {
                "description": "Tool icon file not found or not provided by the tool",
            },
        },
    )
    def get_icon(self, request: Request, tool_id: str, trans: ProvidesHistoryContext = DependsOnTrans):
        """Returns the icon image associated with a tool.

        The icon image is served with caching headers to allow for efficient
        client-side caching. The icon image is expected to be in PNG format.
        """
        tool_icon_path = self.service.get_tool_icon_path(trans=trans, tool_id=tool_id)
        return cached_file_response(request, tool_icon_path, PNGIconResponse.media_type, ICON_HEADERS)

    @router.get(
        "/api/tools/{tool_id:path}/help_image",
        summary="Get an image referenced by a tool's help",
        response_class=FileResponse,
        responses={
            200: {"content": {"image/*": {}}, "description": "The image file"},
            304: {"description": "The image has not been modified since the last request"},
            404: {"description": "The tool or the image wasn't found, or the file isn't a servable image"},
        },
    )
    def get_help_image(
        self,
        request: Request,
        tool_id: str,
        path: str = Query(
            ...,
            description="Path relative to the tool's directory. A path outside `static/images/` is looked up there first.",
        ),
        tool_version: str | None = Query(default=None, description="The tool version."),
        trans: ProvidesHistoryContext = DependsOnTrans,
    ):
        """Return an image shipped with a tool that its help references by a relative path."""
        image_path, media_type = self.service.get_tool_help_image(trans, tool_id, path, tool_version)
        return cached_file_response(request, image_path, media_type, HELP_IMAGE_HEADERS)

    @router.post("/api/file_landings", public=True, allow_cors=LandingCorsRoute)
    def create_file_landing(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        file_landing_request: CreateFileLandingPayload = Body(...),
    ) -> ToolLandingRequest:
        tool_landing_request = self.service.file_landing_to_tool_landing(trans, file_landing_request)
        return self.landing_manager.create_tool_landing_request(tool_landing_request)

    @router.post("/api/data_landings", public=True, allow_cors=LandingCorsRoute)
    def create_data_landing(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        data_landing_request: CreateDataLandingPayload = Body(...),
    ) -> ToolLandingRequest:
        tool_landing_request = self.service.data_landing_to_tool_landing(trans, data_landing_request)
        return self.landing_manager.create_tool_landing_request(tool_landing_request)

    @router.get(
        "/api/tool_requests/{id}",
        summary="Get tool request state.",
    )
    def get_tool_request(
        self,
        id: DecodedDatabaseIdField,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> ToolRequestDetailedModel:
        tool_request = self._get_tool_request_or_raise_not_found(trans, id)
        return tool_request_detailed_to_model(tool_request, trans.security)

    @router.get(
        "/api/tool_requests/{id}/state",
        summary="Get tool request state.",
    )
    def tool_request_state(
        self,
        id: DecodedDatabaseIdField,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> str:
        tool_request = self._get_tool_request_or_raise_not_found(trans, id)
        state = tool_request.state
        if not state:
            raise exceptions.InconsistentDatabase()
        return state

    @router.get(
        "/api/tools/{tool_id:path}/inputs",
        summary="Get tool inputs.",
    )
    def tool_inputs(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str | None = ToolVersionQueryParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> list[ToolParameterT]:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        return self.service.inputs(trans, tool_run_ref)

    def _get_tool_request_or_raise_not_found(
        self, trans: ProvidesHistoryContext, id: DecodedDatabaseIdField
    ) -> ToolRequest:
        tool_request = trans.app.model.context.get(ToolRequest, id)
        if tool_request is None:
            raise exceptions.ObjectNotFound()
        return tool_request

    @router.post("/api/tool_landings", public=True, allow_cors=LandingCorsRoute)
    def create_landing(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        tool_landing_request: CreateToolLandingRequestPayload = Body(...),
    ) -> ToolLandingRequest:
        if (tool_id := tool_landing_request.tool_id) in PROTECTED_TOOLS:
            raise exceptions.RequestParameterInvalidException(
                f"Cannot execute tool [{tool_id}] directly, must use alternative endpoint."
            )
        return self.landing_manager.create_tool_landing_request(tool_landing_request)

    @router.post("/api/tool_landings/{uuid}/claim")
    def claim_landing(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = LandingUuidPathParam,
        payload: ClaimLandingPayload | None = Body(...),
    ) -> ToolLandingRequest:
        return self.landing_manager.claim_tool_landing_request(trans, uuid, payload)

    @router.get("/api/tool_landings/{uuid}")
    def get_landing(
        self,
        trans: ProvidesUserContext = DependsOnTrans,
        uuid: UUID4 = LandingUuidPathParam,
    ) -> ToolLandingRequest:
        return self.landing_manager.get_tool_landing_request(trans, uuid)

    # Tool shed GUIDs contain slashes, so tool_id uses the greedy path converter.
    # The versioned routes come first: their unversioned siblings would otherwise
    # match /api/tools/<id>/versions/<version>/... with the version in tool_id.
    @router.get(
        "/api/tools/{tool_id:path}/versions/{tool_version}/interop",
        operation_id="tools__versioned_interop",
        summary="Return Galaxy's meta model description of the tool's metadata, inputs, and outputs.",
    )
    def parsed_tool_versioned(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str = ToolVersionPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> ParsedTool:
        return self._parsed_tool(trans, tool_id, tool_version)

    @router.get(
        "/api/tools/{tool_id:path}/versions/{tool_version}/parameter_request_schema",
        operation_id="tools__versioned_parameter_request_schema",
        summary="Return a JSON schema description of the tool's inputs for the tool request API.",
    )
    def tool_state_request_versioned(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str = ToolVersionPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(RequestToolState, inputs)

    @router.get(
        "/api/tools/{tool_id:path}/versions/{tool_version}/parameter_landing_request_schema",
        operation_id="tools__versioned_parameter_landing_request_schema",
        summary="Return a JSON schema description of the tool's inputs for the tool landing request API.",
    )
    def tool_state_landing_request_versioned(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str = ToolVersionPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(LandingRequestToolState, inputs)

    @router.get(
        "/api/tools/{tool_id:path}/versions/{tool_version}/parameter_test_case_xml_schema",
        operation_id="tools__versioned_parameter_test_case_xml_schema",
        summary="Return a JSON schema description of the tool's inputs for test case construction.",
    )
    def tool_state_test_case_xml_versioned(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str = ToolVersionPathParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(TestCaseToolState, inputs)

    @router.get(
        "/api/tools/{tool_id:path}/parameter_request_schema",
        operation_id="tools__parameter_request_schema",
        summary="Return a JSON schema description of the tool's inputs for the tool request API that will be added to Galaxy at some point",
        description="The tool request schema includes validation of map/reduce concepts that can be consumed by the tool execution API and not just the request for a single execution.",
    )
    def tool_state_request(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str | None = ToolVersionQueryParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(
            RequestToolState,
            inputs,
        )

    @router.get(
        "/api/tools/{tool_id:path}/parameter_landing_request_schema",
        operation_id="tools__parameter_landing_request_schema",
        summary="Return a JSON schema description of the tool's inputs for the tool landing request API.",
    )
    def tool_state_landing_request(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str | None = ToolVersionQueryParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(
            LandingRequestToolState,
            inputs,
        )

    @router.get(
        "/api/tools/{tool_id:path}/parameter_test_case_xml_schema",
        operation_id="tools__parameter_test_case_xml_schema",
        summary="Return a JSON schema description of the tool's inputs for test case construction.",
    )
    def tool_state_test_case_xml(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str | None = ToolVersionQueryParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> Response:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        inputs = self.service.inputs(trans, tool_run_ref)
        return json_schema_response_for_tool_state_model(
            TestCaseToolState,
            inputs,
        )

    @router.get(
        "/api/tags/tool_tags",
        operation_id="tags__tool_tags",
        summary="Return the curated tool-id to tag-name mapping for currently-loaded tools.",
    )
    def tool_tags(self, trans: ProvidesHistoryContext = DependsOnTrans) -> dict[str, list[str]]:
        return self.service.curated_tool_tags_by_id(trans)

    @router.get(
        "/api/tools/data_inputs",
        operation_id="tools__data_inputs",
        summary="Return the dataset and collection inputs of the tools the user can see, by tool id.",
        description="Covers the tools `GET /api/tools?in_panel=false` lists; tools without data inputs are left out.",
    )
    def data_inputs(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        tool_type: str | None = ToolTypeQueryParam,
    ) -> dict[str, list[ToolDataInput]]:
        return self.service.data_inputs_by_tool_id(trans, tool_type=tool_type)

    @router.get(
        "/api/tools/entries",
        operation_id="tools__entries",
        summary="Return the flat tool listing entries of the given tool ids.",
        description=(
            "Entries have the shape of `GET /api/tools?in_panel=false`. Ids of tools that are not installed or "
            "that the user cannot see are left out. A client that loads the listing with `latest_only=true` "
            "uses this to add the older tool versions that favorites or recently used tools refer to."
        ),
    )
    def entries(
        self,
        trans: ProvidesHistoryContext = DependsOnTrans,
        tool_ids: list[str] | None = ToolIdsQueryParam,
    ) -> list[dict[str, Any]]:
        return self.service.list_tools_by_id(trans, tool_ids or [])

    @router.get(
        "/api/tools/{tool_id:path}/interop",
        operation_id="tools__interop",
        summary="Return Galaxy's meta model description of the tool's metadata, inputs, and outputs.",
    )
    def parsed_tool(
        self,
        tool_id: str = ToolIDPathParam,
        tool_version: str | None = ToolVersionQueryParam,
        trans: ProvidesHistoryContext = DependsOnTrans,
    ) -> ParsedTool:
        return self._parsed_tool(trans, tool_id, tool_version)

    def _parsed_tool(
        self,
        trans: ProvidesHistoryContext,
        tool_id: str,
        tool_version: str | None,
    ) -> ParsedTool:
        tool_run_ref = ToolRunReference(tool_id=tool_id, tool_version=tool_version, tool_uuid=None)
        tool = get_tool(trans, tool_run_ref)
        return tool.parsed_tool()


class ToolsController(BaseGalaxyAPIController, UsesVisualizationMixin):
    """
    RESTful controller for interactions with tools.
    """

    citations_manager: CitationsManager = depends(CitationsManager)
    history_manager: HistoryManager = depends(HistoryManager)
    hda_manager: HDAManager = depends(HDAManager)
    hdca_manager: DatasetCollectionManager = depends(DatasetCollectionManager)
    service: ToolsService = depends(ToolsService)

    @expose_api_raw_anonymous_and_sessionless
    def index(self, trans: GalaxyWebTransaction, **kwds):
        """
        GET /api/tools

        returns a list of tools defined by parameters

        :param in_panel: if true, tools are returned in panel structure,
                         including sections and labels
        :param view: ToolBox view to apply (default is 'default')
        :param q: if present search on the given query will be performed
        :param tool_id: if present the given tool_id will be searched for
                        all installed versions
        :param tool_help: if true, include each tool's help as written (``help``)
                          and its format (``help_format``)
        :param latest_only: only with ``in_panel=false``: list each tool in its
                            newest version only, the version the panel shows;
                            ``GET /api/tools/entries`` returns other versions

        Note: When cached toolbox is enabled, search and flat listing use a
        pre-computed index for O(1) access instead of iterating over all tools.

        The flat listing (``in_panel=false`` without ``tool_help``) carries an
        ETag, and a request whose ``If-None-Match`` matches it gets a 304.
        """

        # Read params.
        in_panel = util.string_as_bool(kwds.get("in_panel", "True"))
        q = kwds.get("q", "")
        tool_id = kwds.get("tool_id", "")
        tool_help = util.string_as_bool(kwds.get("tool_help", "False"))
        latest_only = util.string_as_bool(kwds.get("latest_only", "False"))
        view = kwds.get("view", None)

        # Find whether to search.
        if q:
            if trans.user and q in SEARCH_RESERVED_TERMS_FAVORITES:
                if "favorites" in trans.user.preferences:
                    favorites = loads(trans.user.preferences["favorites"])
                    hits = favorites["tools"]
                else:
                    hits = None
                results = []
                if hits:
                    for hit in hits:
                        try:
                            tool = self.service._get_tool(trans, hit, user=trans.user)
                            if tool.id:
                                results.append(tool.id)
                        except exceptions.AuthenticationFailed:
                            pass
                        except exceptions.ObjectNotFound:
                            pass
                return format_return_as_json(results, pretty=trans.debug)
            return format_return_as_json(self.service.search_tools(trans, q, view=view), pretty=trans.debug)

        # Find whether to detect.
        if tool_id:
            detected_versions = self.service._detect(trans, tool_id)
            return format_return_as_json(detected_versions, pretty=trans.debug)

        if latest_only and in_panel:
            raise exceptions.RequestParameterInvalidException("latest_only requires in_panel=false")

        # Return everything.
        try:
            if in_panel or tool_help:
                tools = self.service.list_tools(
                    trans, in_panel=in_panel, tool_help=tool_help, view=view, latest_only=latest_only
                )
                return format_return_as_json(tools, pretty=trans.debug)
            listing = self.service.tool_list_response(trans, latest_only=latest_only)
        except exceptions.MessageException:
            raise
        except Exception:
            msg = "Error: Could not convert toolbox to dictionary"
            log.exception(msg)
            raise exceptions.InternalServerError(msg)
        return _conditional_json_response(trans, listing.etag, listing.body)

    @expose_api_anonymous_and_sessionless
    def panel_views(self, trans: GalaxyWebTransaction, **kwds):
        """
        GET /api/tool_panels
        returns a dictionary of available tool panel views and default view

        Note: When cached toolbox is enabled, this endpoint uses a pre-computed index
        for O(1) access.
        """
        return self.service.get_panel_views(trans)

    @expose_api_raw_anonymous_and_sessionless
    def panel_view(self, trans: GalaxyWebTransaction, view, **kwds):
        """
        GET /api/tool_panels/{view}

        returns a dictionary of tools and tool sections for the given view

        The response carries an ETag, and a request whose ``If-None-Match``
        matches it gets a 304.
        """

        # Return panel view.
        try:
            panel = self.app.toolbox.to_panel_view(trans, view=view)
        except exceptions.MessageException:
            raise
        except Exception:
            raise exceptions.InternalServerError("Error: Could not convert toolbox to dictionary")
        body = safe_dumps(panel).encode()
        etag = f'"{hashlib.blake2b(body, digest_size=16).hexdigest()}"'
        return _conditional_json_response(trans, etag, lambda: body)

    @expose_api_anonymous_and_sessionless
    def show(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}

        Returns tool information

            parameters:

                io_details   - if true, parameters and inputs are returned
                link_details - if true, hyperlink to the tool is returned
                tool_version - if provided return this tool version
                exact        - if true, 404 unless the tool found has the requested id (full
                               guid, versionless guid or short id) and tool_version (by default
                               another version of the tool is returned); ignored with tool_uuid
        """
        io_details = util.string_as_bool(kwd.get("io_details", False))
        link_details = util.string_as_bool(kwd.get("link_details", False))
        exact = util.string_as_bool(kwd.get("exact", False))
        tool_version = kwd.get("tool_version")
        tool_uuid = kwd.get("tool_uuid")
        tool = self.service._get_materialized_tool(
            trans,
            id,
            user=trans.user,
            tool_version=tool_version,
            tool_uuid=tool_uuid,
            materialization_reason="detail",
            exact=exact,
        )
        return tool.to_dict(trans, io_details=io_details, link_details=link_details)

    @expose_api_anonymous_and_sessionless
    @json_formatter
    def biotools(self, trans, id, **kwd):
        """
        GET /api/tools/{tool_id}/biotools
        Return json that can be consumed by the ELIXIR registry.
        """
        # TODO: Move this into tool.
        def to_dict(x):
            return x.to_dict()

        tool = self._get_tool(id, user=trans.user)
        input_param = list()
        for name, param in tool.inputs.items():
            input_param.append(param.to_dict(trans))
        output_param = list()
        for name, param in tool.outputs.items():
            output_param.append(param.to_dict(app=self.app))

        # TODO: absent tags, contactEmail, contactName, usesHomepage, homepage, accessibility
        return {
            "tool_name": tool.name,
            "description": tool.description,
            "tool_id": tool.id,
            "inputs": input_param,
            "outputs": output_param,
            "tool_version": tool.version,
            "section": tool.get_panel_section(),
            "dependency_shell_commands": tool.build_dependency_shell_commands(),
            "tool_dir": tool.tool_dir,
            "tool_shed": tool.tool_shed,
            "repository_name": tool.repository_name,
            "repository_owner": tool.repository_owner,
            "installed_changeset_revision": None,
            "guid": tool.guid,
        }

    @expose_api_anonymous
    def build(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}/build
        Returns a tool model including dynamic parameters and updated values, repeats block etc.
        """
        kwd = _kwd_or_payload(kwd)
        tool_version = kwd.get("tool_version")
        tool_uuid = kwd.get("tool_uuid")
        history = None
        if history_id := kwd.pop("history_id", None):
            history = self.history_manager.get_owned(
                self.decode_id(history_id), trans.user, current_history=trans.history
            )
        options_pagination = _parse_options_pagination(kwd.pop("options_pagination", None))
        tool = self.service._get_materialized_tool(
            trans,
            id,
            tool_version=tool_version,
            user=trans.user,
            tool_uuid=tool_uuid,
            materialization_reason="serialization",
        )
        return tool.to_json(trans, kwd.get("inputs", kwd), history=history, options_pagination=options_pagination)

    @web.require_admin
    @expose_api
    def test_data_path(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}/test_data_path?tool_version={tool_version}
        """
        kwd = _kwd_or_payload(kwd)
        tool_version = kwd.get("tool_version", None)
        tool = self.service._get_materialized_tool(
            trans, id, tool_version=tool_version, user=trans.user, materialization_reason="tests"
        )
        try:
            path = tool.test_data_path(kwd.get("filename"))
        except ValueError as e:
            raise exceptions.MessageException(str(e))
        if path:
            return path
        else:
            raise exceptions.ObjectNotFound("Specified test data path not found.")

    @expose_api_raw_anonymous_and_sessionless
    def test_data_download(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}/test_data_download?tool_version={tool_version}&filename={filename}
        """
        tool_version = kwd.get("tool_version", None)
        tool = self.service._get_materialized_tool(
            trans, id, tool_version=tool_version, user=trans.user, materialization_reason="tests"
        )
        filename = kwd.get("filename")
        if filename is None:
            raise exceptions.ObjectNotFound("Test data filename not specified.")
        if path := tool.test_data_path(filename):
            if os.path.isfile(path):
                trans.response.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
                return open(path, mode="rb")
            elif os.path.isdir(path):
                # Set upstream_mod_zip to false, otherwise tool data must be among allowed internal routes
                archive = ZipstreamWrapper(
                    upstream_mod_zip=False,
                    upstream_gzip=self.app.config.upstream_gzip,
                    archive_name=filename,
                )
                archive.write(path)
                trans.response.headers.update(archive.get_headers())
                return archive.response()
        raise exceptions.ObjectNotFound("Specified test data path not found.")

    @expose_api_anonymous_and_sessionless
    def tests_summary(self, trans: GalaxyWebTransaction, **kwd):
        """
        GET /api/tools/tests_summary

        Fetch summary information for each tool and version combination with tool tests
        defined. This summary information currently includes tool name and a count of
        the tests.

        Fetch complete test data for each tool with /api/tools/{tool_id}/test_data?tool_version=<tool_version>

        Note: When cached toolbox is enabled, this endpoint uses a pre-computed index
        for O(1) access instead of iterating over all tools.
        """
        return self.service.get_tests_summary(trans)

    @expose_api_anonymous_and_sessionless
    def test_data(self, trans: GalaxyWebTransaction, id, **kwd) -> list[ToolTestDescriptionDict]:
        """
        GET /api/tools/{tool_id}/test_data?tool_version={tool_version}

        This API endpoint is unstable and experimental. In particular the format of the
        response has not been entirely nailed down (it exposes too many Galaxy
        internals/Pythonisms in a rough way). If this endpoint is being used from outside
        of scripts shipped with Galaxy let us know and please be prepared for the response
        from this API to change its format in some ways.

        If tool version is not passed, it is assumed to be latest. Tool version can be
        set as '*' to get tests for all configured versions.
        """
        kwd = _kwd_or_payload(kwd)
        tool_version = kwd.get("tool_version", None)
        if tool_version == "*":
            tool_likes = self.app.toolbox.get_tool(id, get_all_versions=True)
            for tool in tool_likes:
                if not tool.allow_user_access(trans.user):
                    raise exceptions.AuthenticationFailed(f"Access denied, please login for tool with id '{id}'.")
            tools = [self.app.toolbox.materialize_tool(tool, reason="tests") for tool in tool_likes]
        else:
            tools = [
                self.service._get_materialized_tool(
                    trans, id, tool_version=tool_version, user=trans.user, materialization_reason="tests"
                )
            ]

        test_defs = []
        for tool in tools:
            test_defs.extend([t.to_dict() for t in tool.tests or []])
        return test_defs

    @web.require_admin
    @expose_api
    def reload(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}/reload
        Reload specified tool.
        """
        trans.app.queue_worker.send_control_task("reload_tool", noop_self=True, kwargs={"tool_id": id})
        message, status = trans.app.toolbox.reload_tool_by_id(id)
        if status == "error":
            raise exceptions.MessageException(message)
        return {"message": message}

    @web.require_admin
    @expose_api
    def all_requirements(self, trans: GalaxyWebTransaction, **kwds):
        """
        GET /api/tools/all_requirements
        Return list of unique requirements for all tools.

        Note: When cached toolbox is enabled, this endpoint uses a pre-computed index
        for O(1) access instead of iterating over all tools.
        """
        return self.service.get_all_requirements(trans)

    @web.require_admin
    @expose_api
    def requirements(self, trans: GalaxyWebTransaction, id, **kwds):
        """
        GET /api/tools/{tool_id}/requirements
        Return the resolver status for a specific tool id.
        [{"status": "installed", "name": "hisat2", "versionless": false, "resolver_type": "conda", "version": "2.0.3", "type": "package"}]
        """
        tool = self.service._get_materialized_tool(trans, id, user=trans.user, materialization_reason="dependency")
        return tool.tool_requirements_status

    @web.require_admin
    @expose_api
    def install_dependencies(self, trans: GalaxyWebTransaction, id, **kwds):
        """
        POST /api/tools/{tool_id}/dependencies

        This endpoint is also available through POST /api/tools/{tool_id}/install_dependencies,
        but will be deprecated in the future.

        Attempts to install requirements via the dependency resolver

        parameters:
            index:
                index of dependency resolver to use when installing dependency.
                Defaults to using the highest ranking resolver

            resolver_type:           Use the dependency resolver of this resolver_type to install dependency.
            build_dependency_cache:  If true, attempts to cache dependencies for this tool
            force_rebuild:           If true and cache dir exists, attempts to delete cache dir
        """
        tool = self.service._get_materialized_tool(trans, id, user=trans.user, materialization_reason="dependency")
        tool._view.install_dependencies(tool.requirements, **kwds)
        if kwds.get("build_dependency_cache"):
            tool.build_dependency_cache(**kwds)
        # TODO: rework resolver install system to log and report what has been done.
        # _view.install_dependencies should return a dict with stdout, stderr and success status
        return tool.tool_requirements_status

    @web.require_admin
    @expose_api
    def uninstall_dependencies(self, trans: GalaxyWebTransaction, id, **kwds):
        """
        DELETE /api/tools/{tool_id}/dependencies

        Attempts to uninstall requirements via the dependency resolver

        parameters:

            index:

                index of dependency resolver to use when installing dependency.
                Defaults to using the highest ranking resolver

            resolver_type: Use the dependency resolver of this resolver_type to install dependency
        """
        tool = self.service._get_materialized_tool(trans, id, user=trans.user, materialization_reason="dependency")
        tool._view.uninstall_dependencies(requirements=tool.requirements, **kwds)
        # TODO: rework resolver install system to log and report what has been done.
        return tool.tool_requirements_status

    @web.require_admin
    @expose_api
    def build_dependency_cache(self, trans: GalaxyWebTransaction, id, **kwds):
        """
        POST /api/tools/{tool_id}/build_dependency_cache
        Attempts to cache installed dependencies.

        parameters:
            force_rebuild:           If true and chache dir exists, attempts to delete cache dir
        """
        tool = self.service._get_materialized_tool(trans, id, materialization_reason="dependency")
        tool.build_dependency_cache(**kwds)
        # TODO: Should also have a more meaningful return.
        return tool.tool_requirements_status

    @web.require_admin
    @expose_api
    def diagnostics(self, trans: GalaxyWebTransaction, id, **kwd):
        """
        GET /api/tools/{tool_id}/diagnostics
        Return diagnostic information to help debug panel
        and dependency related problems.
        """

        # TODO: Move this into tool.
        def to_dict(x):
            return x.to_dict()

        tool = self.service._get_materialized_tool(trans, id, user=trans.user, materialization_reason="job_setup")
        if hasattr(tool, "lineage") and tool.lineage is not None:
            lineage_dict = tool.lineage.to_dict()
        else:
            lineage_dict = None
        tool_shed_dependencies_dict: list | None = None
        if tool_shed_dependencies := tool.installed_tool_dependencies:
            tool_shed_dependencies_dict = list(map(to_dict, tool_shed_dependencies))
        return {
            "tool_id": tool.id,
            "tool_version": tool.version,
            "dependency_shell_commands": tool.build_dependency_shell_commands(),
            "lineage": lineage_dict,
            "requirements": list(map(to_dict, tool.requirements)),
            "installed_tool_shed_dependencies": tool_shed_dependencies_dict,
            "tool_dir": tool.tool_dir,
            "tool_shed": tool.tool_shed,
            "repository_name": tool.repository_name,
            "repository_owner": tool.repository_owner,
            "installed_changeset_revision": None,
            "guid": tool.guid,
        }

    @expose_api_anonymous_and_sessionless
    def citations(self, trans: GalaxyWebTransaction, id, **kwds):
        citations, errors = self.citations_manager.citations_for_tool_ids([id])
        return [citation.to_dict("bibtex").model_dump() for citation in citations] + [
            error.model_dump() for error in errors
        ]

    @expose_api
    def conversion(self, trans: GalaxyWebTransaction, tool_id, payload, **kwd):
        converter = self.service._get_materialized_tool(
            trans, tool_id, user=trans.user, materialization_reason="execution"
        )
        target_type = payload.get("target_type")
        source_type = payload.get("source_type")
        input_src = payload.get("src")
        input_id = payload.get("id")
        # List of string of dependencies
        try:
            deps = trans.app.datatypes_registry.converter_deps[source_type][target_type]
        except KeyError:
            deps = {}
        # Generate parameter dictionary
        params, input_name = get_params_and_input_name(converter, deps)
        params = {}
        # determine input parameter name and add to params

        params[input_name] = {
            "values": [
                {
                    "id": input_id,
                    "src": input_src,
                }
            ],
            "batch": input_src == "hdca",
        }
        if history_id := payload.get("history_id"):
            decoded_id = self.decode_id(history_id)
            target_history = self.history_manager.get_owned(decoded_id, trans.user, current_history=trans.history)
        else:
            if input_src == "hdca":
                hdca = self.hdca_manager.get_dataset_collection_instance(trans, instance_type="history", id=input_id)
                assert hdca.history
                target_history = hdca.history
            elif input_src == "hda":
                decoded_id = trans.app.security.decode_id(input_id)
                hda = self.hda_manager.get_accessible(decoded_id, trans.user)
                assert hda.history
                target_history = hda.history
                self.history_manager.error_unless_owner(target_history, trans.user, current_history=trans.history)
            else:
                raise exceptions.RequestParameterInvalidException("Must run conversion on either hdca or hda.")

        self.history_manager.error_unless_mutable(target_history)

        # Make the target datatype available to the converter
        params[TARGET_DATATYPE] = target_type
        vars = converter.handle_input(trans, params, history=target_history)
        return self.service._handle_inputs_output_to_api_response(trans, converter, target_history, vars)

    @expose_api_anonymous_and_sessionless
    def xrefs(self, trans: GalaxyWebTransaction, id, **kwds):
        tool = self.service._get_tool(trans, id, user=trans.user)
        return tool.xrefs

    @web.require_admin
    @web.legacy_expose_api_raw
    def download(self, trans: GalaxyWebTransaction, id, **kwds):
        tool_tarball = trans.app.toolbox.package_tool(trans, id)
        trans.response.set_content_type("application/x-gzip")
        download_file = open(tool_tarball, "rb")
        trans.response.headers["Content-Disposition"] = f'attachment; filename="{id}.tgz"'
        return download_file

    @expose_api_raw_anonymous_and_sessionless
    def raw_tool_source(self, trans: GalaxyWebTransaction, id, **kwds):
        """Returns tool source. ``language`` is included in the response header."""
        if not trans.app.config.enable_tool_source_display and not trans.user_is_admin:
            raise exceptions.InsufficientPermissionsException(
                "Only administrators may display tool sources on this Galaxy server."
            )
        tool_uuid = kwds.get("tool_uuid")
        tool = self.service._get_materialized_tool(
            trans,
            id,
            user=trans.user,
            tool_version=kwds.get("tool_version"),
            tool_uuid=tool_uuid,
            materialization_reason="serialization",
        )
        trans.response.headers["language"] = tool.tool_source.language
        if dynamic_tool := getattr(tool, "dynamic_tool", None):
            if dynamic_tool.value.get("class") == "GalaxyUserTool":
                status, lifted, errors = lift_user_tool_source(dynamic_tool.value)
                trans.response.headers.update(lift_headers(status, errors))
                if status == "invalid":
                    # Return the raw stored value so callers can still inspect /
                    # repair the YAML manually.
                    return dumps(dynamic_tool.value)
                assert isinstance(lifted, UserToolSource)
                return lifted.model_dump_json(
                    by_alias=True,
                    exclude_defaults=True,
                    exclude_unset=True,
                )
        return tool.tool_source.to_string()

    @web.require_admin
    @expose_api
    def error_stack(self, trans: GalaxyWebTransaction, **kwd):
        """
        GET /api/tools/error_stack
        Returns global tool error stack
        """
        return global_tool_errors.error_stack

    @expose_api_anonymous
    def create(self, trans: GalaxyWebTransaction, payload=None, **kwd):
        if payload is None:
            raise exceptions.RequestParameterMissingException("A payload is required for tool execution.")
        """
        POST /api/tools
        Execute tool with a given parameter payload

        :param input_format: input format for the payload. Possible values are
          the default 'legacy' (where inputs nested inside conditionals or
          repeats are identified with e.g. '<conditional_name>|<input_name>') or
          '21.01' (where inputs inside conditionals or repeats are nested
          elements).
        :type input_format: str

        :param __tags: optional list of strings
          Global tags to apply to all tool outputs (datasets and dataset
          collections) in the target history. Example: "__tags": ["#tag1", "#tag2"].
        :type __tags: list[str]
        """
        tool_id = payload.get("tool_id")
        tool_uuid = payload.get("tool_uuid")
        if tool_id is None and tool_uuid is None:
            raise exceptions.RequestParameterInvalidException("Must specify a valid tool_id to use this endpoint.")
        __tags = payload.get("__tags", [])
        if not isinstance(__tags, list) or not all(isinstance(tag, str) for tag in __tags):
            raise exceptions.RequestParameterInvalidException("__tags must be a list of strings.")
        return self.service.create(trans, payload, **kwd)


def _kwd_or_payload(kwd: dict[str, Any]) -> dict[str, Any]:
    if "payload" in kwd:
        payload = kwd.get("payload")
        if not isinstance(payload, dict):
            raise exceptions.RequestParameterInvalidException("Request payload must be a JSON object.")
        kwd = payload
    return kwd


def _parse_options_pagination(value: Any) -> OptionsPaginationT | None:
    """Accept ``options_pagination`` as a dict (POST body) or JSON-encoded string
    (GET query param). Returns ``None`` if not provided. Server-side clamps are
    applied later in ``_normalize_pagination`` so individual entries don't need
    to be validated here.
    """
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = loads(value)
        except ValueError as e:
            raise exceptions.RequestParameterInvalidException(f"options_pagination must be a JSON object: {e}")
    if not isinstance(value, dict):
        raise exceptions.RequestParameterInvalidException("options_pagination must be a JSON object.")
    return value
