import json
import logging
from typing import (
    Any,
)

from sqlalchemy import (
    ColumnElement,
    exists,
    func,
    or_,
    select,
    true,
)

from galaxy.celery.helpers import async_task_summary
from galaxy.celery.tasks import (
    prepare_invocation_download,
    prepare_pdf_download,
    write_invocation_to,
)
from galaxy.exceptions import (
    AdminRequiredException,
    InconsistentDatabase,
    ObjectNotFound,
)
from galaxy.managers.context import (
    ProvidesAppContext,
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.managers.export_tracker import StoreExportTracker
from galaxy.managers.histories import HistoryManager
from galaxy.managers.jobs import (
    fetch_job_states,
    get_job_metrics_for_invocation,
    invocation_job_source_iter,
    summarize_metrics,
)
from galaxy.managers.markdown_util import check_can_convert_to_pdf_or_raise
from galaxy.managers.workflows import WorkflowsManager
from galaxy.model import (
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    HistoryUserShareAssociation,
    WorkflowInvocation,
    WorkflowInvocationStep,
    WorkflowRequestInputParameter,
)
from galaxy.schema import PdfDocumentType
from galaxy.schema.fields import DecodedDatabaseIdField
from galaxy.schema.invocation import (
    CreateInvocationFromStore,
    InvocationSerializationParams,
    InvocationSerializationView,
    InvocationStep,
    ReportInvocationErrorPayload,
    WorkflowInvocationRequestModel,
    WorkflowInvocationResponse,
)
from galaxy.schema.schema import (
    AsyncFile,
    AsyncTaskResultSummary,
    BcoGenerationParametersMixin,
    ExportObjectType,
    InvocationIndexPayload,
    StoreExportPayload,
    WriteStoreToPayload,
)
from galaxy.schema.tasks import (
    GenerateInvocationDownload,
    GeneratePdfDownload,
    WriteInvocationTo,
)
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.short_term_storage import ShortTermStorageAllocator
from galaxy.webapps.galaxy.services.base import (
    ConsumesModelStores,
    ensure_celery_tasks_enabled,
    ensure_synchronous_pdf_allowed,
    model_store_storage_target,
    ServiceBase,
)
from galaxy.work.context import SessionRequestContext

log = logging.getLogger(__name__)


class PrepareStoreDownloadPayload(StoreExportPayload, BcoGenerationParametersMixin):
    pass


class WriteInvocationStoreToPayload(WriteStoreToPayload, BcoGenerationParametersMixin):
    pass


def _accessible_invocation_clause(trans: ProvidesUserContext) -> ColumnElement[bool] | None:
    """SQL form of ``WorkflowsManager.check_security(..., check_accessible=True)`` for invocations.

    Invocation access follows the invocation's history (``security_check``): admins see every
    invocation, other users those in histories they own, importable histories and histories
    shared with them. Anonymous users cannot run workflows, so they only see invocations in
    importable histories. Returns ``None`` when no restriction applies.
    """
    if trans.user_is_admin:
        return None
    history_accessible = [History.importable == true()]
    if trans.user is not None:
        history_accessible.append(History.user_id == trans.user.id)
        history_accessible.append(
            exists().where(
                HistoryUserShareAssociation.history_id == History.id,
                HistoryUserShareAssociation.user_id == trans.user.id,
            )
        )
    return exists().where(History.id == WorkflowInvocation.history_id, or_(*history_accessible))


class InvocationsService(ServiceBase, ConsumesModelStores):
    def __init__(
        self,
        security: IdEncodingHelper,
        histories_manager: HistoryManager,
        workflows_manager: WorkflowsManager,
        short_term_storage_allocator: ShortTermStorageAllocator,
        export_tracker: StoreExportTracker,
    ):
        super().__init__(security=security)
        self._histories_manager = histories_manager
        self._workflows_manager = workflows_manager
        self.short_term_storage_allocator = short_term_storage_allocator
        self._export_tracker = export_tracker

    def index(
        self,
        trans: ProvidesHistoryContext,
        invocation_payload: InvocationIndexPayload,
        serialization_params: InvocationSerializationParams,
    ) -> tuple[list[WorkflowInvocationResponse], int]:
        workflow_id = invocation_payload.workflow_id
        if invocation_payload.instance:
            instance = invocation_payload.instance
            invocation_payload.workflow_id = self._workflows_manager.get_stored_workflow(
                trans, workflow_id, by_stored_id=not instance
            ).id
        if invocation_payload.history_id:
            # access check
            self._histories_manager.get_accessible(
                invocation_payload.history_id, trans.user, current_history=trans.history
            )
        if not trans.user_is_admin:
            # We restrict the query to the current users' invocations
            # Endpoint requires user login, so trans.user.id is never None
            # TODO: user_id should be optional!
            user_id = trans.user.id
            if invocation_payload.user_id and invocation_payload.user_id != user_id:
                raise AdminRequiredException("Only admins can index the invocations of others")
        else:
            # Get all invocations if user is admin (and user_id is None).
            # xref https://github.com/galaxyproject/galaxy/pull/13862#discussion_r865732297
            user_id = invocation_payload.user_id
        invocations, total_matches = self._workflows_manager.build_invocations_query(
            trans,
            stored_workflow_id=invocation_payload.workflow_id,
            history_id=invocation_payload.history_id,
            search=invocation_payload.search,
            job_id=invocation_payload.job_id,
            user_id=user_id,
            include_terminal=invocation_payload.include_terminal,
            limit=invocation_payload.limit,
            offset=invocation_payload.offset,
            sort_by=invocation_payload.sort_by,
            sort_desc=invocation_payload.sort_desc,
            include_nested_invocations=invocation_payload.include_nested_invocations,
            check_ownership=False,
        )
        invocation_dict = self.serialize_workflow_invocations(invocations, serialization_params, trans=trans)
        return invocation_dict, total_matches

    def show(self, trans: ProvidesUserContext, invocation_id, serialization_params):
        wfi = self._workflows_manager.get_invocation(trans, invocation_id, check_ownership=False, check_accessible=True)
        return self.serialize_workflow_invocation(wfi, serialization_params, trans=trans)

    def get_invocation(self, trans: ProvidesUserContext, invocation_id) -> WorkflowInvocation:
        """Get the raw WorkflowInvocation model object."""
        return self._workflows_manager.get_invocation(
            trans, invocation_id, check_ownership=False, check_accessible=True
        )

    def as_request(self, trans: ProvidesUserContext, invocation_id) -> WorkflowInvocationRequestModel:
        wfi = self._workflows_manager.get_invocation(trans, invocation_id, check_ownership=True, check_accessible=True)
        return self.serialize_workflow_invocation_to_request(trans, wfi)

    def cancel(self, trans: ProvidesUserContext, invocation_id, serialization_params):
        wfi = self._workflows_manager.request_invocation_cancellation(trans, invocation_id)
        return self.serialize_workflow_invocation(wfi, serialization_params, trans=trans)

    def show_invocation_report(self, trans: ProvidesUserContext, invocation_id, format="json"):
        if format == "pdf":
            ensure_synchronous_pdf_allowed(
                trans.app.config, "POST /api/invocations/{invocation_id}/report/prepare_pdf_download"
            )
        wfi_report = self._workflows_manager.get_invocation_report(trans, invocation_id, format=format)
        return wfi_report

    def prepare_invocation_report_pdf(
        self, trans: ProvidesUserContext, invocation_id: DecodedDatabaseIdField
    ) -> AsyncFile:
        ensure_celery_tasks_enabled(trans.app.config)
        check_can_convert_to_pdf_or_raise()
        basic_markdown = self._workflows_manager.get_invocation_report(trans, invocation_id, format="basic_markdown")
        short_term_storage_target = self.short_term_storage_allocator.new_target(
            f"report_galaxy_invocation_{trans.security.encode_id(invocation_id)}.pdf",
            "application/pdf",
        )
        request_id = short_term_storage_target.request_id
        pdf_download_request = GeneratePdfDownload(
            basic_markdown=basic_markdown,
            document_type=PdfDocumentType.invocation_report,
            short_term_storage_request_id=request_id,
        )
        result = prepare_pdf_download.delay(request=pdf_download_request, task_user_id=getattr(trans.user, "id", None))
        return AsyncFile(storage_request_id=request_id, task=async_task_summary(result))

    def show_invocation_step(self, trans: ProvidesUserContext, step_id) -> InvocationStep:
        wfi_step = self._workflows_manager.get_invocation_step(
            trans, step_id, check_ownership=False, check_accessible=True
        )
        return self.serialize_workflow_invocation_step(wfi_step)

    def show_invocation_metrics(self, trans: ProvidesHistoryContext, invocation_id: int):
        extended_job_metrics = get_job_metrics_for_invocation(trans.sa_session, invocation_id)
        job_metrics = []
        job_ids = []
        tool_ids = []
        step_indexes = []
        step_labels = []
        for row in extended_job_metrics:
            step_indexes.append(row[0])
            job_ids.append(row[1])
            tool_ids.append(row[2])
            step_labels.append(row[3])
            job_metrics.append(row[4])
        metrics_dict_list = summarize_metrics(trans, job_metrics)
        for tool_id, job_id, step_index, step_label, metrics_dict in zip(
            tool_ids, job_ids, step_indexes, step_labels, metrics_dict_list
        ):
            metrics_dict["tool_id"] = tool_id
            metrics_dict["job_id"] = trans.security.encode_id(job_id)
            metrics_dict["step_index"] = step_index
            metrics_dict["step_label"] = step_label
        return metrics_dict_list

    def update_invocation_step(self, trans: ProvidesHistoryContext, step_id, action) -> InvocationStep:
        wfi_step = self._workflows_manager.update_invocation_step(trans, step_id, action)
        return self.serialize_workflow_invocation_step(wfi_step)

    def show_invocation_step_jobs_summary(self, trans: ProvidesAppContext, invocation_id) -> list[dict[str, Any]]:
        ids = []
        types = []
        for job_source_type, job_source_id, _ in invocation_job_source_iter(trans.sa_session, invocation_id):
            ids.append(job_source_id)
            types.append(job_source_type)
        return fetch_job_states(trans.sa_session, ids, types)

    def show_invocation_jobs_summary(self, trans: ProvidesAppContext, invocation_id) -> dict[str, Any]:
        ids = [invocation_id]
        types = ["WorkflowInvocation"]
        return fetch_job_states(trans.sa_session, ids, types)[0]

    def prepare_store_download(
        self, trans: SessionRequestContext, invocation_id: DecodedDatabaseIdField, payload: PrepareStoreDownloadPayload
    ) -> AsyncFile:
        ensure_celery_tasks_enabled(trans.app.config)
        model_store_format = payload.model_store_format
        workflow_invocation = self._workflows_manager.get_invocation(
            trans, invocation_id, check_ownership=False, check_accessible=True
        )
        if not workflow_invocation:
            raise ObjectNotFound()
        try:
            invocation_name = f"Invocation of {workflow_invocation.workflow.stored_workflow.name} at {workflow_invocation.create_time.isoformat()}"
        except AttributeError:
            invocation_name = f"Invocation of workflow at {workflow_invocation.create_time.isoformat()}"
        short_term_storage_target = model_store_storage_target(
            self.short_term_storage_allocator,
            invocation_name,
            model_store_format,
        )
        export_association = self._export_tracker.create_export_association(
            object_id=workflow_invocation.id, object_type=ExportObjectType.INVOCATION
        )
        request = GenerateInvocationDownload(
            short_term_storage_request_id=short_term_storage_target.request_id,
            user=trans.async_request_user,
            invocation_id=workflow_invocation.id,
            galaxy_url=trans.request.url_path,
            export_association_id=export_association.id,
            **payload.model_dump(),
        )
        result = prepare_invocation_download.delay(request=request, task_user_id=getattr(trans.user, "id", None))
        task_summary = async_task_summary(result)
        export_association.task_uuid = task_summary.id
        trans.sa_session.commit()
        return AsyncFile(storage_request_id=short_term_storage_target.request_id, task=task_summary)

    def write_store(
        self,
        trans: SessionRequestContext,
        invocation_id: DecodedDatabaseIdField,
        payload: WriteInvocationStoreToPayload,
    ) -> AsyncTaskResultSummary:
        ensure_celery_tasks_enabled(trans.app.config)
        workflow_invocation = self._workflows_manager.get_invocation(
            trans, invocation_id, check_ownership=False, check_accessible=True
        )
        if not workflow_invocation:
            raise ObjectNotFound()
        request = WriteInvocationTo(
            galaxy_url=trans.request.url_path,
            user=trans.async_request_user,
            invocation_id=workflow_invocation.id,
            **payload.model_dump(),
        )
        result = write_invocation_to.delay(request=request, task_user_id=getattr(trans.user, "id", None))
        rval = async_task_summary(result)
        return rval

    def report_error(
        self, trans: ProvidesUserContext, invocation_id: DecodedDatabaseIdField, payload: ReportInvocationErrorPayload
    ):
        workflow_invocation = self._workflows_manager.get_invocation(
            trans, invocation_id, check_ownership=False, check_accessible=True
        )
        email = payload.email
        if not email and not trans.anonymous:
            email = trans.user.email
        trans.app.error_reports.default_error_plugin.submit_invocation_report(
            invocation=workflow_invocation,
            user_submission=True,
            user=trans.user,
            email=email,
            message=payload.message,
            trans=trans,
        )

    def serialize_workflow_invocation(
        self,
        invocation: WorkflowInvocation,
        params: InvocationSerializationParams,
        default_view: InvocationSerializationView = InvocationSerializationView.element,
        *,
        trans: ProvidesUserContext,
    ):
        return self.serialize_workflow_invocations([invocation], params, default_view=default_view, trans=trans)[0]

    def serialize_workflow_invocations(
        self,
        invocations,
        params: InvocationSerializationParams,
        default_view: InvocationSerializationView = InvocationSerializationView.collection,
        *,
        trans: ProvidesUserContext,
    ):
        invocations = list(invocations)
        view = params.view or default_view
        lineage = self._invocation_lineage(trans, invocations) if view == InvocationSerializationView.element else {}
        responses = []
        for invocation in invocations:
            as_dict = invocation.to_dict(
                view.value, step_details=params.step_details, legacy_job_state=params.legacy_job_state
            )
            as_dict["messages"] = invocation.messages
            as_dict.update(lineage.get(invocation.id, {}))
            responses.append(WorkflowInvocationResponse(**as_dict))
        return responses

    def _invocation_lineage(
        self, trans: ProvidesUserContext, invocations: list[WorkflowInvocation]
    ) -> dict[int, dict[str, int]]:
        """Resolve accessible source and latest direct-rerun links for a batch of invocations.

        Lineage links are local to this server. Each related invocation's history access is
        checked independently, since reruns can target another history. Uses at most two
        queries per batch, whatever the batch size or the number of reruns of each invocation.
        """
        lineage: dict[int, dict[str, int]] = {invocation.id: {} for invocation in invocations}
        if not lineage:
            return lineage
        accessible = _accessible_invocation_clause(trans)
        source_ids = {i.rerun_of_invocation_id for i in invocations if i.rerun_of_invocation_id is not None}
        if source_ids:
            sources = select(WorkflowInvocation.id).where(WorkflowInvocation.id.in_(source_ids))
            if accessible is not None:
                sources = sources.where(accessible)
            accessible_source_ids = set(trans.sa_session.scalars(sources))
            for invocation in invocations:
                source_id = invocation.rerun_of_invocation_id
                if source_id is not None and source_id in accessible_source_ids:
                    lineage[invocation.id]["rerun_of_invocation_id"] = source_id
        rank = (
            func.row_number()
            .over(
                partition_by=WorkflowInvocation.rerun_of_invocation_id,
                order_by=(WorkflowInvocation.create_time.desc(), WorkflowInvocation.id.desc()),
            )
            .label("rank")
        )
        successors = select(WorkflowInvocation.rerun_of_invocation_id, WorkflowInvocation.id, rank).where(
            WorkflowInvocation.rerun_of_invocation_id.in_(lineage)
        )
        if accessible is not None:
            successors = successors.where(accessible)
        ranked = successors.subquery()
        latest = select(ranked.c.rerun_of_invocation_id, ranked.c.id).where(ranked.c.rank == 1)
        for source_id, successor_id in trans.sa_session.execute(latest):
            lineage[source_id]["latest_rerun_invocation_id"] = successor_id
        return lineage

    def serialize_workflow_invocation_step(
        self,
        invocation_step: WorkflowInvocationStep,
    ):
        return invocation_step.to_dict("element")

    def create_from_store(
        self,
        trans: ProvidesHistoryContext,
        payload: CreateInvocationFromStore,
        serialization_params: InvocationSerializationParams,
    ):
        history = self._histories_manager.get_owned(payload.history_id, trans.user, current_history=trans.history)
        object_tracker = self.create_objects_from_store(
            trans,
            payload,
            history=history,
        )
        return self.serialize_workflow_invocations(
            object_tracker.invocations_by_key.values(), serialization_params, trans=trans
        )

    def serialize_workflow_invocation_to_request(
        self, trans: ProvidesUserContext, invocation: WorkflowInvocation
    ) -> WorkflowInvocationRequestModel:
        history_id = trans.security.encode_id(invocation.history.id)
        workflow_id = trans.security.encode_id(invocation.workflow.id)
        inputs, inputs_by = invocation.recover_inputs()
        export_inputs = {}
        for key, value in inputs.items():
            if isinstance(value, HistoryDatasetAssociation):
                export_inputs[key] = {"src": "hda", "id": trans.security.encode_id(value.id)}
            elif isinstance(value, HistoryDatasetCollectionAssociation):
                export_inputs[key] = {"src": "hdca", "id": trans.security.encode_id(value.id)}
            else:
                export_inputs[key] = value

        param_types = WorkflowRequestInputParameter.types
        steps_by_id = invocation.workflow.steps_by_id

        replacement_dict = {}
        resource_params = {}
        use_cached_job = False
        preferred_object_store_id = None
        preferred_intermediate_object_store_id = None
        preferred_outputs_object_store_id = None
        step_param_map: dict[str, dict] = {}
        for parameter in invocation.input_parameters:
            parameter_type = parameter.type

            if parameter_type == param_types.REPLACEMENT_PARAMETERS:
                replacement_dict[parameter.name] = parameter.value
            elif parameter_type == param_types.META_PARAMETERS:
                # copy_inputs_to_history is being skipped here sort of intentionally,
                # we wouldn't want to include this on re-run.
                if parameter.name == "use_cached_job":
                    use_cached_job = parameter.value == "true"
                if parameter.name == "preferred_object_store_id":
                    preferred_object_store_id = parameter.value
                if parameter.name == "preferred_intermediate_object_store_id":
                    preferred_intermediate_object_store_id = parameter.value
                if parameter.name == "preferred_outputs_object_store_id":
                    preferred_outputs_object_store_id = parameter.value
            elif parameter_type == param_types.RESOURCE_PARAMETERS:
                resource_params[parameter.name] = parameter.value
            elif parameter_type == param_types.STEP_PARAMETERS:
                # TODO: test subworkflows and ensure this works
                step_id: int
                try:
                    step_id = int(parameter.name)
                except TypeError:
                    raise InconsistentDatabase("saved workflow step parameters not in the format expected")
                step_param_map[str(steps_by_id[step_id].order_index)] = json.loads(parameter.value)

        return WorkflowInvocationRequestModel(
            history_id=history_id,
            workflow_id=workflow_id,
            instance=True,  # this is a workflow ID and not a stored workflow ID
            inputs=export_inputs,
            inputs_by=inputs_by,
            replacement_params=None if not replacement_dict else replacement_dict,
            resource_params=None if not resource_params else resource_params,
            use_cached_job=use_cached_job,
            preferred_object_store_id=preferred_object_store_id,
            preferred_intermediate_object_store_id=preferred_intermediate_object_store_id,
            preferred_outputs_object_store_id=preferred_outputs_object_store_id,
            parameters_normalized=True,
            parameters=None if not step_param_map else step_param_map,
        )
