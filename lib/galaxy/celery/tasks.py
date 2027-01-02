import datetime
import json
from collections.abc import Callable
from concurrent.futures import TimeoutError
from functools import lru_cache
from pathlib import Path
from typing import (
    Any,
)
from urllib.parse import urlparse

from celery import current_task
from sqlalchemy import (
    and_,
    create_engine,
    delete,
    exists,
    false,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.orm import Session

from galaxy import model
from galaxy.celery import (
    celery_app,
    galaxy_task,
)
from galaxy.config import GalaxyAppConfiguration
from galaxy.datatypes import sniff
from galaxy.datatypes.registry import Registry as DatatypesRegistry
from galaxy.exceptions import ObjectNotFound
from galaxy.gtn import GTNSearchDB
from galaxy.job_execution.setup import JobWorkingDirectory
from galaxy.jobs import MinimalJobWrapper
from galaxy.managers.collections import DatasetCollectionManager
from galaxy.managers.dataset_storage_operations import DatasetStorageOperationManager
from galaxy.managers.datasets import (
    DatasetAssociationManager,
    DatasetManager,
)
from galaxy.managers.hdas import HDAManager
from galaxy.managers.jobs import JobSubmitter
from galaxy.managers.lddas import LDDAManager
from galaxy.managers.markdown_util import generate_branded_pdf
from galaxy.managers.model_stores import ModelStoreManager
from galaxy.managers.notification import NotificationManager
from galaxy.managers.oauth_device import OAuthDeviceManager
from galaxy.managers.queue_metrics import emit_queue_metrics
from galaxy.managers.tool_data import ToolDataImportManager
from galaxy.managers.workflow_completion import (
    completion_hook_retry_delay,
    MAX_COMPLETION_HOOK_RETRIES,
    WorkflowCompletionManager,
)
from galaxy.metadata.set_metadata import set_metadata_portable
from galaxy.model import (
    DatasetStorageOperationRun,
    DatasetStorageOperationSnapshot,
    Job,
    User,
)
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.objectstore import BaseObjectStore
from galaxy.objectstore.caching import check_caches
from galaxy.queue_worker import GalaxyQueueWorker
from galaxy.schema.notifications import NotificationCreateRequest
from galaxy.schema.storage_operations import StorageOperationRunState
from galaxy.schema.tasks import (
    ComputeDatasetHashTaskRequest,
    GenerateHistoryContentDownload,
    GenerateHistoryDownload,
    GenerateInvocationDownload,
    GeneratePdfDownload,
    ImportModelStoreTaskRequest,
    MaterializeDatasetInstanceTaskRequest,
    PrepareDatasetCollectionDownload,
    PurgeDatasetsTaskRequest,
    PurgeHistoryDatasetsTaskRequest,
    QueueJobs,
    SetupHistoryExportJob,
    TOOL_SOURCE_CLASS,
    WriteHistoryContentTo,
    WriteHistoryTo,
    WriteInvocationTo,
)
from galaxy.security.vault import (
    renew_vault_token_if_needed,
    Vault,
)
from galaxy.short_term_storage import ShortTermStorageMonitor
from galaxy.structured_app import MinimalManagerApp
from galaxy.tools import create_tool_from_representation
from galaxy.tools.data_fetch import do_fetch
from galaxy.util import (
    galaxy_directory,
    now,
)
from galaxy.util.custom_logging import get_logger
from galaxy.workflow import (
    curated,
    iwc,
)
from galaxy.workflow.completion_hooks import WorkflowCompletionHookRegistry

log = get_logger(__name__)


@lru_cache
def cached_create_tool_from_representation(
    app: MinimalManagerApp,
    raw_tool_source: str,
    tool_source_class: TOOL_SOURCE_CLASS,
    tool_dir: str | None = None,
    tool_id: str | None = None,
    # Unused in the body, it only keys the cache: queue_jobs sets per-revision state on the
    # tool, so revisions with identical source must not share one object between threads.
    dynamic_tool_id: int | None = None,
):
    return create_tool_from_representation(
        app=app,
        raw_tool_source=raw_tool_source,
        tool_dir=tool_dir,
        tool_source_class=tool_source_class,
        guid=tool_id,
    )


# Upper bound in seconds for waiting for a recalculation of the same user that is already running.
DISK_USAGE_RECALCULATION_WAIT_TIMEOUT = 3600
# First keys of the two-key PostgreSQL advisory locks, the second key is the user id.
DISK_USAGE_RUNNING_LOCK = 1146442529
DISK_USAGE_WAITING_LOCK = 1146442530


def recalculate_disk_usage_deduplicated(session: Session, user: User, object_store: BaseObjectStore) -> bool:
    """Recalculate ``user``'s disk usage unless an equivalent recalculation is already queued.

    On PostgreSQL at most one recalculation per user runs and at most one waits for it.
    The waiting one starts computing after the changes that triggered this call were
    committed, so this call returns ``False`` without computing when another one is
    waiting. This relies on the READ COMMITTED isolation level, PostgreSQL's default:
    each statement of the waiting recalculation sees the changes committed before it
    started. Under REPEATABLE READ or SERIALIZABLE the waiting recalculation would only
    see the snapshot taken by the transaction's first query, before it waited.

    ``lock_timeout`` bounds the wait for a running recalculation, Celery's thread pool
    does not enforce task time limits. The recalculation itself runs under the
    connection's own ``lock_timeout`` and ``statement_timeout``.

    All locks are taken on the session's connection. The waiting lock is session-level,
    so it survives a rollback: if anything fails before it is released, the connection
    is invalidated, which releases it on the server instead of returning it to the pool.
    """
    if session.get_bind().dialect.name != "postgresql":
        user.calculate_and_set_disk_usage(object_store)
        return True
    connection = session.connection()
    lock_params = {"user_id": user.id}
    if not connection.scalar(
        text("SELECT pg_try_advisory_lock(:lock, :user_id)"), {"lock": DISK_USAGE_WAITING_LOCK, **lock_params}
    ):
        log.info("Disk usage recalculation for user %s is already queued, skipping", user.id)
        return False
    try:
        lock_timeout = connection.scalar(text("SELECT current_setting('lock_timeout')"))
        connection.execute(
            text("SELECT set_config('lock_timeout', :timeout, true)"),
            {"timeout": f"{DISK_USAGE_RECALCULATION_WAIT_TIMEOUT}s"},
        )
        connection.execute(
            text("SELECT pg_advisory_xact_lock(:lock, :user_id)"), {"lock": DISK_USAGE_RUNNING_LOCK, **lock_params}
        )
        connection.execute(text("SELECT set_config('lock_timeout', :timeout, true)"), {"timeout": lock_timeout})
        connection.execute(
            text("SELECT pg_advisory_unlock(:lock, :user_id)"), {"lock": DISK_USAGE_WAITING_LOCK, **lock_params}
        )
    except BaseException:
        connection.invalidate()
        raise
    # commits, which releases the running lock
    user.calculate_and_set_disk_usage(object_store)
    return True


@galaxy_task(action="recalculate a user's disk usage")
def recalculate_user_disk_usage(
    session: galaxy_scoped_session, object_store: BaseObjectStore, task_user_id: int | None = None
):
    if task_user_id:
        user = session.get(User, task_user_id)
        if user:
            recalculate_disk_usage_deduplicated(session(), user, object_store)
        else:
            log.error(f"Recalculate user disk usage task failed, user {task_user_id} not found")
    else:
        log.error("Recalculate user disk usage task received without user_id.")


@galaxy_task(action="purge a history dataset")
def purge_hda(
    hda_manager: HDAManager, hda_id: int, task_user_id: int | None = None, preserve_owner_update_time: bool = False
):
    hda = hda_manager.by_id(hda_id)
    hda_manager._purge(hda, preserve_owner_update_time=preserve_owner_update_time)


@galaxy_task(ignore_result=True, action="completely removes a set of datasets from the object_store")
def purge_datasets(
    sa_session: galaxy_scoped_session,
    dataset_manager: DatasetManager,
    request: PurgeDatasetsTaskRequest,
    task_user_id: int | None = None,
):
    user = None
    if task_user_id:
        user = sa_session.get(User, task_user_id)
    dataset_manager.purge_datasets(request, user)


@galaxy_task(action="purge all datasets in a history")
def purge_history_datasets(
    sa_session: galaxy_scoped_session,
    dataset_manager: DatasetManager,
    object_store: BaseObjectStore,
    request: PurgeHistoryDatasetsTaskRequest,
    task_user_id: int | None = None,
):
    """Batch purge all HDAs in a history in a single task.

    Bulk-marks all unpurged HDAs as deleted/purged, recalculates user quota,
    and removes underlying dataset files from the object store.
    """
    history = sa_session.get(model.History, request.history_id)
    if not history:
        log.error(f"Purge history datasets task failed, history {request.history_id} not found")
        return
    # Bulk mark all non-deleted HDCAs as deleted
    sa_session.execute(
        update(model.HistoryDatasetCollectionAssociation)
        .where(
            and_(
                model.HistoryDatasetCollectionAssociation.history_id == request.history_id,
                model.HistoryDatasetCollectionAssociation.deleted == false(),
            )
        )
        .values(deleted=True)
    )
    # Collect dataset IDs before the bulk update
    dataset_id_stmt = (
        select(model.HistoryDatasetAssociation.dataset_id)
        .where(
            and_(
                model.HistoryDatasetAssociation.history_id == request.history_id,
                model.HistoryDatasetAssociation.purged == false(),
            )
        )
        .distinct()
    )
    dataset_ids = list(sa_session.scalars(dataset_id_stmt))
    if not dataset_ids:
        sa_session.commit()
        return
    # Bulk mark all unpurged HDAs as deleted and purged
    sa_session.execute(
        update(model.HistoryDatasetAssociation)
        .where(
            and_(
                model.HistoryDatasetAssociation.history_id == request.history_id,
                model.HistoryDatasetAssociation.purged == false(),
            )
        )
        .values(deleted=True, purged=True)
    )
    sa_session.commit()
    # Recalculate user disk usage from scratch
    if user := history.user:
        recalculate_disk_usage_deduplicated(sa_session(), user, object_store)
        if not request.preserve_owner_update_time:
            user.update_time = now()
            sa_session.commit()
    # Remove underlying dataset files from object store
    dataset_manager.purge_datasets(PurgeDatasetsTaskRequest(dataset_ids=dataset_ids))


@galaxy_task(ignore_result=True, action="materializing dataset instance")
def materialize(
    hda_manager: HDAManager,
    request: MaterializeDatasetInstanceTaskRequest,
    sa_session: galaxy_scoped_session,
    task_user_id: int | None = None,
):
    """Materialize datasets using HDAManager."""
    hda_manager.materialize(request, sa_session())


@galaxy_task(action="set metadata for job")
def set_job_metadata(
    tool_job_working_directory,
    extended_metadata_collection: bool,
    job_id: int,
    sa_session: galaxy_scoped_session,
    task_user_id: int | None = None,
) -> None:
    return abort_when_job_stops(
        set_metadata_portable,
        session=sa_session,
        job_id=job_id,
        tool_job_working_directory=tool_job_working_directory,
        extended_metadata_collection=extended_metadata_collection,
    )


@galaxy_task(action="set or detect dataset datatype and updates metadata")
def change_datatype(
    hda_manager: HDAManager,
    ldda_manager: LDDAManager,
    datatypes_registry: DatatypesRegistry,
    sa_session: galaxy_scoped_session,
    dataset_id: int,
    datatype: str,
    model_class: str = "HistoryDatasetAssociation",
    task_user_id: int | None = None,
):
    manager = _get_dataset_manager(hda_manager, ldda_manager, model_class)
    dataset_instance = manager.by_id(dataset_id)
    can_change_datatype = manager.ensure_can_change_datatype(dataset_instance, raiseException=False)
    if not can_change_datatype:
        log.info(f"Changing datatype is not allowed for {model_class} {dataset_instance.id}")
        if dataset_instance.state == dataset_instance.states.SETTING_METADATA:
            # The request that queued this task set the state; no metadata job will reset it.
            dataset_instance.set_metadata_success_state()
            sa_session.commit()
        return
    if datatype == "auto":
        path = dataset_instance.dataset.get_file_name()
        datatype = sniff.guess_ext(path, datatypes_registry.sniff_order)
    datatypes_registry.change_datatype(dataset_instance, datatype)
    sa_session.commit()
    set_metadata(hda_manager, ldda_manager, sa_session, dataset_id, model_class)


@galaxy_task(action="touch update_time of object")
def touch(
    sa_session: galaxy_scoped_session,
    item_id: int,
    model_class: str = "HistoryDatasetCollectionAssociation",
    task_user_id: int | None = None,
):
    if model_class != "HistoryDatasetCollectionAssociation":
        raise NotImplementedError(f"touch method not implemented for '{model_class}'")
    stmt = select(model.HistoryDatasetCollectionAssociation).filter_by(id=item_id)
    item = sa_session.execute(stmt).scalar_one()
    item.touch()
    sa_session.commit()


@galaxy_task(action="set dataset association metadata")
def set_metadata(
    hda_manager: HDAManager,
    ldda_manager: LDDAManager,
    sa_session: galaxy_scoped_session,
    dataset_id: int,
    model_class: str = "HistoryDatasetAssociation",
    overwrite: bool = True,
    ensure_can_set_metadata: bool = True,
    task_user_id: int | None = None,
):
    """
    ensure_can_set_metadata can be bypassed for new outputs.
    """
    manager = _get_dataset_manager(hda_manager, ldda_manager, model_class)
    dataset_instance = manager.by_id(dataset_id)
    if ensure_can_set_metadata:
        can_set_metadata = manager.ensure_can_set_metadata(dataset_instance, raiseException=False)
        if not can_set_metadata:
            log.info(f"Setting metadata is not allowed for {model_class} {dataset_instance.id}")
            return
    try:
        if overwrite:
            hda_manager.overwrite_metadata(dataset_instance)
        dataset_instance.datatype.set_meta(dataset_instance)
        dataset_instance.set_peek()
        # Reset SETTING_METADATA state so the dataset instance getter picks the dataset state
        dataset_instance.set_metadata_success_state()
    except Exception as e:
        log.info(f"Setting metadata failed on {model_class} {dataset_instance.id}: {str(e)}")
        dataset_instance.state = dataset_instance.states.FAILED_METADATA
    sa_session.commit()


@galaxy_task(action="execute bulk storage move run")
def bulk_move_storage(
    sa_session: galaxy_scoped_session,
    dataset_manager: DatasetManager,
    notification_manager: NotificationManager,
    app: MinimalManagerApp,
    run_db_id: int,
    task_user_id: int,
    notify_on_completion: bool | None = None,
):
    run = sa_session.get(DatasetStorageOperationRun, run_db_id)
    if run is None:
        log.error(f"Bulk storage move run not found: {run_db_id}")
        return

    current_task_id = getattr(getattr(current_task, "request", None), "id", None)
    if current_task_id is not None:
        if run.task_id is None:
            # Claim ownership for the first worker execution in case run.task_id was not yet persisted.
            run.task_id = str(current_task_id)
            sa_session.add(run)
            sa_session.commit()
        elif str(run.task_id) != str(current_task_id):
            log.info(
                "Skipping bulk storage run %s because task ownership moved from %s to %s",
                run.id,
                current_task_id,
                run.task_id,
            )
            return

    if run.state in (StorageOperationRunState.completed.value, StorageOperationRunState.failed.value):
        log.info("Skipping bulk storage run %s because it is already terminal (%s)", run.id, run.state)
        return

    user = sa_session.get(User, task_user_id)
    if user is None:
        log.error("Bulk storage run %s user %s not found; marking run as failed", run.id, task_user_id)
        run.state = StorageOperationRunState.failed.value
        run.failed_count = run.total_count or 0
        sa_session.add(run)
        sa_session.commit()
        return

    snapshot = sa_session.get(DatasetStorageOperationSnapshot, run.snapshot_id)
    storage_operation_manager = DatasetStorageOperationManager(app.object_store, app.config)
    executor = storage_operation_manager.create_run_executor(
        sa_session=sa_session,
        dataset_manager=dataset_manager,
        app=app,
        run=run,
        user=user,
        current_task_id=current_task_id,
    )
    execution_result = executor.execute_run(snapshot)

    if execution_result.state not in (StorageOperationRunState.completed, StorageOperationRunState.failed):
        return

    run_notify_on_completion = notify_on_completion
    if run_notify_on_completion is None:
        run_notify_on_completion = run.notify_on_completion

    if not run_notify_on_completion:
        return

    try:
        notification_manager.send_storage_operation_notification(
            user_id=user.id,
            run=run,
            execution_result=execution_result,
            encode_id=app.security.encode_id,
        )
    except Exception:
        log.exception("Failed to send storage operation notification for run %s", run.id)


def _get_dataset_manager(
    hda_manager: HDAManager, ldda_manager: LDDAManager, model_class: str = "HistoryDatasetAssociation"
) -> DatasetAssociationManager:
    if model_class == "HistoryDatasetAssociation":
        return hda_manager
    elif model_class == "LibraryDatasetDatasetAssociation":
        return ldda_manager
    else:
        raise NotImplementedError(f"Cannot find manager for model_class {model_class}")


@galaxy_task(bind=True)
def setup_fetch_data(
    self,
    job_id: int,
    raw_tool_source: str,
    tool_source_class: TOOL_SOURCE_CLASS,
    app: MinimalManagerApp,
    sa_session: galaxy_scoped_session,
    task_user_id: int | None = None,
):
    tool = cached_create_tool_from_representation(
        app=app, raw_tool_source=raw_tool_source, tool_source_class=tool_source_class
    )
    job = sa_session.get(Job, job_id)
    assert job
    # self.request.hostname is the actual worker name given by the `-n` argument, not the hostname as you might think.
    job.handler = self.request.hostname
    job.job_runner_name = "celery"
    # TODO: assert state
    mini_job_wrapper = MinimalJobWrapper(job=job, app=app, tool=tool)
    mini_job_wrapper.change_state(model.Job.states.QUEUED, flush=False, job=job)
    # Set object store after job destination so can leverage parameters...
    mini_job_wrapper._set_object_store_ids(job)
    # Now that we have the object store id, check if we are over the limit
    mini_job_wrapper._pause_job_if_over_quota(job)
    if job.state == model.Job.states.PAUSED:
        sa_session.commit()
        return None
    request_json = Path(mini_job_wrapper.working_directory) / "request.json"
    request_json_value = next(iter(p.value for p in job.parameters if p.name == "request_json"))
    request_json.write_text(json.loads(request_json_value))
    mini_job_wrapper.setup_external_metadata(
        output_fnames=mini_job_wrapper.job_io.get_output_fnames(),
        # The fetch has not run, so an output without a datatype would get 'data'. Keep 'auto' until the
        # job finishes: a workflow step waits for it, and copies made in the meantime get the sniffed datatype.
        set_extension=False,
        tmp_dir=mini_job_wrapper.working_directory,
        # We don't want to overwrite metadata that was copied over in init_meta(), as per established behavior
        kwds={"overwrite": False},
    )
    mini_job_wrapper.prepare()
    # Hand the file source configuration to fetch_data through the job directory, not the task result:
    # task results end up in the broker and result backend.
    _write_file_sources(mini_job_wrapper.working_directory, mini_job_wrapper.job_io.file_sources_dict)
    return mini_job_wrapper.working_directory, str(request_json)


def _write_file_sources(job_working_directory: str, file_sources_dict: dict[str, Any]) -> None:
    # prepare() writes the file_sources config file of the data fetch tool, unless tool
    # evaluation is deferred to the remote side (tool_evaluation_strategy: remote).
    file_sources_path = Path(job_working_directory) / "working" / "file_sources.json"
    if file_sources_path.exists():
        return
    file_sources_path.write_text(json.dumps(file_sources_dict))


@galaxy_task
def finish_job(
    job_id: int,
    raw_tool_source: str,
    tool_source_class: TOOL_SOURCE_CLASS,
    app: MinimalManagerApp,
    sa_session: galaxy_scoped_session,
    task_user_id: int | None = None,
):
    tool = cached_create_tool_from_representation(
        app=app, raw_tool_source=raw_tool_source, tool_source_class=tool_source_class
    )
    job = sa_session.get(Job, job_id)
    assert job
    if job.state == model.Job.states.PAUSED:
        return
    mini_job_wrapper = MinimalJobWrapper(job=job, app=app, tool=tool)
    mini_job_wrapper.finish("", "")


def is_aborted(session: galaxy_scoped_session, job_id: int):
    return session.execute(
        select(
            exists(model.Job.state).where(
                model.Job.id == job_id,
                model.Job.state.in_([model.Job.states.DELETED, model.Job.states.DELETING]),
            )
        )
    ).scalar()


def abort_when_job_stops(function: Callable, session: galaxy_scoped_session, job_id: int, **kwargs) -> Any:
    if not is_aborted(session, job_id):
        future = celery_app.fork_pool.submit(
            function,
            None,
            **kwargs,
        )
        while True:
            try:
                return future.result(timeout=1)
            except TimeoutError:
                if is_aborted(session, job_id):
                    future.cancel()
                    return


def _fetch_data(setup_return):
    # Chains queued before an upgrade pass the file source configuration as a third element.
    tool_job_working_directory, request_path, *legacy_file_sources_dict = setup_return
    working_directory = Path(tool_job_working_directory) / "working"
    datatypes_registry = DatatypesRegistry()
    datatypes_registry.load_datatypes(
        galaxy_directory(),
        config=Path(tool_job_working_directory) / "metadata" / "registry.xml",
        use_build_sites=False,
        use_converters=False,
        use_display_applications=False,
    )
    do_fetch(
        request_path=request_path,
        working_directory=str(working_directory),
        registry=datatypes_registry,
        file_sources_dict=legacy_file_sources_dict[0] if legacy_file_sources_dict else None,
    )
    return tool_job_working_directory


@galaxy_task(action="Run fetch_data")
def fetch_data(
    setup_return,
    job_id: int,
    app: MinimalManagerApp,
    sa_session: galaxy_scoped_session,
    task_user_id: int | None = None,
) -> str | None:
    if setup_return is None:
        return None
    job = sa_session.get(Job, job_id)
    assert job
    mini_job_wrapper = MinimalJobWrapper(job=job, app=app)
    mini_job_wrapper.change_state(model.Job.states.RUNNING, flush=True, job=job)
    return abort_when_job_stops(_fetch_data, session=sa_session, job_id=job_id, setup_return=setup_return)


@galaxy_task(action="queuing up submitted jobs")
def queue_jobs(request: QueueJobs, app: MinimalManagerApp, job_submitter: JobSubmitter):
    raw_tool_source = request.tool_source.raw_tool_source
    tool_source_class = request.tool_source.tool_source_class
    tool = cached_create_tool_from_representation(
        app=app,
        raw_tool_source=raw_tool_source,
        tool_dir=request.tool_source.tool_dir,
        tool_source_class=tool_source_class,
        tool_id=request.tool_source.tool_id,
        dynamic_tool_id=request.dynamic_tool_id,
    )

    job_submitter.queue_jobs(
        tool,
        request,
    )


@galaxy_task(ignore_result=True, action="setting up export history job")
def export_history(
    model_store_manager: ModelStoreManager,
    request: SetupHistoryExportJob,
    task_user_id: int | None = None,
):
    model_store_manager.setup_history_export_job(request)


@galaxy_task(action="preparing compressed file for collection download")
def prepare_dataset_collection_download(
    sa_session: galaxy_scoped_session,
    request: PrepareDatasetCollectionDownload,
    collection_manager: DatasetCollectionManager,
    task_user_id: int | None = None,
):
    """Create a short term storage file tracked and available for download of target collection."""
    user = None
    if task_user_id:
        user = sa_session.get(User, task_user_id)
    collection_manager.write_dataset_collection(request, user=user)


@galaxy_task(action="preparing Galaxy Markdown PDF for download")
def prepare_pdf_download(
    request: GeneratePdfDownload,
    config: GalaxyAppConfiguration,
    short_term_storage_monitor: ShortTermStorageMonitor,
    task_user_id: int | None = None,
):
    """Create a short term storage file tracked and available for download of target PDF for Galaxy Markdown."""
    # worker_init creates the fork pool, so it is missing when tasks run outside a worker (task_always_eager).
    render_pool = getattr(celery_app, "fork_pool", None)
    generate_branded_pdf(request, config, short_term_storage_monitor, render_pool=render_pool)


@galaxy_task(action="generate and stage a history model store for download")
def prepare_history_download(
    model_store_manager: ModelStoreManager,
    request: GenerateHistoryDownload,
    task_user_id: int | None = None,
):
    model_store_manager.prepare_history_download(request)


@galaxy_task(action="generate and stage a history content model store for download")
def prepare_history_content_download(
    model_store_manager: ModelStoreManager,
    request: GenerateHistoryContentDownload,
    task_user_id: int | None = None,
):
    model_store_manager.prepare_history_content_download(request)


@galaxy_task(action="generate and stage a workflow invocation store for download")
def prepare_invocation_download(
    model_store_manager: ModelStoreManager,
    request: GenerateInvocationDownload,
    task_user_id: int | None = None,
):
    model_store_manager.prepare_invocation_download(request)


@galaxy_task(action="generate and stage a workflow invocation store to file source URI")
def write_invocation_to(
    model_store_manager: ModelStoreManager,
    request: WriteInvocationTo,
    task_user_id: int | None = None,
):
    model_store_manager.write_invocation_to(request)


@galaxy_task(action="generate and stage a history store to file source URI")
def write_history_to(
    model_store_manager: ModelStoreManager,
    request: WriteHistoryTo,
    task_user_id: int | None = None,
):
    model_store_manager.write_history_to(request)


@galaxy_task(action="generate and stage a history content model store to file source URI")
def write_history_content_to(
    model_store_manager: ModelStoreManager,
    request: WriteHistoryContentTo,
    task_user_id: int | None = None,
):
    model_store_manager.write_history_content_to(request)


@galaxy_task(action="import objects from a target model store")
def import_model_store(
    model_store_manager: ModelStoreManager,
    request: ImportModelStoreTaskRequest,
    task_user_id: int | None = None,
):
    model_store_manager.import_model_store(request)


@galaxy_task(action="compute dataset hash and store in database")
def compute_dataset_hash(
    dataset_manager: DatasetManager,
    request: ComputeDatasetHashTaskRequest,
    task_user_id: int | None = None,
):
    dataset_manager.compute_hash(request)


@galaxy_task(action="import a data bundle")
def import_data_bundle(
    app: MinimalManagerApp,
    hda_manager: HDAManager,
    ldda_manager: LDDAManager,
    tool_data_import_manager: ToolDataImportManager,
    config: GalaxyAppConfiguration,
    src: str,
    uri: str | None = None,
    id: int | None = None,
    tool_data_file_path: str | None = None,
    task_user_id: int | None = None,
):
    if src == "uri":
        assert uri
        tool_data_import_manager.import_data_bundle_by_uri(config, uri, tool_data_file_path=tool_data_file_path)
    else:
        assert id
        dataset: model.DatasetInstance
        if src == "hda":
            dataset = hda_manager.by_id(id)
        else:
            dataset = ldda_manager.by_id(id)
        tool_data_import_manager.import_data_bundle_by_dataset(config, dataset, tool_data_file_path=tool_data_file_path)
    queue_worker = GalaxyQueueWorker(app)
    queue_worker.send_control_task("reload_tool_data_tables")


@galaxy_task(action="pruning history audit table")
def prune_history_audit_table(sa_session: galaxy_scoped_session):
    """Prune ever growing history_audit table."""
    model.HistoryAudit.prune(sa_session)


@galaxy_task(action="cleaning up Kombu SQLAlchemy transport")
def prune_kombu_sqla_transport(config: GalaxyAppConfiguration):
    """Delete fully-consumed rows from the Kombu SQLAlchemy transport tables.

    Kombu's SQLAlchemy transport marks consumed messages with ``visible=0`` but
    never deletes them — without this task the control-queue tables grow
    without bound on the default on-disk sqlite broker. On AMQP / Redis the
    broker has native TTL, so this task is a no-op.
    """
    broker_url = config.amqp_internal_connection
    if not broker_url:
        log.debug("kombu cleanup: no broker URL configured, skipping")
        return
    scheme = urlparse(broker_url).scheme
    if not scheme.startswith("sqlalchemy"):
        log.debug("kombu cleanup: broker scheme %s is not sqlalchemy, skipping", scheme)
        return

    # Kombu's SQLA transport URL is ``sqlalchemy+<dialect>://...``. Strip the
    # ``sqlalchemy+`` prefix to get an engine URL we can hand to SQLAlchemy.
    sa_url = broker_url[len("sqlalchemy+") :] if broker_url.startswith("sqlalchemy+") else broker_url
    engine = create_engine(sa_url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text("DELETE FROM kombu_message WHERE visible IS FALSE"))
            log.info("kombu cleanup: deleted %s consumed messages", result.rowcount)
    except Exception:
        log.exception("kombu cleanup: failed to prune kombu_message")
    finally:
        engine.dispose()


@galaxy_task(action="clean up short term storage")
def cleanup_short_term_storage(storage_monitor: ShortTermStorageMonitor):
    """Cleanup short term storage."""
    storage_monitor.cleanup()


@galaxy_task(action="clean up expired OAuth device flow logins")
def cleanup_expired_oauth_device_logins(oauth_device_manager: OAuthDeviceManager):
    """Delete OAuth device flow logins that expired without being approved."""
    deleted_count = oauth_device_manager.cleanup_expired_unapproved()
    log.info(f"Deleted {deleted_count} expired OAuth device flow logins.")


@galaxy_task(action="clean up expired notifications")
def cleanup_expired_notifications(notification_manager: NotificationManager):
    """Cleanup expired notifications."""
    result = notification_manager.cleanup_expired_notifications()
    log.info(
        f"Successfully deleted {result.deleted_notifications_count} notifications and {result.deleted_associations_count} associations."
    )


@galaxy_task(action="prune expired bulk storage operations")
def prune_expired_bulk_storage_operations(
    sa_session: galaxy_scoped_session,
    object_store: BaseObjectStore,
    config: GalaxyAppConfiguration,
):
    storage_operation_manager = DatasetStorageOperationManager(object_store, config)
    deleted_run_count = storage_operation_manager.prune_completed_runs(sa_session)
    deleted_snapshot_count = storage_operation_manager.prune_expired_snapshots(sa_session)
    if deleted_run_count or deleted_snapshot_count:
        log.info(
            "Pruned %s completed storage operation runs and %s expired storage operation snapshots",
            deleted_run_count,
            deleted_snapshot_count,
        )


@galaxy_task(action="prune object store cache directories")
def clean_object_store_caches(object_store: BaseObjectStore):
    check_caches(object_store.cache_targets())


@galaxy_task(action="send notifications to all recipients")
def send_notification_to_recipients_async(
    request: NotificationCreateRequest, notification_manager: NotificationManager
):
    """Send a notification to a list of users."""
    _, notifications_sent = notification_manager.send_notification_to_recipients(request=request)

    log.info(f"Successfully sent {notifications_sent} notifications.")


@galaxy_task(action="dispatch a notification")
def dispatch_notification(notification_id: int, notification_manager: NotificationManager):
    """Deliver one notification through the other channels, e.g. email."""
    notification_manager.dispatch_notification_via_channels(notification_id)


@galaxy_task(action="dispatch pending notifications")
def dispatch_pending_notifications(notification_manager: NotificationManager):
    """Dispatch pending notifications."""
    if count := notification_manager.dispatch_pending_notifications_via_channels():
        log.info(f"Successfully dispatched {count} notifications.")


@galaxy_task(action="emit queue and worker-process observability metrics")
def emit_queue_metrics_task(app: MinimalManagerApp):
    """Sample control-queue depth and worker rows → statsd.

    Resolves the narrow collaborators ``emit_queue_metrics`` needs from the app
    container and passes them in — keeps the emitter module free of
    ``StructuredApp`` service-locator lookups.

    SSE connection counts are emitted by the web workers themselves (see
    ``galaxy.managers.sse.SSEConnectionGaugeEmitter``); the Celery worker has no
    live connections to sample.
    """
    emit_queue_metrics(
        statsd_client=app.execution_timer_factory.galaxy_statsd_client,
        connection=app.amqp_internal_connection_obj,
        application_stack=app.application_stack,
        model=app.model,
    )


def _cleanup_jwds(
    sa_session: galaxy_scoped_session,
    object_store: BaseObjectStore,
    days: int,
) -> int:
    """Cleanup job working directories for failed jobs that are older than `days` days.

    Returns the number of job working directories deleted.
    """

    cutoff = datetime.datetime.now() - datetime.timedelta(days=days)

    def _delete_jwd(job: model.Job) -> bool:
        try:
            return JobWorkingDirectory(job, object_store).delete()
        except ObjectNotFound:
            return False
        except OSError as e:
            log.error(f"Error deleting job working directory for job {job.id}: {e.strerror}")
            return False

    deleted_count = 0
    stmt = select(model.Job).where(
        model.Job.state == "error",
        model.Job.update_time < cutoff,
    )
    for job in sa_session.scalars(stmt).yield_per(100):
        if _delete_jwd(job):
            deleted_count += 1

    log.info("Deleted %d job working directories older than %d days", deleted_count, days)
    return deleted_count


@galaxy_task(action="clean up job working directories")
def cleanup_jwds(sa_session: galaxy_scoped_session, object_store: BaseObjectStore, config: GalaxyAppConfiguration):
    """Cleanup job working directories for failed jobs that are older than X days"""
    days = config.failed_jobs_working_directory_cleanup_days
    _cleanup_jwds(sa_session, object_store, days)


@galaxy_task(action="renewing Hashicorp Vault token")
def renew_vault_token(vault: Vault):
    """Renew the Hashicorp Vault token if configured and renewable."""
    renew_vault_token_if_needed(vault)


@galaxy_task(action="refreshing IWC workflow manifest cache")
def refresh_iwc_manifest(config: GalaxyAppConfiguration):
    """Refresh the curated workflow projection and pre-warm the agent-ops cache.

    Two independent consumers, each fetched only when something actually reads it.

    The projection at ``curated_workflows_path`` is what crosses the process
    boundary: the in-process manifest cache is a module global, and celery runs
    as a separate service from the web workers, so only the file reaches them.
    That refresh is conditional -- an unchanged manifest costs a HEAD.

    Failures are logged and swallowed so an iwc.galaxyproject.org outage doesn't
    kill the periodic queue; readers keep serving the previous copy either way.
    """
    path = config.curated_workflows_path
    if config.curated_workflows_source == "iwc" and path:
        try:
            written = curated.refresh_projection(path)
        except curated.RefreshInProgress:
            log.info("refresh_iwc_manifest: another process is already refreshing %s, skipping", path)
        except Exception as e:  # noqa: BLE001 -- best-effort refresh; resilience over precision
            log.warning("refresh_iwc_manifest: could not refresh %s: %s", path, e)
        else:
            if written is None:
                log.info("refresh_iwc_manifest: curated catalog at %s is already current", path)
            else:
                log.info("refresh_iwc_manifest: wrote %s curated workflows to %s", written, path)

    # Only the agent-ops layer reads the module-level manifest cache, so warming
    # it is worth a second fetch only when that layer is actually configured.
    if config.inference_services:
        try:
            manifest = iwc.refresh_manifest()
        except Exception as e:  # noqa: BLE001 -- best-effort warm; resilience over precision
            log.warning("refresh_iwc_manifest: fetch failed, keeping existing cache: %s", e)
            return
        log.info("refresh_iwc_manifest: cached %s top-level manifest entries", len(manifest))


@galaxy_task(action="refreshing GTN training database")
def refresh_gtn_database(config: GalaxyAppConfiguration):
    """HEAD depot for the GTN search database and re-download only when newer.

    Handlers open the database read-only per query, so an atomic rename here
    is picked up by the next GalaxyAI request without a restart. The HEAD-first
    pattern keeps the steady-state cost to a few hundred bytes per tick --
    only when depot has actually been updated do we pull the full ~17MB.
    Failures are logged and swallowed so a depot outage doesn't kill the
    periodic queue.
    """
    db_path = config.gtn_database_path
    if not db_path:
        log.debug("refresh_gtn_database: gtn_database_path is unset, skipping")
        return
    try:
        metadata = GTNSearchDB.refresh_database_if_stale(db_path, config.gtn_database_url)
    except FileNotFoundError as e:
        log.warning("refresh_gtn_database: download failed, keeping existing copy: %s", e)
        return
    if metadata is None:
        log.debug("refresh_gtn_database: %s is current, no download needed", db_path)
        return
    log.info(
        "refresh_gtn_database: refreshed %s (version=%s, tutorials=%s, faqs=%s)",
        db_path,
        metadata["version"],
        metadata["tutorial_count"],
        metadata["faq_count"],
    )


@galaxy_task(action="execute workflow completion hook")
def execute_workflow_completion_hook(
    invocation_id: int,
    hook_name: str,
    workflow_completion_manager: WorkflowCompletionManager,
    app: MinimalManagerApp,
):
    """Execute a workflow completion hook asynchronously, retrying it with backoff while it does not run."""
    retries = current_task.request.retries
    retry = workflow_completion_manager.execute_hook(
        invocation_id,
        hook_name,
        WorkflowCompletionHookRegistry(app),
        last_attempt=retries >= MAX_COMPLETION_HOOK_RETRIES,
    )
    if retry:
        raise current_task.retry(
            countdown=completion_hook_retry_delay(retries), max_retries=MAX_COMPLETION_HOOK_RETRIES
        )


@galaxy_task(action="clean up stale concurrency tracking rows")
def cleanup_stale_concurrency_slots(
    session: galaxy_scoped_session,
    stale_threshold_minutes: int = 30,
):
    """
    Periodic task that reclaims concurrency slots from tasks that are
    no longer running (e.g., due to worker crashes). Queries all workers
    for their active tasks and removes tracking rows for any task that
    is no longer executing on any worker.
    """
    now = datetime.datetime.now()
    threshold = now - datetime.timedelta(minutes=stale_threshold_minutes)

    # Only consider rows older than the threshold — recent tasks are likely still running
    stale_rows = (
        session.execute(
            select(model.CeleryUserActiveTask.task_id).where(model.CeleryUserActiveTask.started_at < threshold)
        )
        .scalars()
        .all()
    )

    if not stale_rows:
        return

    # Ask all workers what they're currently running
    try:
        active_response = celery_app.control.inspect().active() or {}
    except Exception:
        log.warning("Failed to inspect active tasks on workers; skipping stale cleanup")
        return

    active_task_ids = {t["id"] for tasks in active_response.values() for t in tasks}

    # Remove tracking rows for tasks that are NOT on any worker
    stale_task_ids = [tid for tid in stale_rows if tid not in active_task_ids]
    if stale_task_ids:
        session.execute(
            delete(model.CeleryUserActiveTask).where(model.CeleryUserActiveTask.task_id.in_(stale_task_ids))
        )
        session.commit()
        log.info(f"Cleaned up {len(stale_task_ids)} stale concurrency tracking rows")


@galaxy_task(action="recover stale storage operation runs")
def recover_stale_bulk_storage_operation_runs(
    session: galaxy_scoped_session,
    stale_threshold_minutes: int = 30,
):
    threshold = datetime.datetime.now() - datetime.timedelta(minutes=stale_threshold_minutes)

    stale_runs = (
        session.execute(
            select(DatasetStorageOperationRun).where(
                or_(
                    DatasetStorageOperationRun.state == StorageOperationRunState.pending.value,
                    DatasetStorageOperationRun.state == StorageOperationRunState.running.value,
                ),
                DatasetStorageOperationRun.update_time < threshold,
            )
        )
        .scalars()
        .all()
    )

    if not stale_runs:
        return

    try:
        active_response = celery_app.control.inspect().active() or {}
    except Exception:
        log.warning("Failed to inspect active tasks on workers; skipping stale storage operation recovery")
        return

    active_task_ids = {task["id"] for tasks in active_response.values() for task in tasks}
    recovered_count = 0

    for run in stale_runs:
        run_task_id = str(run.task_id) if run.task_id is not None else None
        if run_task_id is not None and run_task_id in active_task_ids:
            continue

        try:
            task_result = bulk_move_storage.delay(
                run_db_id=run.id,
                task_user_id=run.user_id,
                notify_on_completion=run.notify_on_completion,
            )
            run.state = StorageOperationRunState.pending.value
            run.task_id = str(task_result.id)
            session.add(run)
            session.commit()
            recovered_count += 1
        except Exception:
            session.rollback()
            log.exception("Failed to redispatch stale storage operation run %s", run.id)

    if recovered_count:
        log.info("Redispatched %s stale storage operation runs", recovered_count)
