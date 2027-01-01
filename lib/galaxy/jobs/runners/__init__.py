"""
Base classes for job runner plugins.
"""

import datetime
import errno
import json
import logging
import os
import string
import subprocess
import sys
import threading
import time
import traceback
import uuid
from dataclasses import dataclass
from queue import (
    Empty,
    Queue,
)
from typing import (
    Any,
    ClassVar,
    Generic,
    Literal,
    TYPE_CHECKING,
    TypeVar,
    Union,
)

from sqlalchemy import select
from sqlalchemy.orm import object_session

from galaxy import model
from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
)
from galaxy.job_execution.output_collect import (
    default_exit_code_file,
    read_exit_code_from,
)
from galaxy.jobs.command_factory import build_command
from galaxy.jobs.job_destination import JobDestination
from galaxy.jobs.runners.util import runner_states
from galaxy.jobs.runners.util.env import env_to_statement
from galaxy.jobs.runners.util.job_script import (
    DescribesScriptIntegrityChecks,
    job_script,
    write_script,
)
from galaxy.model.base import check_database_connection
from galaxy.objectstore import get_disk_paths
from galaxy.tool_util.deps.dependencies import (
    JobInfo,
    ToolInfo,
)
from galaxy.tool_util.deps.requirements import ContainerDescription
from galaxy.tool_util.output_checker import (
    DETECTED_JOB_STATE,
    StdioReadErrorJobMessage,
)
from galaxy.tool_util.parser.stdio import StdioErrorLevel
from galaxy.tools.expressions import ExpressionTemplateError
from galaxy.tools.parameters.basic import ParameterValueError
from galaxy.util import (
    asbool,
    DATABASE_MAX_STRING_SIZE,
    ExecutionTimer,
    in_directory,
    ParamsWithSpecs,
    shrink_stream_by_size,
    unicodify,
    UNKNOWN,
)
from galaxy.util.custom_logging import get_logger
from galaxy.util.monitors import Monitors
from galaxy.version import (
    VERSION,
    VERSION_MAJOR,
)
from .state_handler_factory import build_state_handlers

if TYPE_CHECKING:
    from galaxy.app import GalaxyManagerApplication
    from galaxy.job_execution.compute_environment import ComputeEnvironment
    from galaxy.jobs import (
        JobWrapper,
        MinimalJobWrapper,
    )
    from galaxy.schema.states import JobState as JobStateEnum

log = get_logger(__name__)

STOP_SIGNAL = object()


JOB_RUNNER_PARAMETER_UNKNOWN_MESSAGE = "Invalid job runner parameter for this plugin: %s"
JOB_RUNNER_PARAMETER_MAP_PROBLEM_MESSAGE = (
    "Job runner parameter '%s' value '%s' could not be converted to the correct type"
)
JOB_RUNNER_PARAMETER_VALIDATION_FAILED_MESSAGE = "Job runner parameter %s failed validation"
INTERACTIVE_TOOL_WALLTIME_MESSAGE = "This interactive tool session reached its time limit and was ended."

GALAXY_LIB_ADJUST_TEMPLATE = """GALAXY_LIB="%s"; if [ "$GALAXY_LIB" != "None" ]; then if [ -n "$PYTHONPATH" ]; then PYTHONPATH="$GALAXY_LIB:$PYTHONPATH"; else PYTHONPATH="$GALAXY_LIB"; fi; export PYTHONPATH; fi;"""
GALAXY_VENV_TEMPLATE = """GALAXY_VIRTUAL_ENV="%s"; if [ "$GALAXY_VIRTUAL_ENV" != "None" -a -z "$VIRTUAL_ENV" -a -f "$GALAXY_VIRTUAL_ENV/bin/activate" ]; then . "$GALAXY_VIRTUAL_ENV/bin/activate"; fi;"""


class ContainerRequiredException(Exception):
    """No container was found for a job that requires one."""


class RunnerParams(ParamsWithSpecs):
    def _param_unknown_error(self, name):
        raise Exception(JOB_RUNNER_PARAMETER_UNKNOWN_MESSAGE % name)

    def _param_map_error(self, name, value):
        raise Exception(JOB_RUNNER_PARAMETER_MAP_PROBLEM_MESSAGE % (name, value))

    def _param_vaildation_error(self, name, value):
        raise Exception(JOB_RUNNER_PARAMETER_VALIDATION_FAILED_MESSAGE % name)


def _tool_environment_sets_home(job_wrapper: "MinimalJobWrapper") -> bool:
    """Whether the tool or a destination ``tool_env`` entry exports HOME into the container."""
    tool = job_wrapper.tool
    assert tool
    return "HOME" in job_wrapper.job_destination.tool_env_names or any(
        variable.get("name") == "HOME" for variable in tool.environment_variables
    )


@dataclass(eq=False)
class WorkItem:
    """What a worker thread is currently working on, as seen by the watchdog."""

    method_name: str
    started: float
    job_id: str = UNKNOWN
    reported: bool = False


def _format_thread_stack(thread: threading.Thread) -> str | None:
    """Format the current stack of ``thread``, or return None if it is not running."""
    frame = sys._current_frames().get(thread.ident) if thread.ident is not None else None
    return "".join(traceback.format_stack(frame)) if frame is not None else None


class BaseJobRunner:
    runner_name = "BaseJobRunner"
    runs_job_script_in_container = False
    """The entire job script executes inside the tool container."""

    start_methods = ["_init_monitor_thread", "_init_worker_threads"]
    #: Whether ``recover()`` knows how to resume a job left in the FINISHING state by an
    #: interrupted ``_handle_metadata_externally``.
    recovers_finishing_jobs = False
    #: Whether ``queue_job`` only returns once the job is done. Its duration is then the
    #: job's runtime, so the watchdog does not report it.
    queue_job_waits_for_job = False
    DEFAULT_SPECS = dict(recheck_missing_job_retries=dict(map=int, valid=lambda x: int(x) >= 0, default=0))

    # Destination params that may be seeded from a runner-level ``default_<param>``
    # setting. This lets a value be configured once at the runner level in
    # ``job_conf.yml`` instead of repeated on every destination that targets the
    # runner, while any destination may still override it. Subclasses that want
    # this behavior list the destination param names here (without the
    # ``default_`` prefix) and register the corresponding ``default_<param>``
    # entries in their runner param specs.
    runner_default_destination_params: ClassVar[list[str]] = []

    def __init__(self, app: "GalaxyManagerApplication", nworkers: int, **kwargs) -> None:
        """Start the job runner"""
        self.app = app
        self.redact_email_in_job_name = self.app.config.redact_email_in_job_name
        self.sa_session = app.model.context
        self.nworkers = nworkers
        runner_param_specs = self.DEFAULT_SPECS.copy()
        if "runner_param_specs" in kwargs:
            runner_param_specs.update(kwargs.pop("runner_param_specs"))
        if kwargs:
            log.debug("Loading %s with params: %s", self.runner_name, kwargs)
        self.runner_params = RunnerParams(specs=runner_param_specs, params=kwargs)
        for name in self.runner_default_destination_params:
            if f"default_{name}" not in runner_param_specs:
                raise ConfigurationError(
                    f"{self.runner_name} lists destination param '{name}' in runner_default_destination_params "
                    f"but does not register a 'default_{name}' runner param spec"
                )
        self.runner_state_handlers = build_state_handlers()
        self._should_stop = False
        self._work_items: dict[int, WorkItem] = {}
        self._watchdog_stop = threading.Event()

    def start(self):
        for start_method in self.start_methods:
            getattr(self, start_method, lambda: None)()

    def _init_worker_threads(self):
        """Start ``nworkers`` worker threads."""
        self.work_queue = Queue()
        self.work_threads = []
        self._init_watchdog_thread()
        log.debug(f"Starting {self.nworkers} {self.runner_name} workers")
        for i in range(self.nworkers):
            worker = threading.Thread(name=f"{self.runner_name}.work_thread-{i}", target=self.run_next)
            worker.daemon = True
            worker.start()
            self.work_threads.append(worker)

    def _init_watchdog_thread(self) -> None:
        """Start the thread that reports work items running longer than the configured threshold."""
        config = self.app.config
        threshold = config.job_runner_watchdog_threshold
        interval = config.job_runner_watchdog_interval
        if threshold <= 0 or interval <= 0:
            return
        level = logging.getLevelNamesMapping().get(config.job_runner_watchdog_log_level.upper())
        if level is None:
            raise ConfigurationError(
                f"Invalid job_runner_watchdog_log_level '{config.job_runner_watchdog_log_level}', "
                "must be one of DEBUG, INFO, WARNING, ERROR or CRITICAL"
            )
        threading.Thread(
            name=f"{self.runner_name}.watchdog_thread",
            target=self._watch_work_items,
            args=(threshold, interval, level),
            daemon=True,
        ).start()

    def _watch_work_items(self, threshold: float, interval: float, level: int) -> None:
        while not self._watchdog_stop.wait(interval):
            try:
                self._report_overdue_work_items(threshold, level)
            except Exception:
                log.exception("%s: Unhandled exception checking for overdue work items", self.runner_name)

    def _report_overdue_work_items(self, threshold: float, level: int) -> None:
        """Log each work item running longer than ``threshold`` seconds once, with its thread's stack."""
        for thread in self.work_threads:
            work_item = self._work_items.get(thread.ident)
            if work_item is None or work_item.reported:
                continue
            if self.queue_job_waits_for_job and work_item.method_name == "queue_job":
                continue
            elapsed = time.monotonic() - work_item.started
            if elapsed <= threshold:
                continue
            stack = _format_thread_stack(thread)
            if stack is None or self._work_items.get(thread.ident) is not work_item:
                # The item finished in the meantime, the stack is not the one of this item.
                continue
            work_item.reported = True
            # Sentry groups events by the unformatted message: the runner and the method are part of
            # it, everything that differs between events is an argument. Sentry also cuts off long
            # messages, which would drop the innermost frames, so the stack is attached separately too.
            log.log(
                level,
                f"{self.runner_name} job worker exceeded the watchdog threshold in {work_item.method_name}: "
                "job %s has been running for %d seconds in thread %s (%d of %d workers busy, %d items queued). "
                "Thread stack is:\n%s",
                work_item.job_id,
                elapsed,
                thread.name,
                len(self._work_items),
                len(self.work_threads),
                self.work_queue.qsize(),
                stack,
                extra={"thread_stack": stack},
            )

    def _alive_worker_threads(self, cycle=False):
        # yield endlessly as long as there are alive threads if cycle is True
        alive = True
        while alive:
            alive = False
            for thread in self.work_threads:
                if thread.is_alive():
                    if cycle:
                        alive = True
                    yield thread

    def run_next(self) -> None:
        """Run the next item in the work queue (a job waiting to run)"""
        while self._should_stop is False:
            with self.app.model.session():  # Create a Session instance and ensure it's closed.
                try:
                    method, arg = self.work_queue.get(timeout=1)
                except Empty:
                    continue
                if method is STOP_SIGNAL:
                    return
                try:
                    name = method.__name__
                except Exception:
                    name = UNKNOWN
                thread_id = threading.get_ident()
                work_item = WorkItem(method_name=name, started=time.monotonic())
                self._work_items[thread_id] = work_item
                try:
                    self._run_work_item(method, arg, work_item)
                finally:
                    del self._work_items[thread_id]

    def _run_work_item(self, method, arg, work_item: WorkItem) -> None:
        name = work_item.method_name
        # The id is collected first so that the call of method() is the last exception.
        try:
            if isinstance(arg, AsynchronousJobState):
                job_id = arg.job_wrapper.get_id_tag()
            else:
                # arg should be a JobWrapper/TaskWrapper
                job_id = arg.get_id_tag()
        except Exception:
            job_id = UNKNOWN
        work_item.job_id = job_id

        # Ensure a Job object belongs to a session
        self._ensure_db_session(arg)

        try:
            action_str = f"galaxy.jobs.runners.{self.__class__.__name__.lower()}.{name}"
            action_timer = self.app.execution_timer_factory.get_timer(
                f"internals.{action_str}", f"job runner action {action_str} for job ${{job_id}} executed"
            )
            method(arg)
            log.trace(action_timer.to_str(job_id=job_id))
        except Exception:
            log.exception(f"({job_id}) Unhandled exception calling {name}")
            if not isinstance(arg, JobState):
                job_state = JobState(job_wrapper=arg, job_destination=JobDestination())
            else:
                job_state = arg
            if method != self.fail_job:
                # Prevent fail_job cycle in the work_queue
                self.work_queue.put((self.fail_job, job_state))

    def _ensure_db_session(self, arg: Union["JobWrapper", "JobState"]) -> None:
        """Ensure Job object belongs to current session."""
        try:
            job_wrapper = arg.job_wrapper  # type: ignore[union-attr]
        except AttributeError:
            job_wrapper = arg

        if job_wrapper._job_io:
            job = job_wrapper._job_io.job
            if object_session(job) is None:
                self.app.model.session().add(job)

    # Causes a runner's `queue_job` method to be called from a worker thread
    def put(self, job_wrapper: "MinimalJobWrapper") -> bool:
        """Add a job to the queue (by job identifier), indicate that the job is ready to run."""
        put_timer = ExecutionTimer()
        try:
            queue_job = job_wrapper.enqueue()
        except Exception as e:
            queue_job = False
            # Required for exceptions thrown by object store incompatibility.
            # tested by test/integration/objectstore/test_private_handling.py
            message = e.client_message if hasattr(e, "client_message") else str(e)
            job_wrapper.fail(message, exception=e)
            log.debug(f"Job [{job_wrapper.job_id}] failed to queue {put_timer}")
            return False
        if queue_job:
            self.mark_as_queued(job_wrapper)
            log.debug(f"Job [{job_wrapper.job_id}] queued {put_timer}")
            return True
        return False

    def mark_as_queued(self, job_wrapper: "MinimalJobWrapper"):
        self.work_queue.put((self.queue_job, job_wrapper))

    def shutdown(self):
        """Attempts to gracefully shut down the worker threads"""
        self._stop_worker_threads()
        self._join_worker_threads()

    def _stop_worker_threads(self) -> None:
        """Tell the worker threads to stop once their current work item is done."""
        log.info("%s: Sending stop signal to %s job worker threads", self.runner_name, len(self.work_threads))
        self._should_stop = True
        self._watchdog_stop.set()
        for _ in range(len(self.work_threads)):
            self.work_queue.put((STOP_SIGNAL, None))

    def _join_worker_threads(self) -> None:
        """Wait up to ``monitor_thread_join_timeout`` seconds for the worker threads to exit."""
        if (join_timeout := self.app.config.monitor_thread_join_timeout) > 0:
            log.info("Waiting up to %d seconds for job worker threads to shutdown...", join_timeout)
            start = time.time()
            # NOTE: threads that have already joined by now are not going to be logged
            for thread in self._alive_worker_threads(cycle=True):
                if time.time() > (start + join_timeout):
                    break
                try:
                    thread.join(2)
                except Exception:
                    log.exception("Caught exception attempting to shutdown job worker thread %s:", thread.name)
                if not thread.is_alive():
                    log.debug("Job worker thread terminated: %s", thread.name)
            else:
                log.info("All job worker threads shutdown cleanly")
                return

            for thread in self._alive_worker_threads():
                if (stack := _format_thread_stack(thread)) is None:
                    # thread is now stopped
                    continue
                log.warning(
                    "Timed out waiting for job worker thread %s to terminate, shutdown will be unclean! Thread "
                    "stack is:\n%s",
                    thread.name,
                    stack,
                )

    # Most runners should override the legacy URL handler methods and destination param method
    def url_to_destination(self, url: str) -> JobDestination:
        """
        Convert a legacy URL to a JobDestination.

        Job runner URLs are deprecated, JobDestinations should be used instead.
        This base class method converts from a URL to a very basic
        JobDestination without destination params.
        """
        return JobDestination(runner=url.split(":")[0])

    def parse_destination_params(self, params: dict[str, Any]):
        """Parse the JobDestination ``params`` dict and return the runner's native representation of those params."""
        raise NotImplementedError()

    def _apply_runner_default_destination_params(self, job_destination: JobDestination) -> bool:
        """Seed unset destination params from runner-level ``default_<param>`` values.

        For each ``<param>`` in :attr:`runner_default_destination_params`, resolve
        destination param > runner-level ``default_<param>`` > that spec's default,
        and copy the result onto the destination unless it is ``None``. A
        destination that sets ``<param>`` always wins, including when it sets a
        falsy value.

        Seeded values live on the in-memory :class:`JobDestination` only; they are
        not persisted to ``job.destination_params``, so this is not a suitable
        mechanism for params that must survive job recovery.

        Returns ``True`` if any destination param was populated.
        """
        params = job_destination.params
        updated = False
        for name in self.runner_default_destination_params:
            if name in params:
                # Destination overrides the runner-level default.
                continue
            # Subscript access on runner_params (a defaultdict) so unset keys fall back
            # to the spec defaults defined in runner_param_specs; .get() would bypass
            # __missing__ and yield None instead of the configured default.
            runner_value = self.runner_params[f"default_{name}"]
            if runner_value is not None:
                params[name] = runner_value
                updated = True
        return updated

    def _populate_parameter_defaults(self, job_destination: JobDestination) -> bool:
        """Fill in destination params the runner can supply defaults for.

        Called from :meth:`prepare_job`; idempotent, so runners that do not route
        through ``prepare_job`` may call it directly. Overrides should chain up.

        Returns ``True`` if any destination param was populated.
        """
        return self._apply_runner_default_destination_params(job_destination)

    def prepare_job(
        self,
        job_wrapper: "MinimalJobWrapper",
        include_metadata: bool = False,
        include_work_dir_outputs: bool = True,
        modify_command_for_container: bool = True,
        stream_stdout_stderr: bool = False,
    ):
        """Some sanity checks that all runners' queue_job() methods are likely to want to do"""
        job_id = job_wrapper.get_id_tag()
        job_state = job_wrapper.get_state()
        job_wrapper.runner_command_line = None
        self._populate_parameter_defaults(job_wrapper.job_destination)

        # Make sure the job hasn't been deleted
        if job_state == model.Job.states.DELETED:
            log.debug(f"({job_id}) Job deleted by user before it entered the {self.runner_name} queue")
            if self.app.config.cleanup_job in ("always", "onsuccess"):
                job_wrapper.cleanup()
            return False
        elif job_state != model.Job.states.QUEUED:
            log.info(f"({job_id}) Job is in state {job_state}, skipping execution")
            # cleanup may not be safe in all states
            return False

        # Prepare the job
        try:
            if job_wrapper.prepare() is False:
                # job cache
                return False
            job_wrapper.runner_command_line = self.build_command_line(
                job_wrapper,
                include_metadata=include_metadata,
                include_work_dir_outputs=include_work_dir_outputs,
                modify_command_for_container=modify_command_for_container,
                stream_stdout_stderr=stream_stdout_stderr,
            )
        except (ParameterValueError, ExpressionTemplateError, InsufficientPermissionsException) as e:
            log.info("(%s) job rejected while preparing: %s", job_id, unicodify(e))
            job_wrapper.fail(unicodify(e), exception=False)
            return False
        except Exception as e:
            log.exception("(%s) Failure preparing job", job_id)
            job_wrapper.fail(unicodify(e), exception=True)
            return False

        if not job_wrapper.runner_command_line:
            job_wrapper.finish("", "")
            return False

        return True

    # Runners must override the job handling methods
    def queue_job(self, job_wrapper: "MinimalJobWrapper") -> None:
        raise NotImplementedError()

    def stop_job(self, job_wrapper):
        raise NotImplementedError()

    def recover(self, job: model.Job, job_wrapper: "MinimalJobWrapper") -> None:
        raise NotImplementedError()

    def build_command_line(
        self,
        job_wrapper: "MinimalJobWrapper",
        include_metadata: bool = False,
        include_work_dir_outputs: bool = True,
        modify_command_for_container: bool = True,
        stream_stdout_stderr=False,
    ):
        container = self._find_container(job_wrapper)
        metadata_container = self._get_metadata_container(job_wrapper)
        return build_command(
            self,
            job_wrapper,
            include_metadata=include_metadata,
            include_work_dir_outputs=include_work_dir_outputs,
            modify_command_for_container=modify_command_for_container,
            container=container,
            stream_stdout_stderr=stream_stdout_stderr,
            metadata_container=metadata_container,
        )

    def get_work_dir_outputs(
        self,
        job_wrapper: "MinimalJobWrapper",
        job_working_directory: str | None = None,
        tool_working_directory: str | None = None,
    ):
        """
        Returns list of pairs (source_file, destination) describing path
        to work_dir output file and ultimate destination.
        """
        if tool_working_directory is not None and job_working_directory is not None:
            raise Exception(
                "get_work_dir_outputs called with both a job and tool working directory, only one may be specified"
            )

        if tool_working_directory is None:
            if not job_working_directory:
                job_working_directory = os.path.abspath(job_wrapper.working_directory)
                assert job_working_directory
            tool_working_directory = os.path.join(job_working_directory, "working")

        # Set up dict of dataset id --> output path; output path can be real or
        # false depending on outputs_to_working_directory
        output_paths = {}
        output_extra_paths = {}
        for dataset_path in job_wrapper.job_io.get_output_fnames():
            path = dataset_path.real_path
            if asbool(job_wrapper.get_destination_configuration("outputs_to_working_directory", False)):
                path = dataset_path.false_path
            output_paths[dataset_path.dataset_id] = path
            output_extra_paths[dataset_path.dataset_id] = dataset_path.false_extra_files_path

        output_pairs = []
        # Walk job's output associations to find and use from_work_dir attributes.
        job = job_wrapper.get_job()
        job_tool = job_wrapper.tool
        for joda, dataset in self._walk_dataset_outputs(job):
            if joda and job_tool:
                if dataset.dataset.purged:
                    log.info(
                        "Output dataset %s for job %s purged before job completed, skipping output collection.",
                        joda.name,
                        job.id,
                    )
                    continue
                hda_tool_output = job_tool.find_output_def(joda.name)
                if hda_tool_output and hda_tool_output.from_work_dir:
                    # Copy from working dir to HDA.
                    # TODO: move instead of copy to save time?
                    source_file = os.path.join(tool_working_directory, hda_tool_output.from_work_dir)
                    if hda_tool_output.precreate_directory:
                        # precreate directory, allows using `-d` check to avoid copying data to purged outputs
                        dataset.dataset.create_extra_files_path()
                        output_path = output_extra_paths[dataset.dataset_id]
                        os.makedirs(output_path, exist_ok=True)
                    else:
                        output_path = output_paths[dataset.dataset_id]
                    if in_directory(source_file, tool_working_directory):
                        output_pairs.append((source_file, job_wrapper.get_output_destination(output_path)))
                    else:
                        # Security violation.
                        log.exception(
                            "from_work_dir specified a location not in the working directory: %s, %s",
                            source_file,
                            job_wrapper.working_directory,
                        )
        return output_pairs

    def _walk_dataset_outputs(self, job: model.Job):
        for dataset_assoc in job.output_datasets + job.output_library_datasets:
            assert dataset_assoc.dataset.dataset is not None
            for dataset in (
                dataset_assoc.dataset.dataset.history_associations + dataset_assoc.dataset.dataset.library_associations
            ):
                if isinstance(dataset, model.HistoryDatasetAssociation):
                    stmt = select(model.JobToOutputDatasetAssociation).filter_by(job=job, dataset=dataset).limit(1)
                    joda = self.sa_session.scalars(stmt).first()
                    yield (joda, dataset)
        # TODO: why is this not just something easy like:
        # for dataset_assoc in job.output_datasets + job.output_library_datasets:
        #      yield (dataset_assoc, dataset_assoc.dataset)
        #  I don't understand the reworking it backwards.  -John

    def _verify_celery_config(self):
        if not self.app.config.enable_celery_tasks:
            raise ConfigurationError("Can't request celery metadata without enabling celery tasks")
        celery_conf = self.app.config.celery_conf
        if not celery_conf and not celery_conf["result_backend"]:
            raise ConfigurationError(
                "Celery backend not set. Please set `result_backend` on the `celery_conf` config option."
            )

    def _handle_metadata_externally(self, job_wrapper: "MinimalJobWrapper", resolve_requirements: bool = False):
        """
        Set metadata externally. Used by the Pulsar job runner where this
        shouldn't be attached to command line to execute.
        """
        # run the metadata setting script here
        # this is terminate-able when output dataset/job is deleted
        # so that long running set_meta()s can be canceled without having to reboot the server
        if job_wrapper.get_state() not in [model.Job.states.ERROR, model.Job.states.DELETED]:
            external_metadata_script = job_wrapper.setup_external_metadata(
                output_fnames=job_wrapper.job_io.get_output_fnames(),
                set_extension=True,
                tmp_dir=job_wrapper.working_directory,
                # We don't want to overwrite metadata that was copied over in init_meta(), as per established behavior
                kwds={"overwrite": False},
            )
            metadata_strategy = job_wrapper.metadata_strategy
            if "celery" in metadata_strategy:
                self._verify_celery_config()
                from galaxy.celery.tasks import set_job_metadata

                if self.recovers_finishing_jobs:
                    job_wrapper.change_state(model.Job.states.FINISHING, update_output_states=False)
                # We're synchronously waiting for a task here. This means we have to have a result backend.
                # That is bad practice and also means this can never become part of another task.
                try:
                    log.debug("Dispatching external metadata execution to celery for job: %d", job_wrapper.job_id)
                    set_job_metadata.delay(
                        tool_job_working_directory=job_wrapper.working_directory,
                        job_id=job_wrapper.job_id,
                        extended_metadata_collection="extended" in metadata_strategy,
                    ).get()
                except Exception:
                    log.exception("Metadata task failed")
                    return
            else:
                lib_adjust = GALAXY_LIB_ADJUST_TEMPLATE % job_wrapper.galaxy_lib_dir
                venv = GALAXY_VENV_TEMPLATE % job_wrapper.galaxy_virtual_env
                external_metadata_script = f"{lib_adjust} {venv} {external_metadata_script}"
                if resolve_requirements:
                    set_metadata_tool = self.app.datatypes_registry.set_external_metadata_tool
                    assert set_metadata_tool is not None
                    dependency_shell_commands = set_metadata_tool.build_dependency_shell_commands(
                        job_directory=job_wrapper.working_directory
                    )
                    if dependency_shell_commands:
                        if isinstance(dependency_shell_commands, list):
                            dependency_shell_commands = "&&".join(dependency_shell_commands)
                        external_metadata_script = f"{dependency_shell_commands}&&{external_metadata_script}"
                log.debug(
                    "executing external set_meta script for job %d: %s", job_wrapper.job_id, external_metadata_script
                )
                subprocess.call(
                    args=external_metadata_script,
                    shell=True,
                    cwd=job_wrapper.working_directory,
                    env=os.environ,
                    start_new_session=True,
                )
            log.debug("execution of external set_meta for job %d finished", job_wrapper.job_id)

    def get_job_file(self, job_wrapper: "MinimalJobWrapper", **kwds) -> str:
        job_metrics = job_wrapper.app.job_metrics
        job_instrumenter = job_metrics.job_instrumenters[job_wrapper.job_destination.id]

        env_setup_commands = kwds.get("env_setup_commands", [])
        env_setup_commands.append(job_wrapper.get_env_setup_clause() or "")
        destination = job_wrapper.job_destination
        envs = [*destination.env, *job_wrapper.environment_variables]
        for env in envs:
            env_setup_commands.append(env_to_statement(env))
        command_line = job_wrapper.runner_command_line
        tmp_dir_creation_statement = job_wrapper.tmp_dir_creation_statement
        assert job_wrapper.tool
        options = dict(
            tmp_dir_creation_statement=tmp_dir_creation_statement,
            job_instrumenter=job_instrumenter,
            galaxy_lib=job_wrapper.galaxy_lib_dir,
            galaxy_virtual_env=job_wrapper.galaxy_virtual_env,
            env_setup_commands=env_setup_commands,
            working_directory=os.path.abspath(job_wrapper.working_directory),
            command=command_line,
            shell=job_wrapper.shell,
            preserve_python_environment=job_wrapper.tool.requires_galaxy_python_environment,
        )
        # Additional logging to enable if debugging from_work_dir handling, metadata
        # commands, etc... (or just peak in the job script.)
        job_id = job_wrapper.job_id
        log.debug(f"({job_id}) command is: {command_line}")
        options.update(**kwds)
        return job_script(**options)

    def write_executable_script(self, path: str, contents: str, job_io: DescribesScriptIntegrityChecks) -> None:
        write_script(path, contents, job_io)

    def _find_container(
        self,
        job_wrapper: "MinimalJobWrapper",
        compute_working_directory: str | None = None,
        compute_tool_directory: str | None = None,
        compute_job_directory: str | None = None,
        compute_tmp_directory: str | None = None,
        compute_environment: "ComputeEnvironment | None" = None,
    ):
        job_directory_type: Literal["galaxy", "pulsar"] = "galaxy" if compute_working_directory is None else "pulsar"
        if not compute_working_directory:
            compute_working_directory = job_wrapper.tool_working_directory

        if not compute_job_directory:
            compute_job_directory = job_wrapper.working_directory

        tool = job_wrapper.tool
        assert tool
        if not compute_tool_directory:
            compute_tool_directory = str(tool.tool_dir) if tool.tool_dir is not None else None

        if not compute_tmp_directory:
            compute_tmp_directory = job_wrapper.tmp_directory()

        # The job script exports HOME from the compute environment's home directory,
        # containers must use the same directory.
        home_directory = (compute_environment or job_wrapper).home_directory()

        guest_ports = job_wrapper.guest_ports
        tool_info = ToolInfo(
            tool.containers,
            tool.requirements,
            tool.requires_galaxy_python_environment,
            list(dict.fromkeys([*tool.docker_env_pass_through, *job_wrapper.job_destination.tool_env_names])),
            guest_ports=guest_ports,
            tool_id=tool.id,
            tool_version=tool.version,
            profile=tool.profile,
        )
        job_info = JobInfo(
            working_directory=compute_working_directory,
            tool_directory=compute_tool_directory,
            job_directory=compute_job_directory,
            tmp_directory=compute_tmp_directory,
            home_directory=home_directory,
            tool_environment_sets_home=_tool_environment_sets_home(job_wrapper),
            job_directory_type=job_directory_type,
            output_paths=get_disk_paths(self.app.object_store) if job_directory_type == "galaxy" else set(),
        )

        destination_info = job_wrapper.job_destination.params
        container = self.app.container_finder.find_container(tool_info, destination_info, job_info)
        if container:
            job_wrapper.set_container(container)
        elif job_wrapper.requires_containerization:
            # Checked here rather than in build_command_line so that runners building
            # their own command lines (e.g. Pulsar) enforce it too.
            raise ContainerRequiredException("Failed to find a container when required, contact Galaxy admin.")
        return container

    def _get_metadata_container(
        self,
        job_wrapper,
        job_directory_type: Literal["galaxy", "pulsar"] = "galaxy",
        working_directory: str | None = None,
    ):
        destination_info = job_wrapper.job_destination.params
        if destination_info.get("metadata_config", {}).get("containerize"):
            image = destination_info["metadata_config"].get(
                "image", f"quay.io/galaxyproject/galaxy-job-execution:{VERSION}"
            )
            container_type = destination_info["metadata_config"].get("engine", "docker")
            tool_info = ToolInfo(
                [ContainerDescription(image, type=container_type)],
                [],
                False,
                [],
                guest_ports=None,
                tool_id="__SET_METADATA__",
                tool_version=VERSION,
                profile=float(VERSION_MAJOR),
            )
            job_info = JobInfo(
                working_directory=working_directory or job_wrapper.working_directory,
                tool_directory=None,
                job_directory=working_directory or job_wrapper.working_directory,
                tmp_directory=None,
                home_directory=None,
                job_directory_type=job_directory_type,
                job_type="epilog",
                output_paths=get_disk_paths(self.app.object_store) if job_directory_type == "galaxy" else set(),
            )

            container = self.app.container_finder.find_container(tool_info, destination_info, job_info)
            if container is None:
                raise ConfigurationError(
                    f"Cannot resolve metadata container {image!r} using {container_type!r}. "
                    "Check that the container engine is enabled and the destination's container resolvers "
                    "can resolve the metadata image. Disable metadata_config.containerize to use host metadata."
                )
            return container

    def _handle_runner_state(self, runner_state, job_state: "JobState"):
        try:
            for handler in self.runner_state_handlers.get(runner_state, []):
                handler(self.app, self, job_state)
                if job_state.runner_state_handled:
                    break
        except Exception:
            log.exception("Caught exception in runner state handler")

    def fail_job(
        self,
        job_state: "JobState",
        exception: bool = False,
        message: str = "Job failed",
        full_status: dict[str, Any] | None = None,
    ) -> None:
        job = job_state.job_wrapper.get_job()
        if job_state.stop_job and job.state != model.Job.states.NEW:
            self.stop_job(job_state.job_wrapper)
        job_state.job_wrapper.reclaim_ownership()
        self._handle_runner_state("failure", job_state)
        # Not convinced this is the best way to indicate this state, but
        # something necessary
        if not job_state.runner_state_handled:
            # full_status currently only passed in pulsar runner,
            # but might be useful for other runners in the future.
            full_status = full_status or {}
            fail_message = getattr(job_state, "fail_message", message)
            job_state.job_wrapper.fail(
                fail_message,
                tool_stdout=full_status.get("stdout"),
                tool_stderr=full_status.get("stderr"),
                exit_code=full_status.get("returncode"),
                job_stdout=full_status.get("job_stdout"),
                job_stderr=full_status.get("job_stderr"),
                exception=exception,
                job_metrics_directory=self._fail_job_metrics_directory(job_state.job_wrapper),
            )

    def _fail_job_metrics_directory(self, job_wrapper: "MinimalJobWrapper") -> str | None:
        """Where a failed job's metrics are collected from, ``None`` for the job's working directory."""
        return None

    def mark_as_resubmitted(self, job_state: "JobState", info: str | None = None):
        job_state.job_wrapper.mark_as_resubmitted(info=info)
        if not self.app.config.track_jobs_in_database:
            assert self.app.job_manager.job_handler.dispatcher
            job_state.job_wrapper.change_state(model.Job.states.QUEUED)
            self.app.job_manager.job_handler.dispatcher.put(job_state.job_wrapper)

    def _job_io_for_db(self, stream):
        return shrink_stream_by_size(
            stream, DATABASE_MAX_STRING_SIZE, join_by="\n..\n", left_larger=True, beginning_on_size_error=True
        )

    def _read_remote_tool_eval_error(self, job_wrapper) -> dict[str, str] | None:
        error_path = os.path.join(
            job_wrapper.working_directory, "metadata", "outputs_populated", "remote_tool_eval_error.json"
        )
        try:
            with open(error_path) as error_file:
                error = json.load(error_file)
            return {"message": str(error["message"]), "traceback": str(error["traceback"])}
        except FileNotFoundError:
            return None
        except Exception:
            log.exception("(%s) Failed to read remote tool evaluation error", job_wrapper.get_id_tag())
            return None

    def _resubmit_for_detected_state(self, job_state: "JobState", check_output_detected_state: str) -> bool:
        """Offer a job whose tool output indicates failure to the resubmit handler, returns whether it handled the job."""
        if check_output_detected_state == DETECTED_JOB_STATE.OK:
            return False
        job_state.runner_state = (
            JobState.runner_states.MEMORY_LIMIT_REACHED
            if check_output_detected_state == DETECTED_JOB_STATE.OUT_OF_MEMORY_ERROR
            else JobState.runner_states.TOOL_DETECT_ERROR
        )
        self._handle_runner_state("failure", job_state)
        return job_state.runner_state_handled

    def _finish_or_resubmit_job(self, job_state: "JobState", job_stdout, job_stderr, job_id=None, external_job_id=None):
        job_wrapper = job_state.job_wrapper
        try:
            job = job_state.job_wrapper.get_job()
            if job_id is None:
                job_id = job.get_id_tag()
            if external_job_id is None:
                external_job_id = job.get_job_runner_external_id()
            exit_code = job_state.read_exit_code()

            outputs_directory = os.path.join(job_wrapper.working_directory, "outputs")
            if not os.path.exists(outputs_directory):
                outputs_directory = job_wrapper.working_directory

            tool_streams = {"stdout": "", "stderr": ""}
            stdio_errors: list[StdioReadErrorJobMessage] = []
            cancelled = False
            for stream in tool_streams:
                path = os.path.join(outputs_directory, f"tool_{stream}")
                try:
                    with open(path, "rb") as stream_file:
                        tool_streams[stream] = self._job_io_for_db(stream_file)
                except OSError as exc:
                    if isinstance(exc, FileNotFoundError) and job.state in (
                        model.Job.states.DELETING,
                        model.Job.states.DELETED,
                    ):
                        # Cancellation can prevent the tool streams from being created.
                        cancelled = True
                        continue
                    desc = f"Job failed because the tool {stream} file could not be read: {exc.strerror or type(exc).__name__}"
                    stdio_errors.append(
                        StdioReadErrorJobMessage(
                            type="stdio_read_error",
                            stream=stream,
                            errno=exc.errno,
                            desc=desc,
                            error_level=StdioErrorLevel.FATAL,
                        )
                    )
                    log.warning("(%s/%s) %s (%s)", job_id, external_job_id, desc, path)
            tool_stdout = tool_streams["stdout"]
            tool_stderr = tool_streams["stderr"] or ("Job cancelled" if cancelled else "")
            eval_error = None
            if any(error["errno"] == errno.ENOENT for error in stdio_errors):
                # When remote_tool_eval.py fails the tool never runs, so its streams are never written.
                eval_error = self._read_remote_tool_eval_error(job_wrapper)

            check_output_detected_state = job_wrapper.check_tool_output(
                tool_stdout,
                tool_stderr,
                tool_exit_code=exit_code,
                job=job,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
            )
            if stdio_errors:
                # check_tool_output replaces job_messages, so append collection errors afterwards.
                job.job_messages = [*(job.job_messages or []), *stdio_errors]
                if check_output_detected_state == DETECTED_JOB_STATE.OK:
                    check_output_detected_state = DETECTED_JOB_STATE.GENERIC_ERROR
            job_ok = check_output_detected_state == DETECTED_JOB_STATE.OK

            # clean up the job files
            cleanup_job = job_state.job_wrapper.cleanup_job
            if cleanup_job == "always" or (job_ok and cleanup_job == "onsuccess"):
                job_state.cleanup()

            # Flush with streams...
            self.sa_session.add(job)
            self.sa_session.commit()

            if self._resubmit_for_detected_state(job_state, check_output_detected_state):
                # Was resubmitted or something - I think we are done with it.
                return

            if stdio_errors:
                # Finishing may require metadata that was never produced. Fail with the
                # collected diagnostics before another collection error can obscure them.
                if eval_error:
                    message = f"Galaxy failed to prepare this job, so the tool was not run: {eval_error['message']}"
                    # fail() refreshes the job, so persist the traceback first.
                    job.traceback = eval_error["traceback"]
                    self.sa_session.add(job)
                    self.sa_session.commit()
                else:
                    message = "\n".join(error["desc"] for error in stdio_errors if error["desc"])
                job_wrapper.fail(
                    message,
                    tool_stdout=tool_stdout,
                    tool_stderr=tool_stderr,
                    exit_code=exit_code,
                    job_stdout=job_stdout,
                    job_stderr=job_stderr,
                )
                return

            job_wrapper.finish(
                tool_stdout,
                tool_stderr,
                exit_code,
                check_output_detected_state=check_output_detected_state,
                job_stdout=job_stdout,
                job_stderr=job_stderr,
            )
        except Exception:
            log.exception(f"({job_id or ''}/{external_job_id or ''}) Job wrapper finish method failed")
            job_wrapper.fail("Unable to finish job", exception=True)


class JobState:
    """
    Encapsulate state of jobs.
    """

    runner_states = runner_states

    def __init__(self, job_wrapper: "MinimalJobWrapper", job_destination: JobDestination) -> None:
        self.runner_state_handled = False
        self.job_wrapper = job_wrapper
        self.job_destination = job_destination
        self.runner_state = None
        self.redact_email_in_job_name = True
        self._exit_code_file = None
        self.stop_job = True
        if self.job_wrapper:
            self.redact_email_in_job_name = self.job_wrapper.app.config.redact_email_in_job_name

        self.cleanup_file_attributes = ["job_file", "output_file", "error_file", "exit_code_file"]

    @property
    def exit_code_file(self) -> str:
        return self._exit_code_file or default_exit_code_file(
            self.job_wrapper.working_directory, self.job_wrapper.get_id_tag()
        )

    def set_defaults(self, files_dir):
        if self.job_wrapper is not None:
            id_tag = self.job_wrapper.get_id_tag()
            if files_dir is not None:
                self.job_file = JobState.default_job_file(files_dir, id_tag)
                self.output_file = os.path.join(files_dir, f"galaxy_{id_tag}.o")
                self.error_file = os.path.join(files_dir, f"galaxy_{id_tag}.e")
            job_name = f"g{id_tag}"
            if self.job_wrapper.tool.old_id:
                job_name += f"_{self.job_wrapper.tool.old_id}"
            if not self.redact_email_in_job_name and self.job_wrapper.user:
                job_name += f"_{self.job_wrapper.user}"
            self.job_name = "".join(x if x in (f"{string.ascii_letters + string.digits}_") else "_" for x in job_name)

    @staticmethod
    def default_job_file(files_dir, id_tag):
        return os.path.join(files_dir, f"galaxy_{id_tag}.sh")

    def read_exit_code(self):
        return read_exit_code_from(self.exit_code_file, self.job_wrapper.get_id_tag())

    def cleanup(self):
        for file in [getattr(self, a) for a in self.cleanup_file_attributes if hasattr(self, a)]:
            try:
                os.unlink(file)
            except Exception as e:
                # TODO: Move this prefix stuff to a method so we don't have dispatch on attributes we may or may
                # not have.
                if not hasattr(self, "job_id"):
                    prefix = f"({self.job_wrapper.get_id_tag()})"
                else:
                    prefix = f"({self.job_wrapper.get_id_tag()}/{self.job_id})"
                log.debug(f"{prefix} Unable to cleanup {file}: {unicodify(e)}")


def stop_interactive_tool_at_walltime(job_state: JobState) -> bool:
    """Mark an interactive tool session the cluster ended at its walltime as stopped, returns whether it did.

    Most sessions end at the walltime rather than by their user stopping them, so they are finished
    like a user stop instead of being failed or resubmitted.
    """
    job_wrapper = job_state.job_wrapper
    tool = job_wrapper.tool
    if job_state.runner_state != runner_states.WALLTIME_REACHED or not (tool and tool.produces_entry_points):
        return False
    if job_wrapper.get_state() in model.Job.finished_states:
        return False
    job = job_wrapper.get_job()
    # Users see why a job ended in its outputs' info, which finishing the job keeps.
    for output in job.output_datasets + job.output_library_datasets:
        output.dataset.info = INTERACTIVE_TOOL_WALLTIME_MESSAGE
    # Like a user stop, leave the outputs' states alone until the job is finished.
    job_wrapper.change_state(
        model.Job.states.STOPPED, info=INTERACTIVE_TOOL_WALLTIME_MESSAGE, job=job, update_output_states=False
    )
    # An error while finishing the job must not be offered to resubmission rules for the walltime.
    job_state.runner_state = None
    return True


class AsynchronousJobState(JobState):
    """
    Encapsulate the state of an asynchronous job, this should be subclassed as
    needed for various job runners to capture additional information needed
    to communicate with distributed resource manager.
    """

    old_state: Union["JobStateEnum", None]

    def __init__(
        self,
        job_wrapper: "MinimalJobWrapper",
        job_destination: JobDestination,
        *,
        files_dir=None,
        job_id: str | None = None,
        job_file=None,
        output_file=None,
        error_file=None,
        exit_code_file=None,
        job_name=None,
    ) -> None:
        super().__init__(job_wrapper, job_destination)
        self.old_state = None
        self._running = False
        self.check_count = 0
        self.start_time: datetime.datetime | None = None

        # job_id is the DRM's job id, not the Galaxy job id
        self.job_id = job_id

        self.job_file = job_file
        self.output_file = output_file
        self.error_file = error_file
        if exit_code_file:
            self._exit_code_file = exit_code_file
        self.job_name = job_name

        self.set_defaults(files_dir)

    @property
    def running(self) -> bool:
        return self._running

    @running.setter
    def running(self, is_running: bool) -> None:
        self._running = is_running
        # This will be invalid for job recovery
        if self.start_time is None:
            self.start_time = datetime.datetime.now()

    def check_limits(self, runtime=None):
        limit_state = None
        if self.job_wrapper.has_limits():
            self.check_count += 1
            if self.running and (self.check_count % 20 == 0):
                if runtime is None:
                    runtime = datetime.datetime.now() - (self.start_time or datetime.datetime.now())
                self.check_count = 0
                limit_state = self.job_wrapper.check_limits(runtime=runtime)
        if limit_state is not None:
            # Set up the job for failure, but the runner will do the actual work
            self.runner_state, self.fail_message = limit_state
            self.stop_job = True
            return True
        return False

    def register_cleanup_file_attribute(self, attribute):
        if attribute not in self.cleanup_file_attributes:
            self.cleanup_file_attributes.append(attribute)

    def init_job_stream_files(self):
        """For runners that don't create explicit job scripts - create job stream files."""
        with open(self.output_file, "w"):
            pass
        with open(self.error_file, "w"):
            pass


T = TypeVar("T", bound=AsynchronousJobState)


class AsynchronousJobRunner(BaseJobRunner, Monitors, Generic[T]):
    """Parent class for any job runner that runs jobs asynchronously (e.g. via
    a distributed resource manager).  Provides general methods for having a
    thread to monitor the state of asynchronous jobs and submitting those jobs
    to the correct methods (queue, finish, cleanup) at appropriate times..
    """

    monitor_queue: Queue[T]
    watched: list[T]
    always_handle_metadata_externally = False

    def __init__(self, app: "GalaxyManagerApplication", nworkers: int, **kwargs) -> None:
        super().__init__(app, nworkers, **kwargs)
        # 'watched' and 'queue' are both used to keep track of jobs to watch.
        # 'queue' is used to add new watched jobs, and can be called from
        # any thread (usually by the 'queue_job' method). 'watched' must only
        # be modified by the monitor thread, which will move items from 'queue'
        # to 'watched' and then manage the watched jobs.
        self.watched = []
        self.monitor_queue = Queue()

    def _init_monitor_thread(self):
        name = f"{self.runner_name}.monitor_thread"
        super()._init_monitor_thread(name=name, target=self.monitor, start=True, config=self.app.config)

    def handle_stop(self):
        # DRMAA and SGE runners should override this and disconnect.
        pass

    def monitor(self):
        """
        Watches jobs currently in the monitor queue and deals with state
        changes (queued to running) and job completion.
        """
        while True:
            # Take any new watched jobs and put them on the monitor list
            try:
                while True:
                    async_job_state = self.monitor_queue.get_nowait()
                    if async_job_state is STOP_SIGNAL:
                        # TODO: This is where any cleanup would occur
                        self.handle_stop()
                        return
                    self.watched.append(async_job_state)
            except Empty:
                pass
            # Ideally we'd construct a sqlalchemy session now and pass it into `check_watched_items`
            # and have that be the only session being used. The next best thing is to scope
            # the session and discard it after each check_watched_item loop
            scoped_id = str(uuid.uuid4())
            self.app.model.set_request_id(scoped_id)
            # Iterate over the list of watched jobs and check state
            try:
                check_database_connection(self.sa_session)
                self.check_watched_items()
            except Exception:
                log.exception("Unhandled exception checking active jobs")
            finally:
                self.app.model.unset_request_id(scoped_id)
            # Sleep a bit before the next state check
            time.sleep(self.monitor_sleep_time)

    @property
    def monitor_sleep_time(self):
        return self.app.config.job_runner_monitor_sleep

    def monitor_job(self, job_state: T) -> None:
        self.monitor_queue.put(job_state)

    def shutdown(self):
        """Attempts to gracefully shut down the monitor thread"""
        log.info(f"{self.runner_name}: Sending stop signal to monitor thread")
        self.monitor_queue.put(STOP_SIGNAL)
        # Call the parent's shutdown method to stop workers
        self.shutdown_monitor()
        super().shutdown()

    def check_watched_items(self) -> None:
        """
        This method is responsible for iterating over self.watched and handling
        state changes and updating self.watched with a new list of watched job
        states. Subclasses can opt to override this directly (as older job runners will
        initially) or just override check_watched_item and allow the list processing to
        reuse the logic here.
        """
        new_watched = []
        for async_job_state in self.watched:
            new_async_job_state = self.check_watched_item(async_job_state)
            if new_async_job_state:
                new_watched.append(new_async_job_state)
        self.watched = new_watched

    # Subclasses should implement this unless they override check_watched_items all together.
    def check_watched_item(self, job_state: T) -> T | None:
        raise NotImplementedError()

    def _collect_job_output(self, job_id: int, external_job_id: str | None, job_state: JobState):
        # wait for the files to appear
        which_try = 0
        collect_output_success = True
        while which_try < self.app.config.retry_job_output_collection + 1:
            try:
                with open(job_state.output_file, "rb") as stdout_file, open(job_state.error_file, "rb") as stderr_file:
                    stdout = self._job_io_for_db(stdout_file)
                    stderr = self._job_io_for_db(stderr_file)
                break
            except Exception as e:
                if which_try == self.app.config.retry_job_output_collection:
                    stdout = ""
                    stderr = job_state.runner_states.JOB_OUTPUT_NOT_RETURNED_FROM_CLUSTER
                    log.error("(%s/%s) %s: %s", job_id, external_job_id, stderr, unicodify(e))
                    collect_output_success = False
                else:
                    time.sleep(1)
                which_try += 1
        return collect_output_success, stdout, stderr

    def finish_job(self, job_state: T) -> None:
        """Handle external metadata (if needed), then call _finish_job."""
        external_metadata = self.always_handle_metadata_externally or not asbool(
            job_state.job_wrapper.job_destination.params.get("embed_metadata_in_job", True)
        )
        if external_metadata:
            self._handle_metadata_externally(job_state.job_wrapper, resolve_requirements=True)
        self._finish_job(job_state)

    def _finish_job(self, job_state: T) -> None:
        """
        Get the output/error for a finished job, pass to `job_wrapper.finish`
        and cleanup all the job's temporary files.
        Subclasses override this for post-metadata work.
        """
        galaxy_id_tag = job_state.job_wrapper.get_id_tag()
        external_job_id = job_state.job_id

        # To ensure that files below are readable, ownership must be reclaimed first
        job_state.job_wrapper.reclaim_ownership()

        collect_output_success, stdout, stderr = self._collect_job_output(galaxy_id_tag, external_job_id, job_state)

        if not collect_output_success:
            job_state.fail_message = stderr
            job_state.runner_state = job_state.runner_states.JOB_OUTPUT_NOT_RETURNED_FROM_CLUSTER
            self.mark_as_failed(job_state)
            return

        self._finish_or_resubmit_job(job_state, stdout, stderr, job_id=galaxy_id_tag, external_job_id=external_job_id)

    def mark_as_finished(self, job_state):
        self.work_queue.put((self.finish_job, job_state))

    def mark_as_failed(self, job_state):
        self.work_queue.put((self.fail_job, job_state))
