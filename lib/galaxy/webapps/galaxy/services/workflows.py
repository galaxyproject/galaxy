import logging
from functools import partial
from typing import (
    Any,
)

from pydantic import UUID4

from galaxy import (
    exceptions,
    web,
)
from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.managers.context import (
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.managers.jobs import JobManager
from galaxy.managers.markdown_parse import is_quotable_argument_value
from galaxy.managers.pages import PageManager
from galaxy.managers.workflow_extraction_naming import normalize_label
from galaxy.managers.workflow_extraction_report import reconcile_and_build_report
from galaxy.managers.workflows import (
    RefactorRequest,
    RefactorResponse,
    WorkflowContentsManager,
    WorkflowSerializer,
    WorkflowsManager,
)
from galaxy.model import (
    ImplicitCollectionJobs,
    LandingRequestToWorkflowInvocationAssociation,
    Page,
    StoredWorkflow,
    User,
    Workflow,
    WorkflowInvocation,
    WorkflowLandingRequest,
)
from galaxy.model.item_attrs import get_item_annotation_str
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.invocation import WorkflowInvocationResponse
from galaxy.schema.schema import (
    CuratedWorkflow,
    CuratedWorkflowCollection,
    CuratedWorkflowsIndexResponse,
    CuratedWorkflowSourceEnum,
    CuratedWorkflowsQueryPayload,
    InvocationsStateCounts,
    WorkflowIndexPayload,
)
from galaxy.schema.workflows import (
    InvokeWorkflowPayload,
    StoredWorkflowDetailed,
    SubworkflowVersionsResponse,
    WorkflowExtractionByIdsPayload,
    WorkflowExtractionPayload,
    WorkflowExtractionResult,
)
from galaxy.tool_util.toolbox.base import (
    AbstractToolBox,
    ToolLike,
)
from galaxy.tools import get_safe_version_tool
from galaxy.util.sanitize_html import sanitize_html
from galaxy.util.tool_shed.tool_shed_registry import Registry
from galaxy.util.tool_version import remove_version_from_guid
from galaxy.webapps.galaxy.services.base import ServiceBase
from galaxy.webapps.galaxy.services.notifications import NotificationService
from galaxy.webapps.galaxy.services.sharable import ShareableService
from galaxy.workflow import curated
from galaxy.workflow.completion_hooks import WorkflowCompletionHookRegistry
from galaxy.workflow.extract import (
    collect_output_label_targets,
    extract_workflow,
    extract_workflow_by_ids,
    ExtractionLabelIndex,
    normalize_output_label_key,
)
from galaxy.workflow.run import queue_invoke
from galaxy.workflow.run_request import build_workflow_run_configs
from galaxy.workflow.scheduling_manager import WorkflowSchedulingManager

log = logging.getLogger(__name__)

PREPARING_MESSAGE = (
    "Galaxy is fetching the curated workflow catalog. This takes a few seconds the first time -- reload to see it."
)
UNAVAILABLE_MESSAGE = "Galaxy could not reach the curated workflow catalog at iwc.galaxyproject.org."
CATALOG_MESSAGES = {
    CuratedWorkflowSourceEnum.preparing: PREPARING_MESSAGE,
    CuratedWorkflowSourceEnum.unavailable: UNAVAILABLE_MESSAGE,
}


def _to_extraction_result(
    stored_workflow: StoredWorkflow, report_warnings: list[str] | None = None
) -> WorkflowExtractionResult:
    return WorkflowExtractionResult.model_validate({"id": stored_workflow.id, "report_warnings": report_warnings or []})


def _build_report_config(
    trans: ProvidesHistoryContext, page: Page, title: str, index: ExtractionLabelIndex
) -> tuple[dict[str, Any], list[str]]:
    """Turn a notebook page into the extracted workflow's ``reports_config``.

    Runs while the extracted steps are still uncommitted. Reconcile mutates them
    (assigning labels, exposing outputs the user did not star) and the rewrite can
    fail, so both land in the single transaction that creates the workflow rather
    than leaving a report-less workflow behind on error.
    """
    markdown, warnings = reconcile_and_build_report(trans, page, index)
    return {"markdown": markdown, "title": title}, warnings


def _reject_unquotable(value: str, described_as: str) -> None:
    """Reject a label that cannot be expressed as a workflow report directive argument.

    Labels are emitted into report directives as double-quoted arguments and the
    directive grammar has no escape syntax, so a quote or line break in one has no
    representable form. Rejected up front, where the user can still correct it.
    """
    if not is_quotable_argument_value(value):
        raise exceptions.RequestParameterInvalidException(
            f"{described_as} must not contain double quotes or line breaks: {value!r}"
        )


def _sanitize_output_label(label: str) -> str:
    _reject_unquotable(label, "output labels")
    sanitized = normalize_label(label)
    if not sanitized:
        raise exceptions.RequestParameterInvalidException("output_labels contains an empty label")
    return sanitized


def _validate_extraction_labels(
    dataset_names: list[str] | None,
    dataset_collection_names: list[str] | None,
    step_labels: list[str] | None = None,
) -> None:
    """Validate user-supplied workflow input names and tool step labels.

    Input dataset/collection names and tool step labels share one namespace
    (the single ``step_labels`` set in ``extract_steps_by_ids``), so uniqueness
    is checked across the combined list. Only inspects values that were actually
    supplied — the no-names default path (the ``"Input Dataset"`` constants) and
    unlabeled steps are untouched. Values are kept raw: limits are enforced by
    rejection, never truncation (no whitespace collapse — unlike output labels).
    """
    seen: set[str] = set()
    for name in (dataset_names or []) + (dataset_collection_names or []):
        if not name.strip():
            raise exceptions.RequestParameterInvalidException("workflow input names must not be empty")
        _reject_unquotable(name, "workflow input names")
        if len(name) > 255:
            raise exceptions.RequestParameterInvalidException(f"workflow input name exceeds 255 characters: {name!r}")
        if name in seen:
            raise exceptions.RequestParameterInvalidException(f"workflow input names must be unique: {name!r}")
        seen.add(name)
    for label in step_labels or []:
        if not label.strip():
            raise exceptions.RequestParameterInvalidException("workflow step labels must not be empty")
        _reject_unquotable(label, "workflow step labels")
        if len(label) > 255:
            raise exceptions.RequestParameterInvalidException(f"workflow step label exceeds 255 characters: {label!r}")
        if label in seen:
            raise exceptions.RequestParameterInvalidException(
                f"workflow step label collides with another input name or step label: {label!r}"
            )
        seen.add(label)


def _describe_tool_references(tools: list[dict[str, Any]], require_exact_tool_versions: bool) -> str:
    # Versions only distinguish references in exact mode; list each description once.
    if require_exact_tool_versions:
        descriptions = [f"{tool['tool_id']} (version {tool['tool_version']})" for tool in tools]
    else:
        descriptions = [tool["tool_id"] for tool in tools]
    return ", ".join(dict.fromkeys(descriptions))


def _describe_missing_tools(
    toolbox: AbstractToolBox, tools: list[dict[str, Any]], require_exact_tool_versions: bool, user: User | None
) -> str:
    """Like ``_describe_tool_references``, but an exact-version description also names
    the versions installed under that id, so a version mismatch isn't mistaken for a
    tool that isn't installed at all."""
    if not require_exact_tool_versions:
        return _describe_tool_references(tools, require_exact_tool_versions)
    descriptions = []
    for tool in tools:
        named_version = _version_named_by_tool_id(toolbox, tool)
        if named_version:
            note = f", but the tool id names version {named_version}"
        else:
            installed = _installed_tool_versions(toolbox, tool, user)
            note = f", installed: {', '.join(installed)}" if installed else ""
        descriptions.append(f"{tool['tool_id']} (version {tool['tool_version']}{note})")
    return ", ".join(dict.fromkeys(descriptions))


def _version_named_by_tool_id(toolbox: AbstractToolBox, tool_reference: dict[str, Any]) -> str | None:
    """The version a versioned Tool Shed guid names, when the step asks for another
    installed version of the same tool, e.g. ``…/compose_text_param/0.1.1`` with
    ``tool_version: 0.1.0``."""
    tool_id = tool_reference["tool_id"]
    tool_version = tool_reference["tool_version"]
    if not tool_id or not tool_version or tool_reference["tool_uuid"]:
        return None
    named_tool = toolbox.get_tool(tool_id, exact=True)
    if named_tool is None or not named_tool.id or str(named_tool.version) == str(tool_version):
        return None
    versionless_id = remove_version_from_guid(named_tool.id)
    if versionless_id and toolbox.get_tool_at_version(versionless_id, tool_version):
        return str(named_tool.version)
    return None


def _installed_tool_versions(toolbox: AbstractToolBox, tool_reference: dict[str, Any], user: User | None) -> list[str]:
    """Versions installed under the referenced id (or its lineage) that ``user`` may access, oldest first."""
    if not tool_reference["tool_id"] or tool_reference["tool_uuid"]:
        return []
    tools = toolbox.get_tool(tool_reference["tool_id"], get_all_versions=True) or []
    return list(
        dict.fromkeys(
            str(tool.version)
            for tool in tools
            if tool.version and tool.allow_user_access(user, attempting_access=False)
        )
    )


def _workflow_safe_update(toolbox: AbstractToolBox, tool_id: str, tool_version: str) -> ToolLike | None:
    """The installed workflow-safe update of ``tool_id`` at ``tool_version``, the one ``ToolModule`` runs."""
    tool_like = toolbox.get_tool(tool_id, exact=True)
    if tool_like is None:
        return None
    return get_safe_version_tool(toolbox, toolbox.materialize_tool(tool_like, reason="validation"), tool_version)


def _find_workflow_tool(
    toolbox: AbstractToolBox, tool_reference: dict[str, Any], require_exact_tool_versions: bool, user: User | None
) -> ToolLike | None:
    tool_id = tool_reference["tool_id"]
    tool_version = tool_reference["tool_version"]
    tool_uuid = tool_reference["tool_uuid"]
    if require_exact_tool_versions and tool_version and not tool_uuid:
        return toolbox.get_tool_at_version(tool_id, tool_version) or _workflow_safe_update(
            toolbox, tool_id, tool_version
        )
    # Availability comes from has_tool: for exact requests the cached
    # toolbox's get_tool can resolve a different version of the tool.
    if toolbox.has_tool(
        tool_id, tool_version=tool_version, tool_uuid=tool_uuid, exact=require_exact_tool_versions, user=user
    ):
        return toolbox.get_tool(
            tool_id, tool_version=tool_version, tool_uuid=tool_uuid, exact=require_exact_tool_versions, user=user
        )
    return None


class WorkflowsService(ServiceBase):
    def __init__(
        self,
        workflows_manager: WorkflowsManager,
        workflow_contents_manager: WorkflowContentsManager,
        serializer: WorkflowSerializer,
        tool_shed_registry: Registry,
        notification_service: NotificationService,
        job_manager: JobManager,
        page_manager: PageManager,
        workflow_scheduling_manager: WorkflowSchedulingManager,
        config: GalaxyAppConfiguration,
        completion_hook_registry: WorkflowCompletionHookRegistry,
    ):
        self._workflows_manager = workflows_manager
        self._completion_hook_registry = completion_hook_registry
        self._workflow_scheduling_manager = workflow_scheduling_manager
        self._workflow_contents_manager = workflow_contents_manager
        self._serializer = serializer
        self.shareable_service = ShareableService(workflows_manager, serializer, notification_service)
        self._tool_shed_registry = tool_shed_registry
        self._job_manager = job_manager
        self._page_manager = page_manager
        self._config = config

    def index(
        self,
        trans: ProvidesUserContext,
        payload: WorkflowIndexPayload,
        include_total_count: bool = False,
    ) -> tuple[list[dict[str, Any]], int | None]:
        user = trans.user
        missing_tools = payload.missing_tools
        query, total_matches = self._workflows_manager.index_query(trans, payload, include_total_count)
        rval = []
        for wf in query.all():
            item = wf.to_dict(
                value_mapper={"id": trans.security.encode_id, "latest_workflow_id": trans.security.encode_id}
            )
            encoded_id = trans.security.encode_id(wf.id)
            item["annotations"] = [x.annotation for x in wf.annotations]
            item["url"] = web.url_for("workflow", id=encoded_id)
            item["owner"] = wf.user.username
            item["source_metadata"] = wf.latest_workflow.source_metadata
            if not payload.skip_step_counts:
                item["number_of_steps"] = wf.latest_workflow.step_count
            item["show_in_tool_panel"] = False
            if user is not None:
                item["show_in_tool_panel"] = wf.show_in_tool_panel(user_id=user.id)
            rval.append(item)
        if missing_tools:
            workflows_missing_tools = []
            workflows = []
            workflows_by_toolshed = {}
            for value in rval:
                stored_workflow = self._workflows_manager.get_stored_workflow(trans, value["id"], by_stored_id=True)
                tools = self._workflow_contents_manager.get_all_tools(stored_workflow.latest_workflow)
                missing_tool_ids = [
                    tool["tool_id"] for tool in tools if trans.app.toolbox.is_missing_shed_tool(tool["tool_id"])
                ]
                if len(missing_tool_ids) > 0:
                    value["missing_tools"] = missing_tool_ids
                    workflows_missing_tools.append(value)
            for workflow in workflows_missing_tools:
                for tool_id in workflow["missing_tools"]:
                    toolshed, _, owner, name, tool, version = tool_id.split("/")
                    shed_url = self.__get_full_shed_url(toolshed)
                    repo_identifier = "/".join((toolshed, owner, name))
                    if repo_identifier not in workflows_by_toolshed:
                        workflows_by_toolshed[repo_identifier] = dict(
                            shed=shed_url.rstrip("/"),
                            repository=name,
                            owner=owner,
                            tools=[tool_id],
                            workflows=[workflow["name"]],
                        )
                    else:
                        if tool_id not in workflows_by_toolshed[repo_identifier]["tools"]:
                            workflows_by_toolshed[repo_identifier]["tools"].append(tool_id)
                        if workflow["name"] not in workflows_by_toolshed[repo_identifier]["workflows"]:
                            workflows_by_toolshed[repo_identifier]["workflows"].append(workflow["name"])
            for repo_tag in workflows_by_toolshed:
                workflows.append(workflows_by_toolshed[repo_tag])
            return workflows, total_matches
        return rval, total_matches

    def index_curated(
        self,
        trans: ProvidesUserContext,
        payload: CuratedWorkflowsQueryPayload,
    ) -> CuratedWorkflowsIndexResponse:
        """List the curated workflow catalog for this Galaxy.

        Never performs network I/O: in IWC mode the catalog is read from a
        projection on disk that the celery beat task (or a cooldown-guarded
        background thread) writes.
        """
        config = self._config
        mode = config.curated_workflows_source
        if mode == "off":
            raise ConfigDoesNotAllowException("The curated workflows catalog is not enabled on this Galaxy instance.")

        if mode == "local":
            rows, total = self._workflows_manager.curated_index_query(trans, payload, config.curated_workflow_owners)
            return CuratedWorkflowsIndexResponse(
                source=CuratedWorkflowSourceEnum.local,
                total_matches=total,
                workflows=[self._local_to_curated(trans, wf) for wf in rows],
            )

        page = curated.list_catalog(
            config.curated_workflows_path,
            search=payload.search,
            sort_by=payload.sort_by,
            sort_desc=payload.sort_desc,
            offset=payload.offset,
            limit=payload.limit,
            max_age_seconds=config.iwc_manifest_refresh_interval,
            toolbox=trans.app.toolbox_or_none,
            is_admin=trans.user_is_admin,
        )
        source = CuratedWorkflowSourceEnum(page.source)
        imports: dict[str, tuple[int, str | None]] = {}
        if trans.user is not None:
            # Lets the card offer the user's copy, or a newer release, instead of another import.
            page_trs_tool_ids = [trs_id for entry in page.entries if (trs_id := curated.entry_trs_tool_id(entry))]
            imports = curated.find_imports(
                page.entries, self._workflows_manager.trs_imports(trans.sa_session, trans.user.id, page_trs_tool_ids)
            )
        return CuratedWorkflowsIndexResponse(
            source=source,
            total_matches=page.total_matches,
            workflows=[
                self._catalog_to_curated(trans, entry, imports.get(entry.get("id") or "")) for entry in page.entries
            ],
            message=CATALOG_MESSAGES.get(source),
            collections=[CuratedWorkflowCollection(name=name, count=count) for name, count in page.collections],
        )

    def _catalog_to_curated(
        self, trans: ProvidesUserContext, entry: dict[str, Any], imported: tuple[int, str | None] | None
    ) -> CuratedWorkflow:
        workflow = CuratedWorkflow(**entry)
        if imported is not None:
            workflow.imported_workflow_id = trans.security.encode_id(imported[0])
            workflow.imported_version = imported[1]
        return workflow

    def _local_to_curated(self, trans: ProvidesUserContext, wf: StoredWorkflow) -> CuratedWorkflow:
        encoded = trans.security.encode_id(wf.id)
        source_metadata = wf.latest_workflow.source_metadata or {}
        # Owner-scoped on both counts. ``annotations`` and ``tags`` collect
        # associations from more than just the owner -- an admin, or a legacy row
        # -- so on an anonymous endpoint the plain relationships risk publishing
        # someone else's notes as if they described the workflow.
        owner_annotation = get_item_annotation_str(trans.sa_session, wf.user, wf)
        return CuratedWorkflow(
            id=encoded,
            name=wf.name,
            # Sanitized on output too: the client renders this through v-html on
            # an anonymous endpoint, so don't rely on write-time sanitization alone.
            description=sanitize_html(owner_annotation or ""),
            tags=trans.tag_handler.get_tags_list(wf.owner_tags),
            collections=[],
            number_of_steps=wf.latest_workflow.step_count,
            update_time=wf.update_time,
            owner=wf.user.username,
            stored_workflow_id=encoded,
            trs_url=source_metadata.get("trs_url"),
        )

    def invoke_workflow(
        self,
        trans: ProvidesHistoryContext,
        workflow_id,
        payload: InvokeWorkflowPayload,
    ) -> WorkflowInvocationResponse | list[WorkflowInvocationResponse]:
        if trans.anonymous:
            raise exceptions.AuthenticationRequired("You need to be logged in to run workflows.")
        trans.check_user_activation()
        # Get workflow + accessibility check.
        by_stored_id = not payload.instance
        stored_workflow = self._workflows_manager.get_stored_accessible_workflow(trans, workflow_id, by_stored_id)
        version = payload.version
        if version is None and payload.instance:
            workflow = stored_workflow.get_internal_version_by_id(workflow_id)
        else:
            workflow = stored_workflow.get_internal_version(version)
        workflow_scheduler_id = payload.scheduler
        if workflow_scheduler_id and workflow_scheduler_id not in self._workflow_scheduling_manager.workflow_schedulers:
            raise exceptions.RequestParameterInvalidException(
                f"Unknown workflow scheduler '{workflow_scheduler_id}' specified."
            )
        self._workflows_manager.ensure_owns_user_defined_tools(trans.user, workflow)
        self._check_workflow_tools(trans, workflow, bool(payload.require_exact_tool_versions))
        self._check_on_complete(payload.on_complete)
        rerun_of_invocation = None
        if payload.rerun_of_invocation_id is not None:
            rerun_of_invocation = self._workflows_manager.get_invocation(
                trans,
                trans.security.decode_id(payload.rerun_of_invocation_id),
                check_ownership=False,
                check_accessible=True,
            )
            if rerun_of_invocation.workflow.top_level_stored_workflow.id != stored_workflow.id:
                raise exceptions.RequestParameterInvalidException(
                    "A rerun must run the same workflow as the invocation it reruns."
                )
        run_configs = build_workflow_run_configs(
            trans, workflow, payload.model_dump(exclude_unset=True), rerun_of_invocation=rerun_of_invocation
        )
        is_batch = payload.batch
        if not is_batch and len(run_configs) != 1:
            raise exceptions.RequestParameterInvalidException("Must specify 'batch' to use batch parameters.")

        invocations = []
        for run_config in run_configs:
            # TODO: workflow scheduler hints
            work_request_params = dict(scheduler=workflow_scheduler_id)
            workflow_invocation = queue_invoke(
                trans=trans,
                workflow=workflow,
                workflow_run_config=run_config,
                workflow_scheduling_manager=self._workflow_scheduling_manager,
                request_params=work_request_params,
                flush=False,
            )
            invocations.append(workflow_invocation)

        # Create landing request association if provided
        if payload.landing_uuid:
            self._create_landing_request_association(trans, payload.landing_uuid, invocations)

        trans.sa_session.commit()
        encoded_invocations = [WorkflowInvocationResponse(**invocation.to_dict()) for invocation in invocations]
        if is_batch:
            return encoded_invocations
        else:
            return encoded_invocations[0]

    def extract_from_history(
        self,
        trans: ProvidesHistoryContext,
        history,
        payload: WorkflowExtractionPayload,
    ) -> WorkflowExtractionResult:
        if trans.user is None:
            raise exceptions.AuthenticationRequired("Workflow extraction requires an authenticated user.")
        _validate_extraction_labels(payload.dataset_names, payload.dataset_collection_names)
        stored_workflow = extract_workflow(
            trans,
            user=trans.user,
            history=history,
            job_ids=payload.job_ids,
            dataset_ids=payload.dataset_hids,
            dataset_collection_ids=payload.dataset_collection_hids,
            workflow_name=payload.workflow_name,
            dataset_names=payload.dataset_names,
            dataset_collection_names=payload.dataset_collection_names,
        )
        return _to_extraction_result(stored_workflow)

    def extract_by_ids(
        self,
        trans: ProvidesHistoryContext,
        payload: WorkflowExtractionByIdsPayload,
    ) -> WorkflowExtractionResult:
        if trans.user is None:
            raise exceptions.AuthenticationRequired("Workflow extraction requires an authenticated user.")
        self._validate_extract_by_ids_payload(trans, payload)
        build_report = None
        if payload.from_page_id is not None:
            page, _ = self._page_manager.get_accessible_notebook(trans, payload.from_page_id)
            build_report = partial(_build_report_config, trans, page, payload.workflow_name)
        stored_workflow, report_warnings = extract_workflow_by_ids(
            trans,
            user=trans.user,
            workflow_name=payload.workflow_name,
            job_manager=self._job_manager,
            job_ids=payload.job_ids,
            implicit_collection_jobs_ids=payload.implicit_collection_jobs_ids,
            hda_ids=payload.hda_ids,
            hdca_ids=payload.hdca_ids,
            dataset_names=payload.dataset_names,
            dataset_collection_names=payload.dataset_collection_names,
            output_labels=payload.output_labels,
            step_labels=payload.step_labels,
            build_report=build_report,
        )
        return _to_extraction_result(stored_workflow, report_warnings)

    def _validate_extract_by_ids_payload(
        self,
        trans: ProvidesHistoryContext,
        payload: WorkflowExtractionByIdsPayload,
    ) -> None:
        """Cross-payload checks that need DB access. Pydantic handles per-field
        shape; this enforces semantic rules across job_ids /
        implicit_collection_jobs_ids that depend on the loaded Job / ICJ rows
        so extract_workflow_by_ids can trust its input.
        """
        for field in ("job_ids", "implicit_collection_jobs_ids", "hda_ids", "hdca_ids"):
            ids = getattr(payload, field)
            if len(set(ids)) != len(ids):
                raise exceptions.RequestParameterInvalidException(f"{field} contains duplicates")

        for job_id in payload.job_ids:
            job = self._job_manager.get_accessible_job(trans, job_id)
            icj_assoc = job.implicit_collection_jobs_association
            if icj_assoc is not None:
                raise exceptions.RequestParameterInvalidException(
                    f"job_ids[{job_id}] is part of implicit collection jobs "
                    f"{icj_assoc.implicit_collection_jobs_id} - pass via "
                    "implicit_collection_jobs_ids instead."
                )

        sa_session = trans.sa_session
        dataset_collection_manager = trans.app.dataset_collection_manager
        for icj_id in payload.implicit_collection_jobs_ids:
            icj = sa_session.get(ImplicitCollectionJobs, icj_id)
            if icj is None:
                raise exceptions.ObjectNotFound(f"ImplicitCollectionJobs {icj_id} not found")
            if icj.populated_state != ImplicitCollectionJobs.populated_states.OK:
                raise exceptions.RequestParameterInvalidException(
                    f"ImplicitCollectionJobs {icj_id} is in populated_state "
                    f"{icj.populated_state!r}; only 'ok' is extractable"
                )
            output_hdcas = icj.output_dataset_collection_instances
            if not output_hdcas:
                raise exceptions.RequestParameterInvalidException(
                    f"ImplicitCollectionJobs {icj_id} has no output collections to extract"
                )
            for hdca in output_hdcas:
                dataset_collection_manager.get_dataset_collection_instance(trans, "history", hdca.id)

        selected_job_ids = set(payload.job_ids)
        selected_icj_ids = set(payload.implicit_collection_jobs_ids)
        seen_step_keys: set[tuple[str, int]] = set()
        step_label_strings: list[str] = []
        for step_label in payload.step_labels:
            step_key = (step_label.src, step_label.id)
            if step_key in seen_step_keys:
                raise exceptions.RequestParameterInvalidException(
                    f"step_labels contains duplicate {step_label.src} id {step_label.id}"
                )
            seen_step_keys.add(step_key)
            selected = selected_job_ids if step_label.src == "job" else selected_icj_ids
            if step_label.id not in selected:
                raise exceptions.RequestParameterInvalidException(
                    f"step_labels includes {step_label.src} id {step_label.id} "
                    "that is not a selected extraction step"
                )
            step_label_strings.append(step_label.label)

        _validate_extraction_labels(payload.dataset_names, payload.dataset_collection_names, step_label_strings)

        output_targets = collect_output_label_targets(
            trans,
            job_manager=self._job_manager,
            job_ids=payload.job_ids,
            implicit_collection_jobs_ids=payload.implicit_collection_jobs_ids,
        )
        seen_output_ids = set()
        seen_resolved_outputs = set()
        seen_labels = set()
        for output_label in payload.output_labels:
            sanitized_label = _sanitize_output_label(output_label.label)
            output_label.label = sanitized_label
            output_key = normalize_output_label_key(trans, output_label.src, output_label.id)
            output_label.id = output_key[1]
            if output_key in seen_output_ids:
                raise exceptions.RequestParameterInvalidException(
                    f"output_labels contains duplicate {output_label.src} id {output_label.id}"
                )
            seen_output_ids.add(output_key)

            output_target = output_targets.get(output_key)
            if output_target is None:
                raise exceptions.RequestParameterInvalidException(
                    f"output_labels includes {output_label.src} id {output_label.id} "
                    "that is not produced by a selected extraction step"
                )
            if output_target.step_key in seen_resolved_outputs:
                raise exceptions.RequestParameterInvalidException(
                    f"output_labels contains multiple labels for output {output_target.output_name!r}"
                )
            seen_resolved_outputs.add(output_target.step_key)

            if sanitized_label in seen_labels:
                raise exceptions.RequestParameterInvalidException(
                    f"output_labels contains duplicate workflow output label {sanitized_label!r}"
                )
            seen_labels.add(sanitized_label)

    def delete(self, trans: ProvidesUserContext, workflow_id):
        workflow_to_delete = self._workflows_manager.get_stored_owned_workflow(trans, workflow_id)
        self._workflows_manager.delete(workflow_to_delete)

    def undelete(self, trans: ProvidesUserContext, workflow_id):
        workflow_to_undelete = self._workflows_manager.get_stored_owned_workflow(trans, workflow_id)
        self._workflows_manager.undelete(workflow_to_undelete)

    def get_versions(self, trans: ProvidesUserContext, workflow_id, instance: bool):
        stored_workflow: StoredWorkflow = self._workflows_manager.get_stored_accessible_workflow(
            trans, workflow_id, by_stored_id=not instance
        )
        return [
            {"version": i, "update_time": w.update_time.isoformat(), "steps": len(w.steps)}
            for i, w in enumerate(reversed(stored_workflow.workflows))
        ]

    def subworkflow_versions(
        self, trans: ProvidesHistoryContext, workflow_id: DecodedDatabaseIdField, instance: bool
    ) -> SubworkflowVersionsResponse:
        stored_workflow = self._workflows_manager.get_stored_owned_workflow(
            trans, workflow_id, by_stored_id=not instance
        )
        workflow = (
            stored_workflow.get_internal_version_by_id(workflow_id) if instance else stored_workflow.latest_workflow
        )
        return self._workflow_contents_manager.subworkflow_versions(stored_workflow, workflow)

    def invocation_counts(self, trans: ProvidesUserContext, workflow_id, instance: bool) -> InvocationsStateCounts:
        stored_workflow: StoredWorkflow = self._workflows_manager.get_stored_accessible_workflow(
            trans, workflow_id, by_stored_id=not instance
        )
        return stored_workflow.invocation_counts()

    def get_workflow_menu(self, trans: ProvidesUserContext, payload):
        ids_in_menu = [x.stored_workflow_id for x in trans.user.stored_workflow_menu_entries]
        workflows = self._get_workflows_list(
            trans,
            payload,
        )
        return {"ids_in_menu": ids_in_menu, "workflows": workflows}

    def refactor(
        self,
        trans: ProvidesHistoryContext,
        workflow_id: DecodedDatabaseIdField,
        payload: RefactorRequest,
        instance: bool,
    ) -> RefactorResponse:
        stored_workflow = self._workflows_manager.get_stored_owned_workflow(
            trans, workflow_id, by_stored_id=not instance
        )
        return self._workflow_contents_manager.refactor(trans, stored_workflow, payload)

    def show_workflow(
        self, trans: ProvidesHistoryContext, workflow_id, instance, legacy, version
    ) -> StoredWorkflowDetailed:
        stored_workflow = self._workflows_manager.get_stored_accessible_workflow(
            trans, workflow_id, by_stored_id=not instance
        )
        if legacy:
            style = "legacy"
        else:
            style = "instance"
        if version is None and instance:
            # A Workflow instance may not be the latest workflow version attached to StoredWorkflow.
            # This figures out the correct version so that we return the correct Workflow and version.
            for i, workflow in enumerate(reversed(stored_workflow.workflows)):
                if workflow.id == workflow_id:
                    version = i
                    break
        detailed_workflow = StoredWorkflowDetailed(
            **self._workflow_contents_manager.workflow_to_dict(trans, stored_workflow, style=style, version=version)
        )
        return detailed_workflow

    def _get_workflows_list(
        self,
        trans: ProvidesUserContext,
        payload,
    ):
        workflows, _ = self.index(trans, payload)
        return workflows

    def __get_full_shed_url(self, url):
        for shed_url in self._tool_shed_registry.tool_sheds.values():
            if url in shed_url:
                return shed_url
        return None

    def _check_workflow_tools(
        self, trans: ProvidesHistoryContext, workflow: Workflow, require_exact_tool_versions: bool
    ) -> None:
        tools = self._workflow_contents_manager.get_all_tools(workflow)
        missing_tools = []
        incompatible_tools = []
        toolbox = trans.app.toolbox
        for tool_reference in tools:
            tool = _find_workflow_tool(toolbox, tool_reference, require_exact_tool_versions, trans.user)
            if tool is None:
                missing_tools.append(tool_reference)
                continue
            if not tool.is_workflow_compatible:
                incompatible_tools.append(tool_reference)
        if missing_tools:
            raise exceptions.MessageException(
                "Workflow was not invoked; the following required tools are not installed: "
                + _describe_missing_tools(toolbox, missing_tools, require_exact_tool_versions, trans.user)
            )
        if incompatible_tools:
            raise exceptions.MessageException(
                "Workflow was not invoked; the following tools are not workflow-compatible: "
                + _describe_tool_references(incompatible_tools, require_exact_tool_versions)
            )

    def _check_on_complete(self, on_complete: list[dict[str, Any]] | None) -> None:
        available_actions = self._completion_hook_registry.get_available_hooks()
        requested_actions: set[str] = set()
        for action in on_complete or []:
            for action_name in action:
                if action_name in requested_actions:
                    raise exceptions.RequestParameterInvalidException(
                        f"on_complete action '{action_name}' is requested more than once"
                    )
                requested_actions.add(action_name)
                if action_name not in available_actions:
                    raise exceptions.RequestParameterInvalidException(
                        f"Unknown on_complete action '{action_name}', available actions are: {', '.join(available_actions)}"
                    )
                hook = self._completion_hook_registry.get_hook(action_name)
                assert hook is not None  # The action name was checked against the registry above.
                hook.validate_config(action[action_name])

    def _create_landing_request_association(
        self, trans: ProvidesUserContext, landing_uuid: UUID4 | None, invocations: list[WorkflowInvocation]
    ):
        """Create association between landing request and workflow invocations."""
        # Look up the workflow landing request by UUID
        workflow_landing_request = (
            trans.sa_session.query(WorkflowLandingRequest).where(WorkflowLandingRequest.uuid == landing_uuid).first()
        )

        if not workflow_landing_request:
            raise exceptions.ObjectNotFound(f"WorkflowLandingRequest with UUID {landing_uuid} not found")

        # Create associations for each invocation
        for invocation in invocations:
            association = LandingRequestToWorkflowInvocationAssociation(
                landing_request=workflow_landing_request, workflow_invocation=invocation
            )
            trans.sa_session.add(association)
