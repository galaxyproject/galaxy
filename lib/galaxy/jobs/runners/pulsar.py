"""Job runner used to execute Galaxy jobs through Pulsar.

More information on Pulsar can be found at https://pulsar.readthedocs.io/ .
"""

import copy
import errno
import logging
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from functools import partial
from time import (
    sleep,
    time,
)
from typing import (
    Any,
    Optional,
    TYPE_CHECKING,
    TypeGuard,
)

import pulsar.core
import yaml
from packaging.version import Version
from pulsar.client.action_mapper import (
    BaseRemoteTransferAction,
    path_type,
)
from pulsar.client.coexecution_manager import build_client_manager
from pulsar.client.destination import url_to_destination_params
from pulsar.client.exceptions import PulsarClientTransportError
from pulsar.client.path_mapper import PathMapper
from pulsar.client.staging import (
    DEFAULT_DYNAMIC_COLLECTION_PATTERN,
    EXTENDED_METADATA_DYNAMIC_COLLECTION_PATTERN,
)
from pulsar.client.staging.down import finish_job as pulsar_finish_job
from pulsar.client.staging.inputs import (
    CLIENT_INPUT_PATH_TYPES,
    ClientInput,
    ClientInputs,
)
from pulsar.client.staging.models import (
    ClientJobDescription,
    ClientOutputs,
    PulsarOutputs,
)
from pulsar.client.staging.up import submit_job as pulsar_submit_job
from pulsar.managers.stateful import ACTIVE_STATUS_DIRECTORIES
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import scoped_session

from galaxy import model
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    ConfigurationError,
    InsufficientPermissionsException,
)
from galaxy.job_execution.compute_environment import (
    ComputeEnvironment,
    dataset_path_to_extra_path,
)
from galaxy.job_execution.datasets import DatasetPath
from galaxy.job_metrics.instrumenters import INSTRUMENT_FILE_PREFIX
from galaxy.job_metrics.instrumenters.pulsar import PulsarPlugin
from galaxy.jobs.command_factory import build_command
from galaxy.jobs.handler import JobHandlerQueue
from galaxy.jobs.job_destination import JobDestination
from galaxy.jobs.runners import (
    AsynchronousJobRunner,
    AsynchronousJobState,
    ContainerRequiredException,
    JobState,
    stop_interactive_tool_at_walltime,
)
from galaxy.jobs.runners.runner_state_definitions import RUNNER_STATE_DEFINITIONS
from galaxy.managers.job_object_staging import (
    input_url,
    INPUT_URL_LIFETIME_SECONDS,
)
from galaxy.managers.job_output_staging import (
    output_targets_url,
    OUTPUT_TARGETS_URL_LIFETIME_SECONDS,
)
from galaxy.model.store.discover import safe_path_from_directory
from galaxy.tool_util.deps import dependencies
from galaxy.tool_util.deps.container_classes import (
    Container,
    requires_dependency_resolution,
)
from galaxy.tool_util.parser.interface import RequiredFiles
from galaxy.tool_util.parser.output_collection_def import FilePatternDatasetCollectionDescription
from galaxy.tool_util.parser.output_objects import ToolOutput
from galaxy.tool_util.runtime_environment import RUNTIME_ENVIRONMENT_WARNING_FILE
from galaxy.tools.parameters.basic import ParameterValueError
from galaxy.util import (
    galaxy_directory,
    specs,
    string_as_bool_or_none,
    unicodify,
)

if TYPE_CHECKING:
    from pulsar.client.client import BaseJobClient

    from galaxy.jobs import MinimalJobWrapper
    from galaxy.tools import Tool

log = logging.getLogger(__name__)

__all__ = (
    "PulsarLegacyJobRunner",
    "PulsarRESTJobRunner",
    "PulsarMQJobRunner",
    "PulsarEmbeddedJobRunner",
    "PulsarEmbeddedMQJobRunner",
)

MINIMUM_PULSAR_VERSIONS = {
    "_default_": Version("0.7.0.dev3"),
    "remote_metadata": Version("0.8.0"),
    "remote_container_handling": Version("0.9.1.dev0"),  # probably 0.10 ultimately?
    "dataset_collector_descriptions": Version("0.15.13.dev0"),  # Support for directory-aware pattern matching
    "object_store_staging_redirect": Version("0.15.16"),  # curl transport follows redirects
    "object_store_staging_outputs": Version("0.16.6.dev1"),  # uploads outputs to targets Galaxy issues
}
OBJECT_STORE_STAGING_MODES = ("stream", "redirect")
# File actions that fetch an input from its URL rather than its path on Galaxy.
URL_FILE_ACTIONS = ("remote_transfer", "remote_transfer_tus")

NO_REMOTE_GALAXY_FOR_METADATA_MESSAGE = "Pulsar misconfiguration - Pulsar client configured to set metadata remotely, but remote Pulsar isn't properly configured with a galaxy_home directory."
NO_REMOTE_DATATYPES_CONFIG = "Pulsar client is configured to use remote datatypes configuration when setting metadata externally, but Pulsar is not configured with this information. Defaulting to datatypes_conf.xml."
GENERIC_REMOTE_ERROR = "Failed to communicate with remote job server."
FAILED_REMOTE_ERROR = "Remote job server indicated a problem running or monitoring this job."
LOST_REMOTE_ERROR = "Remote job server could not determine this job's state."
MISSING_EXIT_CODE_REMOTE_ERROR = (
    "Remote job server did not report an exit code for this job, "
    "the job script probably failed before or while running the tool."
)

# The files a job script writes its metrics to, in the job's metadata directory.
JOB_METRICS_FILE_PATTERN = f"{re.escape(INSTRUMENT_FILE_PREFIX)}_.*"

# Begins each error a user sees for a destination that cannot run their job as configured.
MISCONFIGURED_ERROR = "Galaxy is misconfigured, please contact administrator."
UPGRADE_PULSAR_ERROR = f"{MISCONFIGURED_ERROR} The target Pulsar server is unsupported, this version of Galaxy requires Pulsar version %s or newer."
OUTDATED_PULSAR_REMOTE_ERROR = f"{MISCONFIGURED_ERROR} The Pulsar server that ran this job could not return its outputs, this requires Pulsar version %s or newer."


def _job_metrics_directory(job_wrapper: "MinimalJobWrapper") -> str:
    return os.path.join(job_wrapper.working_directory, "metadata")


def _tool_provided_metadata_client_outputs(
    tool: "Tool", tool_working_directory: str
) -> tuple[str | None, list[dict[str, str]]]:
    if not tool.uses_tool_provided_metadata:
        return None, []
    safe_path_from_directory(tool.provided_metadata_file, tool_working_directory)
    dynamic_output = re.escape(tool.provided_metadata_file)
    dynamic_file_sources = [
        {
            "path": tool.provided_metadata_file,
            "type": "galaxy" if tool.provided_metadata_style == "default" else "legacy_galaxy",
        }
    ]
    return dynamic_output, dynamic_file_sources


def effective_dependency_resolution(destination_params: dict[str, Any], container: Container | None) -> str:
    dependency_resolution: str = destination_params.get("dependency_resolution", "remote")
    if dependency_resolution not in ["none", "local", "remote"]:
        raise Exception(f"Unknown dependency_resolution value encountered {dependency_resolution}")
    if container and not requires_dependency_resolution(container) and dependency_resolution != "none":
        log.debug(
            "Ignoring dependency_resolution '%s', container '%s' does not resolve dependencies",
            dependency_resolution,
            container.container_id,
        )
        return "none"
    return dependency_resolution


# Is there a good way to infer some default for this? Can only use
# url_for from web threads. https://gist.github.com/jmchilton/9098762
DEFAULT_GALAXY_URL = "http://localhost:8080"
# With these file actions Pulsar transfers files through the job files API, authorized by the job key.
JOB_FILES_API_FILE_ACTIONS = ("remote_transfer", "remote_transfer_tus")

PULSAR_PARAM_SPECS = dict(
    transport=dict(map=specs.to_str_or_none, valid=specs.is_in("urllib", "curl", None), default=None),
    transport_timeout=dict(
        map=lambda val: None if val == "None" else int(val),
        default=None,
    ),
    cache=dict(
        map=specs.to_bool_or_none,
        default=None,
    ),
    remote_container_handling=dict(
        map=specs.to_bool,
        default=False,
    ),
    amqp_url=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    amqp_key_prefix=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    galaxy_url=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    secret=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    pulsar_config=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    pulsar_app_config=dict(
        default=None,
    ),
    manager=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    persistence_directory=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    amqp_acknowledge=dict(map=specs.to_bool_or_none, default=None),
    amqp_ack_republish_time=dict(
        map=lambda val: None if val == "None" else int(val),
        default=None,
    ),
    amqp_consumer_timeout=dict(
        map=lambda val: None if val == "None" else float(val),
        default=None,
    ),
    amqp_connect_ssl_ca_certs=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    amqp_connect_ssl_keyfile=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    amqp_connect_ssl_certfile=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    amqp_connect_ssl_cert_reqs=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    # https://kombu.readthedocs.io/en/latest/reference/kombu.html#kombu.Producer.publish
    amqp_publish_retry=dict(
        map=specs.to_bool,
        default=False,
    ),
    amqp_publish_priority=dict(
        map=int,
        valid=lambda x: 0 <= x and x <= 9,
        default=0,
    ),
    # https://kombu.readthedocs.io/en/latest/reference/kombu.html#kombu.Exchange.delivery_mode
    amqp_publish_delivery_mode=dict(
        map=str,
        valid=specs.is_in("transient", "persistent"),
        default="persistent",
    ),
    amqp_publish_retry_max_retries=dict(
        map=int,
        default=None,
    ),
    amqp_publish_retry_interval_start=dict(
        map=int,
        default=None,
    ),
    amqp_publish_retry_interval_step=dict(
        map=int,
        default=None,
    ),
    amqp_publish_retry_interval_max=dict(
        map=int,
        default=None,
    ),
    relay_url=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    relay_username=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    relay_password=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    relay_topic_prefix=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
    # Runner-level default for the ``custom_vm_image`` destination param. See
    # ``BaseJobRunner.runner_default_destination_params``; lets the image be set
    # once on the runner instead of on every GCP Batch destination.
    default_custom_vm_image=dict(
        map=specs.to_str_or_none,
        default=None,
    ),
)


EMBEDDED_PULSAR_PERSISTENCE_DIRECTORY = "pulsar_persisted_data"
SERVER_NAME_PLACEHOLDER = "{server_name}"
ACTIVE_JOB_INDEX_SUFFIXES = tuple(f"-{name}" for name in ACTIVE_STATUS_DIRECTORIES.values())


def active_job_index_entries(directory: str) -> list[str]:
    """Paths of the Pulsar active job index entries (``<manager>-<status>/<job id>``) directly in ``directory``."""
    if not os.path.isdir(directory):
        return []
    entries: list[str] = []
    for name in sorted(os.listdir(directory)):
        index_directory = os.path.join(directory, name)
        if name.endswith(ACTIVE_JOB_INDEX_SUFFIXES) and os.path.isdir(index_directory):
            entries.extend(os.path.join(index_directory, job_id) for job_id in sorted(os.listdir(index_directory)))
    return entries


@dataclass
class PersistenceEntryMigration:
    entry: str
    destination: str | None
    reason: str | None = None


def _job_for_pulsar_job_id(session: scoped_session, pulsar_job_id: str) -> model.Job | None:
    """Galaxy job for a Pulsar job id assigned with ``assign_ids`` ``galaxy`` (the default) or ``uuid``."""
    if pulsar_job_id.isdigit():
        return session.get(model.Job, int(pulsar_job_id))
    stmt = select(model.Job).filter(model.Job.job_runner_external_id == pulsar_job_id).limit(1)
    return session.execute(stmt).scalar_one_or_none()


def migrate_embedded_pulsar_persistence(
    session: scoped_session, source: str, target: str, dry_run: bool = False
) -> list[PersistenceEntryMigration]:
    """Move the Pulsar active job index entries in ``source`` to the directory of each job's handler.

    ``target`` contains ``{server_name}``, which is replaced with the handler of the entry's Galaxy job.
    Entries whose job does not exist, has no handler or is in a terminal state are left in place.
    """
    if SERVER_NAME_PLACEHOLDER not in target:
        raise ValueError(f"Target directory [{target}] must contain {SERVER_NAME_PLACEHOLDER}")
    migrations = []
    for entry in active_job_index_entries(source):
        job_id = os.path.basename(entry)
        job = _job_for_pulsar_job_id(session, job_id)
        if job is None:
            migrations.append(PersistenceEntryMigration(entry, None, "no Galaxy job with this id"))
        elif not job.handler:
            migrations.append(PersistenceEntryMigration(entry, None, "job has no handler"))
        elif job.state in model.Job.terminal_states:
            migrations.append(PersistenceEntryMigration(entry, None, f"job is {job.state}"))
        else:
            index_name = os.path.basename(os.path.dirname(entry))
            destination = os.path.join(target.replace(SERVER_NAME_PLACEHOLDER, job.handler), index_name, job_id)
            if not dry_run:
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                shutil.move(entry, destination)
            migrations.append(PersistenceEntryMigration(entry, destination))
    return migrations


# A reason this Galaxy has no definition for, e.g. from a newer Pulsar server, is still
# offered to resubmit conditions, but it has to at least look like a reason.
REMOTE_RUNNER_STATE = re.compile(r"[a-z][a-z0-9_]*")
PARAMETER_SPECIFICATION_REQUIRED = object()
PARAMETER_SPECIFICATION_IGNORED = object()


@dataclass
class PulsarFinishJobResult:
    tool_stdout: str | None
    tool_stderr: str | None
    exit_code: int | None
    job_stdout: str | None
    job_stderr: str | None
    remote_metadata_directory: str | None
    job_metrics_directory: str


class PulsarJobRunner(AsynchronousJobRunner[AsynchronousJobState]):
    """Base class for pulsar job runners."""

    start_methods = ["_init_worker_threads", "_init_client_manager", "_monitor"]
    runner_name = "PulsarJobRunner"
    default_build_pulsar_app = False
    use_mq = False
    poll = True
    recovers_finishing_jobs = True
    client_manager_kwargs: dict[str, Any] = {}

    def __init__(self, app, nworkers, **kwds):
        """Start the job runner."""
        super().__init__(app, nworkers, runner_param_specs=PULSAR_PARAM_SPECS, **kwds)
        galaxy_url = self.runner_params.galaxy_url
        if not galaxy_url:
            galaxy_url = app.config.galaxy_infrastructure_url
        if galaxy_url:
            galaxy_url = galaxy_url.rstrip("/")
        self.galaxy_url = galaxy_url
        # Galaxy job ids with a staged failure queued or running, a repeated failed status
        # (e.g. a redelivered message) must not stage and fail them again.
        self._staged_failures: set[int] = set()
        self._staged_failures_lock = threading.Lock()

    def _monitor(self):
        if self.use_mq:
            # This is a message queue driven runner, don't monitor
            # just setup required callback.
            self.client_manager.ensure_has_status_update_callback(self.__async_update)
            self.client_manager.ensure_has_ack_consumers()

        if self.poll:
            self._init_monitor_thread()
        else:
            self._init_noop_monitor()

    def _init_client_manager(self):
        pulsar_conf = self.runner_params.get("pulsar_app_config", None)
        pulsar_conf_file = None
        if pulsar_conf is None:
            pulsar_conf_file = self.runner_params.get("pulsar_config", None)
        self.__init_pulsar_app(pulsar_conf, pulsar_conf_file)

        client_manager_kwargs = self._pulsar_client_manager_args()
        if self.pulsar_app is not None:
            client_manager_kwargs["pulsar_app"] = self.pulsar_app
        self.client_manager = build_client_manager(**client_manager_kwargs)

    def _pulsar_client_manager_args(self):
        """Most connection parameters can be specified as environment parameters, but...

        ... global parameters about message queues, what Pulsar client to use, etc... must
        be specified as runner parameters. This method returns a configuration based
        on the runner parameters that is ready for Pulsar's build_client_manager.
        """
        client_manager_kwargs = self.client_manager_kwargs.copy()
        for kwd in "manager", "cache", "transport", "persistence_directory":
            client_manager_kwargs[kwd] = self.runner_params[kwd]

        for kwd in self.runner_params.keys():
            if kwd.startswith("amqp_") or kwd.startswith("transport_") or kwd.startswith("relay_"):
                client_manager_kwargs[kwd] = self.runner_params[kwd]

        return client_manager_kwargs

    def __init_pulsar_app(self, conf, pulsar_conf_path):
        if conf is None and pulsar_conf_path is None and not self.default_build_pulsar_app:
            self.pulsar_app = None
            return
        if conf is None:
            conf = {}
            if pulsar_conf_path is None:
                log.info("Creating a Pulsar app with default configuration (no pulsar_conf specified).")
            else:
                log.info(f"Loading Pulsar app configuration from {pulsar_conf_path}")
                with open(pulsar_conf_path) as f:
                    conf.update(yaml.safe_load(f) or {})
        if "job_metrics_config_file" not in conf:
            conf["job_metrics"] = self.app.job_metrics
        if "staging_directory" not in conf:
            conf["staging_directory"] = os.path.join(self.app.config.data_dir, "pulsar_staging")
        if "persistence_directory" not in conf:
            base_directory = os.path.join(self.app.config.data_dir, EMBEDDED_PULSAR_PERSISTENCE_DIRECTORY)
            if active_job_index_entries(base_directory):
                log.warning(
                    "Pulsar jobs are indexed directly in %s, where no embedded Pulsar app recovers them. Stop all "
                    "job handlers and run scripts/migrate_embedded_pulsar_persistence.py to move them to the "
                    "per-handler directories. Entries the script leaves in place belong to no active job and can be "
                    "deleted.",
                    base_directory,
                )
            conf["persistence_directory"] = os.path.join(base_directory, SERVER_NAME_PLACEHOLDER)
        elif (
            isinstance(conf["persistence_directory"], str)
            and SERVER_NAME_PLACEHOLDER not in conf["persistence_directory"]
            and conf["persistence_directory"] != "__none__"
        ):
            log.info(
                "Pulsar persistence_directory %s does not contain %s; job handlers sharing it each recover all of "
                "its jobs.",
                conf["persistence_directory"],
                SERVER_NAME_PLACEHOLDER,
            )
        if isinstance(conf["persistence_directory"], str):
            # Each handler process builds its own Pulsar app, and every app monitors
            # and recovers all jobs indexed in its persistence directory.
            conf["persistence_directory"] = conf["persistence_directory"].replace(
                SERVER_NAME_PLACEHOLDER, self.app.config.server_name
            )
        if "galaxy_home" not in conf:
            conf["galaxy_home"] = galaxy_directory()
        self.pulsar_app = pulsar.core.PulsarApp(**conf)

    def url_to_destination(self, url: str) -> JobDestination:
        """Convert a legacy URL to a job destination."""
        return JobDestination(runner="pulsar", params=url_to_destination_params(url))

    def check_watched_item(self, job_state: AsynchronousJobState) -> AsynchronousJobState | None:
        if self.use_mq:
            # Might still need to check pod IPs.
            job_wrapper = job_state.job_wrapper
            guest_ports = job_wrapper.guest_ports
            if len(guest_ports) > 0:
                persisted_state = job_wrapper.get_state()
                if persisted_state in model.Job.terminal_states + [model.Job.states.DELETING]:
                    log.debug(
                        "(%s) Watched job in terminal state, will stop monitoring: %s",
                        job_state.job_id,
                        persisted_state,
                    )
                    return None
                elif persisted_state == model.Job.states.RUNNING:
                    client = self.get_client_from_state(job_state)
                    job_ip = client.job_ip()
                    if job_ip:
                        ports_dict = {}
                        for guest_port in guest_ports:
                            ports_dict[str(guest_port)] = dict(host=job_ip, port=guest_port, protocol="http")
                        self.app.interactivetool_manager.configure_entry_points(job_wrapper.get_job(), ports_dict)
                        log.debug("(%s) Got ports for entry point: %s", job_state.job_id, str(ports_dict))
                        return None
            else:
                # No need to monitor MQ jobs that have no entry points
                return None
            return job_state
        else:
            return self.check_watched_item_state(job_state)

    def check_watched_item_state(self, job_state: AsynchronousJobState) -> AsynchronousJobState | None:
        try:
            client = self.get_client_from_state(job_state)
            status = client.get_status()
        except PulsarClientTransportError as exc:
            log.error("Communication error with Pulsar server on state check, will retry: %s", exc)
            return job_state
        except Exception:
            # An orphaned job was put into the queue at app startup, so remote server went down
            # either way we are done I guess.
            self.mark_as_finished(job_state)
            return None
        full_status = None
        if status == "failed":
            try:
                full_status = client.full_status()
            except Exception:
                log.warning("(%s) Unable to fetch details of failed Pulsar job", job_state.job_id, exc_info=True)
        return self._update_job_state_for_status(job_state, status, full_status=full_status)

    def _update_job_state_for_status(
        self,
        job_state: AsynchronousJobState,
        pulsar_status: str | None,
        full_status: dict[str, Any] | None = None,
    ) -> AsynchronousJobState | None:
        # Polling runners get here for every job on every monitor iteration
        if pulsar_status != job_state.old_state:
            log.debug("(%s) Received status update: %s", job_state.job_id, pulsar_status)
            job_state.old_state = pulsar_status  # type: ignore[assignment]
        if pulsar_status in ["complete", "cancelled"]:
            self.mark_as_finished(job_state)
            return None
        if job_state.job_wrapper.get_state() == model.Job.states.STOPPED:
            client = self.get_client_from_state(job_state)
            client.kill()
            self.mark_as_finished(job_state)
            return None
        if pulsar_status in ["failed", "lost"]:
            if pulsar_status == "failed":
                message = _apply_remote_runner_state(job_state, full_status) or FAILED_REMOTE_ERROR
            else:
                message = LOST_REMOTE_ERROR
            if not job_state.job_wrapper.get_job().finished:
                if pulsar_status == "failed" and _reports_job_files(full_status):
                    if stop_interactive_tool_at_walltime(job_state):
                        # Pulsar has already ended the job, so finish it like a user stop without killing it.
                        self.mark_as_finished(job_state)
                    else:
                        self._queue_staged_failure(job_state, message, full_status)
                else:
                    self.fail_job(job_state, message=message, full_status=full_status)
            return None
        if pulsar_status == "running" and not job_state.running:
            job_state.running = True
            job_state.job_wrapper.change_state(model.Job.states.RUNNING)
        return job_state

    def queue_job(self, job_wrapper: "MinimalJobWrapper") -> None:
        job_destination = job_wrapper.job_destination
        self._populate_parameter_defaults(job_destination)

        command_line, client, remote_job_config, compute_environment, remote_container, dependencies_description = (
            self.__prepare_job(job_wrapper, job_destination)
        )

        if not command_line:
            return

        # Runs a query on each access.
        remote_command_line = job_wrapper.remote_command_line
        pulsar_version = PulsarJobRunner.pulsar_version(remote_job_config)
        required_version = None
        if compute_environment and compute_environment.output_targets_url:
            # The outputs are lost if the server ignores their upload targets, finishing checks it didn't.
            required_version = str(MINIMUM_PULSAR_VERSIONS["object_store_staging_outputs"])
        PulsarPlugin.write_version_target(
            _job_metrics_directory(job_wrapper),
            client_version=pulsar.__version__,
            target_version=str(pulsar_version),
            source=remote_job_config.get("pulsar_version_source", "unreported"),
            required_version=required_version,
        )

        try:
            rewrite_paths = not PulsarJobRunner.__rewrite_parameters(client)
            path_rewrites_unstructured = {}
            output_names = []
            if compute_environment:
                path_rewrites_unstructured = compute_environment.path_rewrites_unstructured
                output_names = compute_environment.output_names()

                input_files = None
                client_inputs = self._client_inputs(
                    job_wrapper, compute_environment, remote_job_config, remote_command_line=remote_command_line
                )
            else:
                input_files = self.get_input_files(job_wrapper)
                client_inputs = None

            if self.app.config.metadata_strategy == "legacy":
                # Drop this branch in 19.09.
                metadata_directory = job_wrapper.working_directory
            else:
                metadata_directory = os.path.join(job_wrapper.working_directory, "metadata")

            dest_params = job_destination.params
            remote_pulsar_app_config = dest_params.get("pulsar_app_config", {}).copy()
            if "pulsar_app_config_path" in dest_params:
                pulsar_app_config_path = dest_params["pulsar_app_config_path"]
                with open(pulsar_app_config_path) as fh:
                    remote_pulsar_app_config.update(yaml.safe_load(fh))
            job_directory_files = []
            config_files = job_wrapper.extra_filenames
            tool_script = os.path.join(job_wrapper.working_directory, "tool_script.sh")
            if os.path.exists(tool_script):
                log.debug(f"Registering tool_script for Pulsar transfer [{tool_script}]")
                job_directory_files.append(tool_script)
                config_files.append(tool_script)
            assert job_wrapper.tool is not None
            for name in job_wrapper.tool.job_directory_files:
                # Registered as config files too, so paths in them are rewritten like in tool_script.sh.
                job_directory_file = os.path.join(job_wrapper.working_directory, name)
                job_directory_files.append(job_directory_file)
                config_files.append(job_directory_file)
            # Following is job destination environment variables
            env = client.env
            # extend it with tool defined environment variables
            tool_envs = job_wrapper.environment_variables
            env.extend(tool_envs)
            for tool_env in tool_envs:
                job_directory_path = tool_env.get("job_directory_path")
                if job_directory_path:
                    config_files.append(job_directory_path)
            assert job_wrapper.tool is not None
            tool_directory_required_files = job_wrapper.tool.required_files
            if remote_command_line and tool_directory_required_files is None and job_wrapper.tool.tool_dir:
                # Templates have not been evaluated, so Pulsar cannot discover
                # which supporting files will be referenced by the command.
                # Tools without a directory (e.g. user defined tools) have no files to stage.
                tool_directory_required_files = RequiredFiles.from_dict(
                    {"includes": [{"path": "", "path_type": "prefix"}]}
                )
            # Passed only for a job that uploads its outputs, which needs a Pulsar client that can.
            output_targets = {}
            if compute_environment and compute_environment.output_targets_url:
                output_targets["output_targets_url"] = compute_environment.output_targets_url
            client_job_description = ClientJobDescription(
                command_line=command_line,
                input_files=input_files,
                client_inputs=client_inputs,  # Only one of these input defs should be non-None
                client_outputs=self.__client_outputs(client, job_wrapper, pulsar_version),
                working_directory=job_wrapper.tool_working_directory,
                metadata_directory=metadata_directory,
                tool=job_wrapper.tool if job_wrapper.tool and job_wrapper.tool.tool_dir else None,
                config_files=config_files,
                dependencies_description=dependencies_description,
                env=env,
                rewrite_paths=rewrite_paths,
                arbitrary_files=path_rewrites_unstructured,
                touch_outputs=output_names,
                remote_pulsar_app_config=remote_pulsar_app_config,
                job_directory_files=job_directory_files,
                container=None if not remote_container else remote_container.container_id,
                guest_ports=job_wrapper.guest_ports,
                tool_directory_required_files=tool_directory_required_files,
                **output_targets,
            )
            external_job_id = pulsar_submit_job(client, client_job_description, remote_job_config)
            log.info(f"Pulsar job submitted with job_id {external_job_id}")
            job = job_wrapper.get_job()
            # Set the job destination here (unlike other runners) because there are likely additional job destination
            # params from the Pulsar client.
            job_wrapper.set_job_destination(job_destination, external_id=external_job_id, flush=True, job=job)
        except GalaxyMisconfiguredException as e:
            job_wrapper.fail(str(e))
            log.error("failure running job %d: %s", job_wrapper.job_id, e)
            return
        except Exception:
            job_wrapper.fail("failure running job", exception=True)
            log.exception("failure running job %d", job_wrapper.job_id)
            return

        pulsar_job_state = AsynchronousJobState(
            job_wrapper=job_wrapper, job_destination=job_destination, job_id=external_job_id
        )
        pulsar_job_state.old_state = model.Job.states.NEW
        pulsar_job_state.running = False
        self.monitor_job(pulsar_job_state)

    def __needed_features(self, client):
        return {
            "remote_metadata": PulsarJobRunner.__remote_metadata(client),
            "remote_container_handling": PulsarJobRunner.__remote_container_handling(client),
        }

    def __prepare_job(self, job_wrapper: "MinimalJobWrapper", job_destination):
        """Build command-line and Pulsar client for this job."""
        command_line = None
        client = None
        remote_job_config = None
        compute_environment: PulsarComputeEnvironment | None = None
        remote_container = None
        dependencies_description = None

        if job_destination.params.get("default_file_action") in JOB_FILES_API_FILE_ACTIONS:
            try:
                self.app.config.check_job_keys_allowed()
            except ConfigDoesNotAllowException as e:
                log.error("failure preparing job %d: %s", job_wrapper.job_id, e)
                job_state = self._job_state(job_wrapper.get_job(), job_wrapper)
                job_state.fail_message = str(e)
                self.work_queue.put((self.fail_job, job_state))
                return (
                    command_line,
                    client,
                    remote_job_config,
                    compute_environment,
                    remote_container,
                    dependencies_description,
                )

        fail_or_resubmit = False
        fail_message = None
        try:
            client = self.get_client_from_wrapper(job_wrapper)
            assert job_wrapper.tool is not None
            tool = job_wrapper.tool
            if job_wrapper.get_job().resubmission_count:
                self.__discard_previous_attempt(client, job_wrapper)
            remote_job_config = client.setup(tool.id, tool.version, tool.requires_galaxy_python_environment)
            # Runs a query on each access.
            remote_command_line = job_wrapper.remote_command_line
            if remote_command_line:
                # Remote evaluation needs structured path mapping: the command and
                # config files do not exist until after Pulsar has staged the job.
                client.destination_params["rewrite_parameters"] = True
                if not PulsarJobRunner.__remote_metadata(client):
                    raise Exception("Remote tool evaluation with Pulsar requires remote_metadata: true")
            needed_features = self.__needed_features(client)
            PulsarJobRunner.check_job_config(remote_job_config, check_features=needed_features)
            rewrite_parameters = PulsarJobRunner.__rewrite_parameters(client)
            prepare_kwds = {}
            if rewrite_parameters:
                compute_environment = PulsarComputeEnvironment(client, job_wrapper, remote_job_config)
                prepare_kwds["compute_environment"] = compute_environment

            try:
                # Before preparing, which may materialize the job's deferred inputs.
                PulsarJobRunner.__check_object_store_staging(client, rewrite_parameters)
                job_prepare_ret = job_wrapper.prepare(**prepare_kwds)
            except InsufficientPermissionsException as e:
                # The job may not run anywhere, so fail it without fail_job's resubmission rules.
                log.info("job %d rejected while preparing: %s", job_wrapper.job_id, unicodify(e))
                job_wrapper.fail(unicodify(e), exception=False)
                job_prepare_ret = False
            except Exception as e:
                if isinstance(e, ParameterValueError):
                    log.info("parameter validation error preparing job %d: %s", job_wrapper.job_id, unicodify(e))
                else:
                    log.exception("failure preparing job %d", job_wrapper.job_id)
                job_state = self._job_state(job_wrapper.get_job(), job_wrapper)
                job_state.fail_message = str(e)
                self.work_queue.put((self.fail_job, job_state))
                job_prepare_ret = False
            if job_prepare_ret is False:
                return (
                    command_line,
                    client,
                    remote_job_config,
                    compute_environment,
                    remote_container,
                    dependencies_description,
                )

            if PulsarJobRunner.__remote_container_handling(client):
                # Handle this remotely and don't pass it to build_command
                remote_container = self._find_container(
                    job_wrapper,
                )

            self.__prepare_input_files_locally(job_wrapper)
            remote_metadata = PulsarJobRunner.__remote_metadata(client)
            metadata_kwds = self.__build_metadata_configuration(
                client,
                job_wrapper,
                remote_metadata,
                remote_job_config,
                compute_environment=compute_environment,
            )
            output_staging = self._output_staging(job_wrapper, compute_environment, remote_job_config, remote_metadata)
            if output_staging is not None:
                assert compute_environment is not None
                metadata_kwds["object_store_staging_directory"], compute_environment.output_targets_url = output_staging
            remote_working_directory = remote_job_config["working_directory"]
            remote_job_directory = remote_job_config["job_directory"]
            remote_tool_directory = remote_job_config["tools_directory"]
            pulsar_version = PulsarJobRunner.pulsar_version(remote_job_config)
            container = None
            if remote_container is None:
                container = self._find_container(
                    job_wrapper,
                    compute_working_directory=remote_working_directory,
                    compute_tool_directory=remote_tool_directory,
                    compute_job_directory=remote_job_directory,
                    compute_environment=compute_environment,
                )
                self._rewrite_container_for_compute_environment(container, compute_environment)
            dependency_resolution = effective_dependency_resolution(
                client.destination_params, remote_container or container
            )
            dependencies_description = PulsarJobRunner.__dependencies_description(job_wrapper, dependency_resolution)
            remote_command_params = dict(
                working_directory=remote_job_config["metadata_directory"],
                script_directory=remote_job_directory,
                metadata_kwds=metadata_kwds,
                dependency_resolution=dependency_resolution,
                pulsar_version=pulsar_version,
            )
            if compute_environment:
                # The version command writes to the path Pulsar rewrote, so that is where remote metadata reads it.
                remote_command_params["version_path"] = compute_environment.version_path()
            rewrite_paths = not PulsarJobRunner.__rewrite_parameters(client)
            if pulsar_version < Version("0.14.999") and rewrite_paths:
                job_wrapper.disable_commands_in_new_shell()
            metadata_container = self._get_metadata_container(
                job_wrapper, job_directory_type="pulsar", working_directory=remote_job_directory
            )

            # Pulsar handles ``create_tool_working_directory`` and
            # ``include_work_dir_outputs`` details.
            command_line = build_command(
                self,
                job_wrapper=job_wrapper,
                container=container,
                include_metadata=remote_metadata,
                create_tool_working_directory=False,
                include_work_dir_outputs=False,
                remote_command_params=remote_command_params,
                remote_job_directory=remote_job_directory,
                metadata_container=metadata_container,
            )
        except UnsupportedPulsarException:
            log.exception("failure running job %d, unsupported Pulsar target", job_wrapper.job_id)
            fail_or_resubmit = True
        except PulsarClientTransportError:
            log.exception("failure running job %d, Pulsar connection failed", job_wrapper.job_id)
            fail_or_resubmit = True
        except ContainerRequiredException as e:
            log.info("failure running job %d: %s", job_wrapper.job_id, e)
            fail_message = str(e)
            fail_or_resubmit = True
        except Exception:
            log.exception("failure running job %d", job_wrapper.job_id)
            fail_or_resubmit = True

        # If we were unable to get a command line, there was problem
        fail_or_resubmit = fail_or_resubmit or not command_line
        if fail_or_resubmit:
            job_state = self._job_state(job_wrapper.get_job(), job_wrapper)
            if fail_message:
                job_state.fail_message = fail_message
            self.work_queue.put((self.fail_job, job_state))

        return command_line, client, remote_job_config, compute_environment, remote_container, dependencies_description

    @staticmethod
    def _rewrite_container_for_compute_environment(container, compute_environment):
        """Rewrite the resolved container image path for the compute environment.

        Container resolution runs against the Galaxy-side filesystem, but the
        image is read on the compute node, which may expose e.g. CVMFS at a
        different path (cvmfsexec mountrepo mode). Route the resolved image path
        through ``ComputeEnvironment.container_path_rewrite`` (only populated in
        ``rewrite_parameters`` mode) so a destination ``file_actions`` rule with
        ``path_types: container`` can remap it.

        No-op when there is no compute environment (the rewrite is a Pulsar
        ``rewrite_parameters`` concept), when the image identifier is not a
        filesystem path (e.g. a ``docker://`` or registry reference, which the
        compute node resolves itself), or when no matching rule is configured.
        """
        if container is None or compute_environment is None:
            return
        if not container.image_identifier_is_path:
            return
        rewritten_container_id = compute_environment.container_path_rewrite(container.container_id)
        if rewritten_container_id:
            container.container_id = rewritten_container_id

    def __prepare_input_files_locally(self, job_wrapper):
        """Run task splitting commands locally."""
        prepare_input_files_cmds = getattr(job_wrapper, "prepare_input_files_cmds", None)
        if prepare_input_files_cmds is not None:
            for cmd in prepare_input_files_cmds:  # run the commands to stage the input files
                subprocess.check_call(cmd, shell=True)
            job_wrapper.prepare_input_files_cmds = None  # prevent them from being used in-line

    def _populate_parameter_defaults(self, job_destination):
        updated = super()._populate_parameter_defaults(job_destination)
        params = job_destination.params
        for key, value in self.destination_defaults.items():
            if key in params:
                if value is PARAMETER_SPECIFICATION_IGNORED:
                    log.warning(f"Pulsar runner in selected configuration ignores parameter {key}")
                continue
            if not value:
                continue

            if value is PARAMETER_SPECIFICATION_REQUIRED:
                raise Exception(f"Pulsar destination does not define required parameter {key}")
            elif value is not PARAMETER_SPECIFICATION_IGNORED:
                params[key] = value
                updated = True
        return updated

    def get_output_files(self, job_wrapper):
        output_paths = job_wrapper.job_io.get_output_fnames()
        return [str(o) for o in output_paths]  # Force job_path from DatasetPath objects.

    def get_input_files(self, job_wrapper: "MinimalJobWrapper"):
        input_paths = job_wrapper.job_io.get_input_paths(None)
        return [str(i) for i in input_paths]  # Force job_path from DatasetPath objects.

    @staticmethod
    def __discard_previous_attempt(client: "BaseJobClient", job_wrapper: "MinimalJobWrapper") -> None:
        """Remove what a failed attempt left behind, since a resubmitted job reuses its job id.

        A Pulsar server ignores a job whose id has a job directory that reached a final status.
        """
        try:
            client.clean()
        except Exception:
            log.debug("(%s) No previous attempt to clean up", job_wrapper.job_id, exc_info=True)

    def get_client_from_wrapper(self, job_wrapper: "MinimalJobWrapper") -> "BaseJobClient":
        job_id = job_wrapper.job_id
        params = job_wrapper.job_destination.params.copy()
        params["resubmission_count"] = job_wrapper.get_job().resubmission_count
        if user := job_wrapper.get_job().user:
            for key, value in params.items():
                if value and isinstance(value, str):
                    params[key] = model.User.expand_user_properties(user, value)

        env = job_wrapper.job_destination.env.copy()
        return self.get_client(params, job_id, env)

    def get_client_from_state(self, job_state: AsynchronousJobState) -> "BaseJobClient":
        job_destination_params = job_state.job_destination.params
        job_wrapper = job_state.job_wrapper
        job_id = job_wrapper.job_id  # we want the Galaxy ID here, job_state.job_id is the external one.
        # Read the external id from the job rather than from job_state.job_id, which falls
        # back to the Galaxy id when nothing was ever recorded.
        external_id = job_wrapper.get_job().get_job_runner_external_id()
        return self.get_client(job_destination_params, job_id, external_id=external_id)

    def _output_staging(
        self, job_wrapper, compute_environment, remote_job_config, remote_metadata
    ) -> tuple[str, str] | None:
        """Where a job's metadata step stages its outputs, and the URL Pulsar asks for their upload targets at.

        With ``object_store_staging`` and extended metadata set remotely, the job's outputs reach the object
        store through upload targets Galaxy issues for them rather than through storage credentials in the
        job directory; otherwise outputs come back as before. A Pulsar that cannot upload outputs is refused.
        """
        if (
            compute_environment is None
            or compute_environment.object_store_staging is None
            or not remote_metadata
            or not job_wrapper.external_output_metadata.write_object_store_conf
        ):
            return None
        staging_directory = remote_job_config.get("object_store_staging_directory")
        minimum_version = MINIMUM_PULSAR_VERSIONS["object_store_staging_outputs"]
        if staging_directory is None or self.pulsar_version(remote_job_config) < minimum_version:
            raise ConfigurationError(
                f"object_store_staging with remote extended metadata needs Pulsar {minimum_version} or later."
            )
        if not _stores_outputs_by_uuid(self.app.object_store, job_wrapper.get_job()):
            raise ConfigurationError("object_store_staging with remote extended metadata needs outputs stored by uuid.")
        expires = int(time()) + OUTPUT_TARGETS_URL_LIFETIME_SECONDS
        return staging_directory, output_targets_url(self.app.security, self.galaxy_url, job_wrapper.job_id, expires)

    def _client_inputs(
        self, job_wrapper, compute_environment, remote_job_config, remote_command_line: bool = False
    ) -> ClientInputs:
        """Describe a job's inputs for the Pulsar client.

        With ``object_store_staging``, inputs in the object store get a signed URL that Galaxy answers
        from the store; others, such as materialized deferred inputs, are staged by path.
        """
        issue_url = None
        staging = compute_environment.object_store_staging
        if staging in OBJECT_STORE_STAGING_MODES:
            redirect = (
                staging == "redirect"
                and self.pulsar_version(remote_job_config) >= MINIMUM_PULSAR_VERSIONS["object_store_staging_redirect"]
            )
            expires = int(time()) + INPUT_URL_LIFETIME_SECONDS
            # Called with (kind, object_id).
            issue_url = partial(
                input_url, self.app.security, self.galaxy_url, job_wrapper.job_id, expires=expires, redirect=redirect
            )

        client_inputs_list = []
        deferred_dataset_ids = {
            ds.dataset.id
            for ds in job_wrapper.job_io.get_input_datasets()
            if remote_command_line and ds.state == model.Dataset.states.DEFERRED and ds.dataset
        }
        for input_dataset_wrapper in job_wrapper.job_io.get_input_paths(
            compute_environment.materialized_objects, sync_cache=issue_url is None
        ):
            if input_dataset_wrapper.dataset_id in deferred_dataset_ids:
                continue
            # str here to resolve false_path if set on a DatasetPath object.
            path = str(input_dataset_wrapper)
            object_store_ref = {
                "dataset_id": input_dataset_wrapper.dataset_id,
                "dataset_uuid": str(input_dataset_wrapper.dataset_uuid),
                "object_store_id": input_dataset_wrapper.object_store_id,
            }
            url = None
            # A deferred input materialized into the job directory has no object store identity.
            if issue_url and input_dataset_wrapper.dataset_id is not None:
                url = issue_url("dataset", input_dataset_wrapper.dataset_id)
            client_inputs_list.append(
                ClientInput(path, CLIENT_INPUT_PATH_TYPES.INPUT_PATH, object_store_ref=object_store_ref, url=url)
            )

        for input_extra_path in compute_environment.path_rewrites_input_extra.keys():
            # TODO: track dataset for object_Store_ref...
            extra_files = None
            staged_extra_files = compute_environment.input_extra_files.get(input_extra_path)
            if issue_url and staged_extra_files is not None:
                dataset_id, names = staged_extra_files
                extra_files = {name: issue_url("extra_file", dataset_id, path=name) for name in names}
                if not extra_files:
                    # Nothing to stage, and no directory on Galaxy's disk for Pulsar to walk instead.
                    continue
            client_inputs_list.append(
                ClientInput(input_extra_path, CLIENT_INPUT_PATH_TYPES.INPUT_EXTRA_FILES_PATH, extra_files=extra_files)
            )

        for input_metadata_path in compute_environment.path_rewrites_input_metadata.keys():
            url = None
            metadata_file_id = compute_environment.input_metadata_file_ids.get(input_metadata_path)
            if issue_url and metadata_file_id is not None:
                url = issue_url("metadata_file", metadata_file_id)
            client_inputs_list.append(
                ClientInput(input_metadata_path, CLIENT_INPUT_PATH_TYPES.INPUT_METADATA_PATH, url=url)
            )
        if issue_url:
            _check_url_inputs_are_fetched(compute_environment.path_mapper.action_mapper, client_inputs_list)
        return ClientInputs(client_inputs_list)

    def get_client(
        self,
        job_destination_params: dict[str, Any],
        job_id,
        env: list | None = None,
        external_id: str | None = None,
    ) -> "BaseJobClient":
        # Cannot use url_for outside of web thread.
        # files_endpoint = url_for( controller="job_files", job_id=encoded_job_id )
        if env is None:
            env = []
        encoded_job_id = self.app.security.encode_id(job_id)
        job_key = self.app.security.encode_id(job_id, kind="jobs_files")
        endpoint_base = "%s/api/jobs/%s/files?job_key=%s"
        if self.app.config.nginx_upload_job_files_path:
            endpoint_base = "%s" + self.app.config.nginx_upload_job_files_path + "?job_id=%s&job_key=%s"
        files_endpoint = endpoint_base % (self.galaxy_url, encoded_job_id, job_key)
        secret = job_destination_params.get("job_secret_base", "jobs_token")
        job_key = self.app.security.encode_id(job_id, kind=secret)
        token_endpoint = f"{self.galaxy_url}/api/jobs/{encoded_job_id}/oidc-tokens?job_key={job_key}"
        get_client_kwds = dict(
            job_id=str(job_id), files_endpoint=files_endpoint, token_endpoint=token_endpoint, env=env
        )
        if external_id:
            # TES assigns a task id at submission that cannot be derived from the
            # Galaxy job id. Pass it beside the Galaxy id so provider operations use
            # the recorded task while Galaxy file and token endpoints remain valid.
            get_client_kwds["external_id"] = str(external_id)
        # Turn MutableDict into standard dict for pulsar consumption
        job_destination_params = dict(job_destination_params.items())
        return self.client_manager.get_client(job_destination_params, **get_client_kwds)

    def finish_job(self, job_state: JobState) -> None:
        assert isinstance(
            job_state, AsynchronousJobState
        ), f"job_state type is '{type(job_state)}', expected AsynchronousJobState"
        job_wrapper = job_state.job_wrapper
        try:
            client = self.get_client_from_state(job_state)
            run_results = client.full_status()
            remote_metadata_directory = run_results.get("metadata_directory", None)
            tool_stdout = unicodify(run_results.get("stdout", ""), strip_null=True)
            tool_stderr = unicodify(run_results.get("stderr", ""), strip_null=True)
            for file in ("tool_stdout", "tool_stderr"):
                if tool_stdout and tool_stderr:
                    pass
                try:
                    file_path = os.path.join(job_wrapper.working_directory, "outputs", file)
                    file_content = open(file_path)
                    if tool_stdout is None and file == "tool_stdout":
                        tool_stdout = file_content.read()
                    elif tool_stderr is None and file == "tool_stderr":
                        tool_stderr = file_content.read()
                except Exception:
                    pass
            job_stdout = run_results.get("job_stdout")
            job_stderr = run_results.get("job_stderr")
            exit_code = run_results.get("returncode")
            pulsar_outputs = PulsarOutputs.from_status_response(run_results)
            state = job_wrapper.get_state()
            # Use Pulsar client code to transfer/copy files back
            # and cleanup job if needed.
            completed_normally = state not in [model.Job.states.ERROR, model.Job.states.DELETED]
            job_metrics_directory = _job_metrics_directory(job_wrapper)
            if completed_normally and state == model.Job.states.STOPPED:
                # Discard pulsar exit code (probably -9), we know the user stopped the job
                log.debug(f"Setting exit code for stopped job {job_wrapper.job_id} to 0 (was {exit_code})")
                exit_code = 0
            elif (
                completed_normally
                and state not in (model.Job.states.DELETING, model.Job.states.STOPPING)
                and _lacks_exit_code(run_results)
            ):
                log.warning("(%s) Pulsar reported no exit code for a finished job, failing it", job_state.job_id)
                job_state.runner_state = JobState.runner_states.UNKNOWN_ERROR
                self._queue_staged_failure(job_state, MISSING_EXIT_CODE_REMOTE_ERROR, run_results)
                return
            elif (
                completed_normally
                and state not in (model.Job.states.DELETING, model.Job.states.STOPPING)
                and (required_version := _unmet_required_version(job_metrics_directory, run_results))
            ):
                log.warning(
                    "(%s) Pulsar %s finished a job whose outputs need Pulsar %s or newer, failing it. Upgrade the "
                    "server, or declare its version with remote_pulsar_version on the destination.",
                    job_state.job_id,
                    run_results["pulsar_version"],
                    required_version,
                )
                job_state.runner_state = JobState.runner_states.OUTDATED_PULSAR
                self._queue_staged_failure(job_state, OUTDATED_PULSAR_REMOTE_ERROR % required_version, run_results)
                return
            cleanup_job = job_wrapper.cleanup_job
            # Describe outputs as at submission - the remote collected them that way.
            submitted_pulsar_version = PulsarJobRunner.submitted_pulsar_version(job_metrics_directory, run_results)
            client_outputs = self.__client_outputs(client, job_wrapper, submitted_pulsar_version)
            finish_args = dict(
                client=client,
                job_completed_normally=completed_normally,
                cleanup_job=cleanup_job,
                client_outputs=client_outputs,
                pulsar_outputs=pulsar_outputs,
            )
            failed = pulsar_finish_job(**finish_args)
            if run_results.get("pulsar_version"):
                PulsarPlugin.write_version_status(job_metrics_directory, run_results["pulsar_version"])
            if failed:
                job_wrapper.fail(
                    "Failed to find or download one or more job outputs from remote server.", exception=True
                )
        except Exception:
            self.fail_job(job_state, message=GENERIC_REMOTE_ERROR, exception=True)
            log.exception("failure finishing job %d", job_wrapper.job_id)
            return
        result = PulsarFinishJobResult(
            tool_stdout=tool_stdout,
            tool_stderr=tool_stderr,
            exit_code=exit_code,
            job_stdout=job_stdout,
            job_stderr=job_stderr,
            remote_metadata_directory=remote_metadata_directory,
            job_metrics_directory=_job_metrics_directory(job_wrapper),
        )
        self._complete_staged_job(
            job_state,
            result,
            handle_metadata_externally=not PulsarJobRunner.__remote_metadata(client),
        )

    def _fail_job_metrics_directory(self, job_wrapper: "MinimalJobWrapper") -> str | None:
        return _job_metrics_directory(job_wrapper)

    def _queue_staged_failure(self, job_state: AsynchronousJobState, message: str, full_status: dict[str, Any]) -> None:
        """Fail a job the Pulsar server kept files for, on a worker thread since staging them back can take a while."""
        job_id = job_state.job_wrapper.job_id
        with self._staged_failures_lock:
            if job_id in self._staged_failures:
                log.debug("(%s) Failure of Pulsar job already queued", job_state.job_id)
                return
            self._staged_failures.add(job_id)
        # fail_job uses this message too, if staging raises and the worker falls back to it.
        job_state.fail_message = message
        # Pulsar reported the job as over, there is nothing left to kill.
        job_state.stop_job = False

        def fail_staged_job(job_state: AsynchronousJobState) -> None:
            self._fail_staged_job(job_state, full_status)

        self.work_queue.put((fail_staged_job, job_state))

    def _fail_staged_job(self, job_state: AsynchronousJobState, full_status: dict[str, Any]) -> None:
        job_wrapper = job_state.job_wrapper
        try:
            state = job_wrapper.get_state()
            if state == model.Job.states.STOPPED:
                # Stopped while queued, finish it as stopped like the monitor does.
                self.mark_as_finished(job_state)
                return
            if state in model.Job.finished_states or state == model.Job.states.RESUBMITTED:
                return
            self.__stage_failed_job(job_state, full_status)
            self.fail_job(job_state, message=job_state.fail_message, full_status=full_status)
        finally:
            with self._staged_failures_lock:
                self._staged_failures.discard(job_wrapper.job_id)

    def __stage_failed_job(self, job_state: AsynchronousJobState, full_status: dict[str, Any]) -> None:
        """Stage back what the Pulsar server kept of a failed job, so its outputs and metrics files reach Galaxy."""
        job_wrapper = job_state.job_wrapper
        try:
            client = self.get_client_from_state(job_state)
            submitted_pulsar_version = PulsarJobRunner.submitted_pulsar_version(
                _job_metrics_directory(job_wrapper), full_status
            )
            collection_failures = pulsar_finish_job(
                client=client,
                job_completed_normally=True,
                # A failed job is not a success, keep it around unless told to always clean up.
                cleanup_job="always" if job_wrapper.cleanup_job == "always" else "never",
                client_outputs=self.__client_outputs(client, job_wrapper, submitted_pulsar_version),
                pulsar_outputs=PulsarOutputs.from_status_response(full_status),
            )
            if full_status.get("pulsar_version"):
                PulsarPlugin.write_version_status(_job_metrics_directory(job_wrapper), full_status["pulsar_version"])
        except Exception:
            log.exception("(%s) Failed to stage back files of failed Pulsar job", job_state.job_id)
            return
        if collection_failures:
            # Expected, a failed job may not have written all of its outputs.
            log.debug(
                "(%s) Could not stage back all files of failed Pulsar job: %s", job_state.job_id, collection_failures
            )

    def _complete_staged_job(
        self,
        job_state: AsynchronousJobState,
        result: PulsarFinishJobResult,
        handle_metadata_externally=True,
    ):
        """Set metadata and finish the job, once outputs are already staged back."""
        job_wrapper = job_state.job_wrapper
        check_output_detected_state = self._check_output_for_resubmission(job_state, result)
        if check_output_detected_state is not None and self._resubmit_for_detected_state(
            job_state, check_output_detected_state
        ):
            return
        if handle_metadata_externally:
            # we need an actual exit code file in the job working directory to detect job errors in the metadata script
            with open(
                os.path.join(job_wrapper.working_directory, f"galaxy_{job_wrapper.job_id}.ec"), "w"
            ) as exit_code_file:
                exit_code_file.write(str(result.exit_code))
            self._handle_metadata_externally(job_wrapper, resolve_requirements=True)
        self._finish_pulsar_job(job_wrapper, result, check_output_detected_state=check_output_detected_state)

    def _check_output_for_resubmission(
        self, job_state: AsynchronousJobState, result: PulsarFinishJobResult
    ) -> str | None:
        """Check the tool's output before finishing when the destination may resubmit the job for it.

        Returns None when there is nothing to resubmit, leaving the check to ``job_wrapper.finish``.
        """
        job_wrapper = job_state.job_wrapper
        job = job_wrapper.get_job()
        if not job_state.job_destination.resubmit or job.finished:
            return None
        check_output_detected_state: str = job_wrapper.check_tool_output(
            result.tool_stdout,
            result.tool_stderr,
            tool_exit_code=result.exit_code,
            job=job,
            job_stdout=result.job_stdout,
            job_stderr=result.job_stderr,
        )
        self.sa_session.add(job)
        self.sa_session.commit()
        return check_output_detected_state

    def _finish_pulsar_job(
        self, job_wrapper, result: PulsarFinishJobResult, check_output_detected_state: str | None = None
    ):
        try:
            job_wrapper.finish(
                result.tool_stdout,
                result.tool_stderr,
                result.exit_code,
                job_stdout=result.job_stdout,
                job_stderr=result.job_stderr,
                check_output_detected_state=check_output_detected_state,
                remote_metadata_directory=result.remote_metadata_directory,
                job_metrics_directory=result.job_metrics_directory,
            )
        except Exception:
            log.exception("Job wrapper finish method failed")
            job_wrapper.fail("Unable to finish job", exception=True, job_metrics_directory=result.job_metrics_directory)

    def _finish_staged_job(self, job_state):
        """Redo the tail of ``finish_job`` for a job interrupted during external metadata."""
        job_wrapper = job_state.job_wrapper
        working_directory = job_wrapper.working_directory
        exit_code_path = os.path.join(working_directory, f"galaxy_{job_wrapper.job_id}.ec")
        try:
            with open(exit_code_path) as exit_code_file:
                exit_code = int(exit_code_file.read().strip())
        except Exception:
            # Written just before the metadata step, so its absence means the job was
            # interrupted earlier than FINISHING implies - finishing on a guessed exit
            # code would be worse than failing loudly.
            log.exception("(%s) Cannot recover FINISHING job, no exit code at %s", job_wrapper.job_id, exit_code_path)
            job_wrapper.fail("Unable to recover job interrupted while setting metadata", exception=True)
            return
        tool_stdout = self.__read_staged_stream(working_directory, "tool_stdout")
        tool_stderr = self.__read_staged_stream(working_directory, "tool_stderr")
        result = PulsarFinishJobResult(
            tool_stdout=tool_stdout,
            tool_stderr=tool_stderr,
            exit_code=exit_code,
            job_stdout=None,
            job_stderr=None,
            remote_metadata_directory=None,
            job_metrics_directory=os.path.join(working_directory, "metadata"),
        )
        self._complete_staged_job(job_state, result)

    @staticmethod
    def __read_staged_stream(working_directory, name):
        try:
            with open(os.path.join(working_directory, "outputs", name)) as stream:
                return unicodify(stream.read(), strip_null=True)
        except Exception:
            return ""

    def check_pid(self, pid):
        try:
            os.kill(pid, 0)
            return True
        except OSError as e:
            if e.errno == errno.ESRCH:
                log.debug("check_pid(): PID %d is dead", pid)
            else:
                log.warning(
                    "check_pid(): Got errno %s when attempting to check PID %d: %s",
                    errno.errorcode[e.errno],
                    pid,
                    e.strerror,
                )
            return False

    def stop_job(self, job_wrapper):
        job = job_wrapper.get_job()
        if not job.job_runner_external_id:
            return
        # if our local job has JobExternalOutputMetadata associated, then our primary job has to have already finished
        client = self.get_client(
            job.destination_params, job.job_runner_external_id, external_id=job.job_runner_external_id
        )
        job_ext_output_metadata = job.get_external_output_metadata()
        if not PulsarJobRunner.__remote_metadata(client) and job_ext_output_metadata:
            pid = job_ext_output_metadata[
                0
            ].job_runner_external_pid  # every JobExternalOutputMetadata has a pid set, we just need to take from one of them
            if pid in [None, ""]:
                log.warning(f"stop_job(): {job.id}: no PID in database for job, unable to stop")
                return
            pid = int(pid)
            if not self.check_pid(pid):
                log.warning("stop_job(): %s: PID %d was already dead or can't be signaled", job.id, pid)
                return
            for sig in [15, 9]:
                try:
                    os.killpg(pid, sig)
                except OSError as e:
                    log.warning(
                        "stop_job(): %s: Got errno %s when attempting to signal %d to PID %d: %s",
                        job.id,
                        errno.errorcode[e.errno],
                        sig,
                        pid,
                        e.strerror,
                    )
                    return  # give up
                sleep(2)
                if not self.check_pid(pid):
                    log.debug("stop_job(): %s: PID %d successfully killed with signal %d", job.id, pid, sig)
                    return
                else:
                    log.warning("stop_job(): %s: PID %d refuses to die after signaling TERM/KILL", job.id, pid)
        else:
            # Remote kill
            pulsar_url = job.job_runner_name
            job_id = job.job_runner_external_id
            log.debug(f"Attempt remote Pulsar kill of job with url {pulsar_url} and id {job_id}")
            client = self.get_client(job.destination_params, job_id, external_id=job_id)
            client.kill()

    def recover(self, job: model.Job, job_wrapper: "MinimalJobWrapper") -> None:
        """Recover jobs stuck in the queued/running/finishing state when Galaxy started."""
        job_state = self._job_state(job, job_wrapper)
        job_wrapper.command_line = job.get_command_line()
        state = job.get_state()
        if state == model.Job.states.FINISHING:
            log.debug(f"(Pulsar/{job.id}) is in FINISHING state, re-running external metadata for recovery")
            self.work_queue.put((self._finish_staged_job, job_state))
        elif state in [model.Job.states.RUNNING, model.Job.states.QUEUED, model.Job.states.STOPPED]:
            log.debug(f"(Pulsar/{job.id}) is still in {state} state, adding to the Pulsar queue")
            job_state.old_state = state if state != model.Job.states.STOPPED else model.Job.states.RUNNING
            job_state.running = state != model.Job.states.QUEUED
            self.monitor_queue.put(job_state)

    def shutdown(self):
        super().shutdown()
        self.client_manager.shutdown()
        if self.pulsar_app:
            self.pulsar_app.shutdown()

    def _job_state(self, job: model.Job, job_wrapper: "MinimalJobWrapper") -> AsynchronousJobState:
        # TODO: Determine why this is set when using normal message queue updates
        # but not CLI submitted MQ updates...
        raw_job_id = job.get_job_runner_external_id() or str(job_wrapper.job_id)
        job_state = AsynchronousJobState(
            job_wrapper=job_wrapper, job_destination=job_wrapper.job_destination, job_id=raw_job_id
        )
        return job_state

    def __client_outputs(
        self, client: "BaseJobClient", job_wrapper: "MinimalJobWrapper", pulsar_version: Version
    ) -> ClientOutputs:
        metadata_directory = _job_metrics_directory(job_wrapper)
        metadata_strategy = job_wrapper.get_destination_configuration("metadata_strategy", None)
        assert job_wrapper.tool is not None
        tool = job_wrapper.tool
        tool_provided_metadata_dynamic_output, dynamic_file_sources = _tool_provided_metadata_client_outputs(
            tool, job_wrapper.tool_working_directory
        )

        dynamic_outputs = None  # use default
        dataset_collector_descriptions = []

        # Check if Pulsar version supports dataset collector descriptions (>= 0.15.13)
        supports_dataset_collectors = pulsar_version >= MINIMUM_PULSAR_VERSIONS["dataset_collector_descriptions"]
        if supports_dataset_collectors:
            log.debug(f"Pulsar version {pulsar_version} supports dataset collector descriptions")
        else:
            log.debug(
                f"Pulsar version {pulsar_version} does not support dataset collector descriptions, using legacy pattern matching"
            )

        if metadata_strategy == "extended" and PulsarJobRunner.__remote_metadata(client):
            # if Pulsar is doing remote metadata and the remote metadata is extended,
            # we only need to recover the final model store, and the job's metrics, which
            # the model store doesn't carry.
            dynamic_outputs = [*EXTENDED_METADATA_DYNAMIC_COLLECTION_PATTERN, JOB_METRICS_FILE_PATTERN]
            output_files = []
            work_dir_outputs = []
        else:
            # otherwise collect everything we might need
            dynamic_outputs = DEFAULT_DYNAMIC_COLLECTION_PATTERN[:]

            # Collect dataset collector descriptions for proper pattern matching in Pulsar
            # These will be used for pattern matching with full support for directory, recurse, match_relative_path
            # Only if Pulsar version supports it (>= 0.15.13)
            # Only include FilePatternDatasetCollectionDescription - ToolProvidedMetadataDatasetCollection
            # uses the dynamic_file_sources mechanism (galaxy.json) and has no patterns for file matching
            if supports_dataset_collectors:
                for output in job_wrapper.tool.outputs.values():
                    if isinstance(output, ToolOutput):
                        dataset_collector_descriptions.extend(
                            [
                                desc.to_dict()
                                for desc in output.dataset_collector_descriptions
                                if isinstance(desc, FilePatternDatasetCollectionDescription)
                            ]
                        )
                for output_collection in job_wrapper.tool.output_collections.values():
                    collector_descs = output_collection.structure.dataset_collector_descriptions
                    if collector_descs:
                        dataset_collector_descriptions.extend(
                            [
                                desc.to_dict()
                                for desc in collector_descs
                                if isinstance(desc, FilePatternDatasetCollectionDescription)
                            ]
                        )

            # Only add raw patterns to dynamic_outputs if we don't have dataset collector descriptions
            # (dataset collectors provide more precise matching with directory restrictions)
            else:
                # grab discovered outputs...
                dynamic_outputs.extend(job_wrapper.tool.output_discover_patterns)
            if tool_provided_metadata_dynamic_output is not None:
                # Grab explicitly enabled tool-provided metadata also.
                dynamic_outputs.append(tool_provided_metadata_dynamic_output)
            output_files = self.get_output_files(job_wrapper)
            work_dir_outputs = self.get_work_dir_outputs(job_wrapper)
        if any(variable.required for variable in tool.runtime_environment_variables):
            dynamic_outputs = [*(dynamic_outputs or []), re.escape(RUNTIME_ENVIRONMENT_WARNING_FILE)]
        client_outputs = ClientOutputs(
            working_directory=job_wrapper.tool_working_directory,
            metadata_directory=metadata_directory,
            work_dir_outputs=work_dir_outputs,
            output_files=output_files,
            version_file=job_wrapper.get_version_string_path(),
            dynamic_outputs=dynamic_outputs,
            dynamic_file_sources=dynamic_file_sources,
            dataset_collector_descriptions=dataset_collector_descriptions,
        )
        return client_outputs

    @staticmethod
    def pulsar_version(remote_job_config) -> Version:
        pulsar_version = Version(remote_job_config.get("pulsar_version", "0.6.0"))
        return pulsar_version

    @staticmethod
    def submitted_pulsar_version(job_metrics_directory: str, run_results) -> Version:
        """The version a job was submitted for, so finishing it makes the same decisions."""
        if target_version := PulsarPlugin.read_target_version(job_metrics_directory):
            return Version(target_version)
        # Submitted before Galaxy recorded it.
        return PulsarJobRunner.pulsar_version(run_results)

    @staticmethod
    def check_job_config(remote_job_config, check_features=None):
        check_features = check_features or {}
        # 0.6.0 was newest Pulsar version that did not report it's version.
        pulsar_version = PulsarJobRunner.pulsar_version(remote_job_config)
        needed_version = Version("0.0.0")
        log.info(f"pulsar_version is {pulsar_version}")
        for feature, needed in list(check_features.items()) + [("_default_", True)]:
            if not needed:
                continue
            if pulsar_version < MINIMUM_PULSAR_VERSIONS[feature]:
                needed_version = max(needed_version, MINIMUM_PULSAR_VERSIONS[feature])
        if pulsar_version < needed_version:
            raise UnsupportedPulsarException(needed_version)

    @staticmethod
    def __dependencies_description(job_wrapper, dependency_resolution):
        if dependency_resolution != "remote":
            return None
        requirements = job_wrapper.tool.requirements
        installed_tool_dependencies = job_wrapper.tool.installed_tool_dependencies
        return dependencies.DependenciesDescription(
            requirements=requirements,
            installed_tool_dependencies=installed_tool_dependencies,
        )

    @staticmethod
    def __remote_metadata(pulsar_client):
        remote_metadata = string_as_bool_or_none(pulsar_client.destination_params.get("remote_metadata", False))
        return remote_metadata

    @staticmethod
    def __check_object_store_staging(pulsar_client, rewrite_parameters):
        staging = pulsar_client.destination_params.get("object_store_staging")
        if staging is None:
            return
        if staging not in OBJECT_STORE_STAGING_MODES:
            raise GalaxyMisconfiguredException(
                f"object_store_staging must be one of {OBJECT_STORE_STAGING_MODES}, not {staging!r}"
            )
        if not rewrite_parameters:
            # Galaxy would hand Pulsar its own paths, with no object store identity to stage by.
            raise GalaxyMisconfiguredException("object_store_staging needs rewrite_parameters")
        # Galaxy no longer pulls these inputs into its cache, so an action reading their path finds nothing.
        if pulsar_client.default_file_action not in URL_FILE_ACTIONS:
            raise GalaxyMisconfiguredException(
                "object_store_staging needs a default_file_action of "
                f"{' or '.join(URL_FILE_ACTIONS)}, "
                f"not {pulsar_client.default_file_action!r}"
            )

    @staticmethod
    def __remote_container_handling(pulsar_client):
        remote_container_handling = string_as_bool_or_none(
            pulsar_client.destination_params.get("remote_container_handling", False)
        )
        return remote_container_handling

    @staticmethod
    def __use_remote_datatypes_conf(pulsar_client):
        """Use remote metadata datatypes instead of Galaxy's.

        When setting remote metadata, use integrated datatypes from this
        Galaxy instance or use the datatypes config configured via the remote
        Pulsar.

        Both options are broken in different ways for same reason - datatypes
        may not match. One can push the local datatypes config to the remote
        server - but there is no guarentee these datatypes will be defined
        there. Alternatively, one can use the remote datatype config - but
        there is no guarentee that it will contain all the datatypes available
        to this Galaxy.
        """
        use_remote_datatypes = string_as_bool_or_none(
            pulsar_client.destination_params.get("use_remote_datatypes", False)
        )
        return use_remote_datatypes

    @staticmethod
    def __rewrite_parameters(pulsar_client):
        return string_as_bool_or_none(pulsar_client.destination_params.get("rewrite_parameters", False)) or False

    def __build_metadata_configuration(
        self,
        client,
        job_wrapper,
        remote_metadata,
        remote_job_config,
        compute_environment: Optional["PulsarComputeEnvironment"] = None,
    ):
        metadata_kwds: dict[str, Any] = {}
        if remote_metadata:
            working_directory = remote_job_config["working_directory"]
            metadata_directory = remote_job_config["metadata_directory"]
            # For metadata calculation, we need to build a list of of output
            # file objects with real path indicating location on Galaxy server
            # and false path indicating location on compute server. Since the
            # Pulsar disables from_work_dir copying as part of the job command
            # line we need to take the list of output locations on the Pulsar
            # server (produced by job_wrapper.job_io.get_output_fnames() and for
            # each work_dir output substitute the effective path on the Pulsar
            # server relative to the remote working directory as the
            # false_path to send the metadata command generation module.
            # The output's regular remote path goes along as fallback_path:
            # like the job script's copy, metadata keeps what the tool wrote
            # there unless the work_dir path matches exactly one file.
            work_dir_outputs = self.get_work_dir_outputs(job_wrapper, tool_working_directory=working_directory)
            outputs = job_wrapper.job_io.get_output_fnames()
            outputs_to_working_directory = job_wrapper.outputs_to_working_directory

            def remote_output_path(output: DatasetPath):
                if compute_environment:
                    return compute_environment.path_mapper.remote_output_path_rewrite(str(output))
                return str(output)

            # Keys must match the destination paths chosen by BaseJobRunner.get_work_dir_outputs.
            # copy fixes 'test/integration/test_pulsar_embedded_remote_metadata.py::test_tools[job_properties]'
            destination_to_output = {
                (o.false_path if outputs_to_working_directory else o.real_path): copy.copy(o) for o in outputs
            }
            # Extended metadata reads from_work_dir outputs in place, Pulsar doesn't collect them (see
            # __client_outputs). So the directory of a precreate_directory output, which get_work_dir_outputs
            # pairs with the extra files path, must be copied next to the output path metadata sees.
            extended_metadata = job_wrapper.get_destination_configuration("metadata_strategy", None) == "extended"
            extra_files_path_to_output = {o.false_extra_files_path: o for o in destination_to_output.values()}
            rewritten_outputs = []
            directory_outputs = []
            for pulsar_workdir_path, destination in work_dir_outputs:
                work_dir_output = destination_to_output.pop(destination, None)
                if work_dir_output:
                    work_dir_output.fallback_path = remote_output_path(work_dir_output)
                    work_dir_output.false_path = pulsar_workdir_path
                    rewritten_outputs.append(work_dir_output)
                elif extended_metadata and (directory_output := extra_files_path_to_output.get(destination)):
                    directory_outputs.append((pulsar_workdir_path, directory_output))

            for output in destination_to_output.values():
                if compute_environment:
                    output.false_path = remote_output_path(output)
                rewritten_outputs.append(output)

            metadata_kwds["output_fnames"] = rewritten_outputs
            # After the loop above, which rewrites the output paths to the ones metadata sees.
            work_dir_directory_outputs = []
            for pulsar_workdir_path, output in directory_outputs:
                extra_files_path = dataset_path_to_extra_path(str(output))
                # get_work_dir_outputs precreated this directory, so if it's missing the output was purged.
                precreated = extra_files_path == output.false_extra_files_path
                work_dir_directory_outputs.append((pulsar_workdir_path, extra_files_path, precreated))
            metadata_kwds["work_dir_directory_outputs"] = work_dir_directory_outputs
            remote_system_properties = remote_job_config.get("system_properties", {})
            remote_galaxy_home = remote_system_properties.get("galaxy_home")
            if not job_wrapper.use_metadata_binary:
                if not remote_galaxy_home:
                    raise Exception(NO_REMOTE_GALAXY_FOR_METADATA_MESSAGE)
                metadata_kwds["exec_dir"] = remote_galaxy_home
                metadata_kwds["compute_tmp_dir"] = metadata_directory
                metadata_kwds["config_root"] = remote_galaxy_home
                default_config_file = os.path.join(remote_galaxy_home, "config/galaxy.ini")
                metadata_kwds["config_file"] = remote_system_properties.get("galaxy_config_file", default_config_file)
                metadata_kwds["dataset_files_path"] = remote_system_properties.get("galaxy_dataset_files_path", None)
            if PulsarJobRunner.__use_remote_datatypes_conf(client):
                remote_datatypes_config = remote_system_properties.get("galaxy_datatypes_config_file")
                if not remote_datatypes_config:
                    log.warning(NO_REMOTE_DATATYPES_CONFIG)
                    if not remote_galaxy_home:
                        raise Exception(NO_REMOTE_GALAXY_FOR_METADATA_MESSAGE)
                    remote_datatypes_config = os.path.join(remote_galaxy_home, "datatypes_conf.xml")
                metadata_kwds["datatypes_config"] = remote_datatypes_config
            else:
                datatypes_config = os.path.join(job_wrapper.working_directory, "registry.xml")
                self.app.datatypes_registry.to_xml_file(path=datatypes_config)
                # Ensure this file gets pushed out to the remote config dir.
                job_wrapper.extra_filenames.append(datatypes_config)
                metadata_kwds["datatypes_config"] = datatypes_config
        return metadata_kwds

    def __async_update(self, full_status: dict[str, Any]) -> None:
        galaxy_job_id = None
        remote_job_id = None
        try:
            remote_job_id = full_status["job_id"]
            job = self.__job_for_update(remote_job_id)
            galaxy_job_id = job.id
            job_queue = self.app.job_manager.job_handler.job_queue
            assert isinstance(job_queue, JobHandlerQueue)
            # Decide before building the JobWrapper, which recreates the job's working directory,
            # and before claiming the job: pulsar-relay delivers every message to every handler.
            if self._ignores_update_for(job):
                return
            if full_status["status"] in ("complete", "cancelled") and job.state in (
                model.Job.states.OK,
                model.Job.states.ERROR,
            ):
                # Pulsar publishes a status update again until Galaxy acknowledges it, so a job can be
                # finished already. Finishing it again would collect the outputs of an ok job a second
                # time, and report the error of a failed one again and possibly replace its message.
                # A deleted job is finished to clean up after it, its first update arrives in that state.
                log.debug(
                    "(%s) Ignoring repeated '%s' status update for job in state '%s'",
                    job.id,
                    full_status["status"],
                    job.state,
                )
                return
            if full_status["status"] in ("complete", "cancelled") and job.handler != self.app.config.server_name:
                # Claim the job: startup recovery only picks up jobs whose handler is this
                # server, and the terminal message arrived here rather than at the old owner.
                # Commit now - the finish work runs on another thread with its own session.
                job.handler = self.app.config.server_name
                self.sa_session.commit()
            job_wrapper = job_queue.persisted_job_wrapper(job)
            job_state = self._job_state(job, job_wrapper)
            self._update_job_state_for_status(job_state, full_status["status"], full_status=full_status)
        except Exception:
            log.exception(f"Failed to update Pulsar job status for job_id ({galaxy_job_id}/{remote_job_id})")
            raise
            # Nothing else to do? - Attempt to fail the job?
        finally:
            # Status updates can be hours apart. Release the connection, which the database
            # may close in the meantime, rather than keep it in an open transaction.
            self.sa_session.remove()

    def __job_for_update(self, remote_job_id: str) -> model.Job:
        try:
            return self.__load_job(remote_job_id)
        except DBAPIError as e:
            if not e.connection_invalidated:
                raise
            # The database closed the connection, e.g. when it restarted. SQLAlchemy has invalidated the
            # pool's other connections too, so the job can be loaded on a new one. Nothing was done yet.
            log.warning("Database connection lost while handling a Pulsar status update, retrying: %s", e)
            self.sa_session.remove()
            return self.__load_job(remote_job_id)

    def __load_job(self, remote_job_id: str) -> model.Job:
        galaxy_job_id: int | str
        if len(remote_job_id) == 32:
            # It is a UUID - assign_ids = uuid in destination params...
            stmt = select(model.Job.id).filter(model.Job.job_runner_external_id == remote_job_id)
            galaxy_job_id = self.app.model.session.execute(stmt).scalar_one()
        else:
            galaxy_job_id = remote_job_id
        job = self.sa_session.get(model.Job, galaxy_job_id)
        assert job is not None
        return job

    def _ignores_update_for(self, job: model.Job) -> bool:
        """Whether this handler leaves a status update to the handler that owns the job.

        An AMQP queue hands each message to one consumer, so whichever handler receives it acts on it.
        pulsar-relay hands every message to every handler polling the topic, so without this check all
        of them would finish the same job at once.
        """
        return bool(self.runner_params.get("relay_url")) and job.handler != self.app.config.server_name


def _check_url_inputs_are_fetched(action_mapper, client_inputs: list[ClientInput]) -> None:
    """Raise if an input staged from a URL gets a file action that reads its path, and Galaxy doesn't have it there.

    Galaxy does not pull such an input into a caching store's cache, so Pulsar would fail on the missing path. An
    input Galaxy reads in place, such as one in a disk store, is at its path for any action, as Pulsar checks.
    """
    for client_input in client_inputs:
        if client_input.extra_files:
            sources = [
                {"path": os.path.join(client_input.path, name), "url": url}
                for name, url in client_input.extra_files.items()
            ]
        elif client_input.url:
            sources = [{"path": client_input.path, "url": client_input.url}]
        else:
            continue
        for source in sources:
            action = action_mapper.action(source, path_type.INPUT)
            if not isinstance(action, BaseRemoteTransferAction) and not os.path.exists(source["path"]):
                raise GalaxyMisconfiguredException(
                    f"object_store_staging stages {source['path']} from a URL, but the "
                    f"destination's file_actions give it the {action.action_type!r} action, which reads its path, "
                    f"and Galaxy has not pulled it there. Stage it with {' or '.join(URL_FILE_ACTIONS)}."
                )


def _lacks_exit_code(full_status: dict[str, Any]) -> bool:
    """Whether a Pulsar manager on a POSIX host found no exit code for a job it reports as complete.

    Its job script records the tool's exit code right after the command, so the command did not get that far.
    A cancelled job was killed through Pulsar at Galaxy's request, which stops the script before that point.
    A status the client built from what Kubernetes, TES or GCP Batch report has no ``returncode`` entry,
    and a Windows host only records an exit code for jobs its unqueued manager runs.
    """
    if full_status.get("status") != "complete":
        return False
    if "returncode" not in full_status or full_status["returncode"] is not None:
        return False
    return (full_status.get("system_properties") or {}).get("separator") != "\\"


def _unmet_required_version(job_metrics_directory: str, full_status: dict[str, Any]) -> str | None:
    """The Pulsar version a finished job's outputs needed, if the server reported an older one.

    Galaxy can only assume its own client's version for a server it reaches over a message queue,
    the server's own version first arrives in the final status. A status the client built from what
    Kubernetes, TES or GCP Batch report has no version.
    """
    required_version = PulsarPlugin.read_required_version(job_metrics_directory)
    server_version = full_status.get("pulsar_version")
    if required_version and server_version and Version(server_version) < Version(required_version):
        return required_version
    return None


def _reports_job_files(full_status: dict[str, Any] | None) -> TypeGuard[dict[str, Any]]:
    """Whether the Pulsar server listed the job's files, which it does not if it could not read its job directory."""
    return full_status is not None and full_status.get("metadata_directory_contents") is not None


def _apply_remote_runner_state(job_state: AsynchronousJobState, full_status: dict[str, Any] | None) -> str | None:
    """Record why the Pulsar server says a job failed, returning the message for the user if it said."""
    full_status = full_status or {}
    message = full_status.get("runner_state_message")
    runner_state = full_status.get("runner_state")
    if runner_state is None:
        return message
    definition = RUNNER_STATE_DEFINITIONS.get(runner_state) if isinstance(runner_state, str) else None
    if definition is None and not (isinstance(runner_state, str) and REMOTE_RUNNER_STATE.fullmatch(runner_state)):
        log.warning("(%s) Ignoring malformed runner state from Pulsar: %s", job_state.job_id, runner_state)
        return message
    job_state.runner_state = runner_state
    return message or (definition.fail_message if definition else None)


class PulsarLegacyJobRunner(PulsarJobRunner):
    """Flavor of Pulsar job runner mimicking behavior of old LWR runner."""

    destination_defaults = dict(
        rewrite_parameters="false",
        dependency_resolution="local",
    )


class PulsarMQJobRunner(PulsarJobRunner):
    """Flavor of Pulsar job runner with sensible defaults for message queue communication."""

    use_mq = True
    poll = False

    destination_defaults = dict(
        default_file_action="remote_transfer",
        rewrite_parameters="true",
        dependency_resolution="remote",
        jobs_directory=PARAMETER_SPECIFICATION_REQUIRED,
        url=PARAMETER_SPECIFICATION_IGNORED,
        private_token=PARAMETER_SPECIFICATION_IGNORED,
    )


DEFAULT_PULSAR_CONTAINER = "galaxy/pulsar-pod-staging:0.15.0.2"
COEXECUTION_DESTINATION_DEFAULTS = {
    "default_file_action": "remote_transfer",
    "rewrite_parameters": "true",
    "pulsar_container_image": DEFAULT_PULSAR_CONTAINER,
    "remote_container_handling": True,
    "url": PARAMETER_SPECIFICATION_IGNORED,
    "private_token": PARAMETER_SPECIFICATION_IGNORED,
}


class PulsarCoexecutionJobRunner(PulsarJobRunner):
    runs_job_script_in_container = True

    destination_defaults = COEXECUTION_DESTINATION_DEFAULTS


KUBERNETES_DESTINATION_DEFAULTS: dict[str, Any] = {"k8s_enabled": True, **COEXECUTION_DESTINATION_DEFAULTS}

KUBERNETES_CLIENT_MANAGER_KWARGS = {"k8s_enabled": True}


class PulsarKubernetesJobRunner(PulsarCoexecutionJobRunner):
    destination_defaults = KUBERNETES_DESTINATION_DEFAULTS
    use_mq = True
    poll = True  # Poll so we can check API for pod IP for ITs.
    client_manager_kwargs = KUBERNETES_CLIENT_MANAGER_KWARGS


TES_DESTINATION_DEFAULTS: dict[str, Any] = {
    "tes_url": PARAMETER_SPECIFICATION_REQUIRED,
    **COEXECUTION_DESTINATION_DEFAULTS,
}

TES_CLIENT_MANAGER_KWARGS = {"tes_enabled": True}


class PulsarTesJobRunner(PulsarCoexecutionJobRunner):
    destination_defaults = TES_DESTINATION_DEFAULTS
    client_manager_kwargs = TES_CLIENT_MANAGER_KWARGS
    use_mq = True
    poll = False


GCP_DESTINATION_DEFAULTS: dict[str, Any] = {
    "project_id": PARAMETER_SPECIFICATION_REQUIRED,
    **COEXECUTION_DESTINATION_DEFAULTS,
}
GCP_BATCH_CLIENT_MANAGER_KWARGS = {"gcp_batch_enabled": True}


class PulsarGcpBatchJobRunner(PulsarCoexecutionJobRunner):
    use_mq = True
    poll = False

    client_manager_kwargs = GCP_BATCH_CLIENT_MANAGER_KWARGS
    destination_defaults = GCP_DESTINATION_DEFAULTS

    # Destination params seeded from runner-level ``default_<param>`` settings
    # (e.g. ``default_custom_vm_image``). Destination values override the
    # runner-level default. See ``BaseJobRunner.runner_default_destination_params``.
    runner_default_destination_params = ["custom_vm_image"]


class PulsarRESTJobRunner(PulsarJobRunner):
    """Flavor of Pulsar job runner with sensible defaults for RESTful usage."""

    destination_defaults = dict(
        default_file_action="transfer",
        rewrite_parameters="true",
        dependency_resolution="remote",
        url=PARAMETER_SPECIFICATION_REQUIRED,
    )


class PulsarEmbeddedJobRunner(PulsarJobRunner):
    """Flavor of Puslar job runner that runs Pulsar's server code directly within Galaxy.

    This is an appropriate job runner for when the desire is to use Pulsar staging
    but their is not need to run a remote service.
    """

    destination_defaults = dict(
        default_file_action="copy",
        rewrite_parameters="true",
        dependency_resolution="remote",
    )
    default_build_pulsar_app = True


class PulsarEmbeddedMQJobRunner(PulsarMQJobRunner):
    default_build_pulsar_app = True


def _stores_outputs_by_uuid(object_store, job: model.Job) -> bool:
    """Whether every store the job's outputs, declared or new, may be kept in lays objects out by uuid."""
    outputs = [
        *(association.dataset.dataset for association in job.output_datasets if association.dataset),
        *(association.dataset.dataset for association in job.output_library_datasets if association.dataset),
    ]
    store_ids = {job.object_store_id, *(job.object_store_id_overrides or {}).values()} - {None}
    backends = (
        [object_store.get_concrete_store_by_object_store_id(store_id) for store_id in store_ids]
        if store_ids
        else object_store.get_concrete_store_backends()
    )
    return all(object_store.get_store_by(dataset) == "uuid" for dataset in outputs if dataset) and all(
        backend.store_by == "uuid" for backend in backends if backend is not None
    )


class PulsarComputeEnvironment(ComputeEnvironment):
    def __init__(self, pulsar_client, job_wrapper, remote_job_config):
        self.pulsar_client = pulsar_client
        self.job_wrapper = job_wrapper
        self.local_path_config = job_wrapper.default_compute_environment()

        self.path_rewrites_unstructured = {}
        self.path_rewrites_input_extra = {}
        self.path_rewrites_input_metadata = {}
        # For object_store_staging: by local path, each metadata file's id and each extra files
        # directory's dataset id and file names.
        self.object_store_staging = pulsar_client.destination_params.get("object_store_staging")
        self.input_metadata_file_ids: dict[str, int] = {}
        self.input_extra_files: dict[str, tuple[int, list[str]]] = {}
        # Set when outputs are uploaded to targets Galaxy issues (see PulsarJobRunner._output_staging).
        self.output_targets_url: str | None = None

        # job_wrapper.prepare is going to expunge the job backing the following
        # computations, so precalculate these paths.
        self.path_mapper = PathMapper(pulsar_client, remote_job_config, self.local_path_config.working_directory())
        self._config_directory = remote_job_config["configs_directory"]
        self._job_directory = remote_job_config["job_directory"]
        self._working_directory = remote_job_config["working_directory"]
        self._sep = remote_job_config["system_properties"]["separator"]
        self._tool_dir = remote_job_config["tools_directory"]
        self._tmp_dir = remote_job_config.get("tmp_dir")
        self._shared_home_dir = remote_job_config.get("shared_home_dir")
        version_path = self.local_path_config.version_path()
        new_version_path = self.path_mapper.remote_version_path_rewrite(version_path)
        if new_version_path:
            version_path = new_version_path
        self._version_path = version_path

    def output_names(self):
        # Maybe this should use the path mapper, but the path mapper just uses basenames
        return self.job_wrapper.job_io.get_output_basenames()

    def input_path_rewrite(self, dataset):
        if self.object_store_staging in OBJECT_STORE_STAGING_MODES:
            # Staged by identity: only the input's path is needed here, not its bytes.
            local_input_path = str(self.job_wrapper.job_io.get_input_path(dataset, sync_cache=False))
        else:
            local_input_path_rewrite = self.local_path_config.input_path_rewrite(dataset)
            if local_input_path_rewrite is not None:
                local_input_path = local_input_path_rewrite
            else:
                local_input_path = dataset.get_file_name()
        remote_path = self.path_mapper.remote_input_path_rewrite(local_input_path)
        return remote_path

    def output_path_rewrite(self, dataset):
        local_output_path_rewrite = self.local_path_config.output_path_rewrite(dataset)
        if local_output_path_rewrite is not None:
            local_output_path = local_output_path_rewrite
        else:
            local_output_path = dataset.get_file_name()
        remote_path = self.path_mapper.remote_output_path_rewrite(local_output_path)
        return remote_path

    def input_extra_files_rewrite(self, dataset):
        input_path_rewrite = self.input_path_rewrite(dataset)
        if input_path_rewrite is None:
            # Pulsar reads unstaged inputs in place, so their extra files stay where Galaxy keeps them.
            return self.local_path_config.input_extra_files_rewrite(dataset)
        remote_extra_files_path_rewrite = dataset_path_to_extra_path(input_path_rewrite)
        # A materialized deferred input has no object store identity; its extra files are staged by path.
        if self.object_store_staging in OBJECT_STORE_STAGING_MODES and dataset.dataset.id is not None:
            local_extra_files_path = dataset.dataset.get_extra_files_path(sync_cache=False)
            if local_extra_files_path not in self.input_extra_files:
                # Listed now, so a store that can't list fails the job while it is prepared.
                try:
                    names = dataset.dataset.list_extra_files()
                except NotImplementedError as e:
                    raise GalaxyMisconfiguredException(
                        f"object_store_staging cannot stage the extra files of dataset "
                        f"{dataset.dataset.id} from its object store ({e}); stage this destination's inputs by path, "
                        "without object_store_staging."
                    ) from e
                self.input_extra_files[local_extra_files_path] = (dataset.dataset.id, names)
        else:
            local_extra_files_path = dataset.extra_files_path
        self.path_rewrites_input_extra[local_extra_files_path] = remote_extra_files_path_rewrite
        return remote_extra_files_path_rewrite

    def output_extra_files_rewrite(self, dataset):
        output_path_rewrite = self.output_path_rewrite(dataset)
        if output_path_rewrite is None:
            return self.local_path_config.output_extra_files_rewrite(dataset)
        remote_extra_files_path_rewrite = dataset_path_to_extra_path(output_path_rewrite)
        return remote_extra_files_path_rewrite

    def input_metadata_rewrite(self, dataset, metadata_name, metadata_file):
        # A metadata file regenerated for a materialized deferred input has no object store identity.
        staged_by_identity = (
            self.object_store_staging in OBJECT_STORE_STAGING_MODES
            and isinstance(metadata_file, model.MetadataFile)
            and metadata_file.id is not None
        )
        # May technically be incorrect to not pass through local_path_config.input_metadata_rewrite
        # first but that adds untested logic that wouln't ever be used.
        if staged_by_identity:
            metadata_val = metadata_file.get_file_name(sync_cache=False)
        else:
            metadata_val = metadata_file.get_file_name()
        remote_input_path = self.path_mapper.remote_input_path_rewrite(
            metadata_val, client_input_path_type=CLIENT_INPUT_PATH_TYPES.INPUT_METADATA_PATH
        )
        if remote_input_path:
            log.info(f"input_metadata_rewrite is {remote_input_path} from {metadata_val}")
            self.path_rewrites_input_metadata[metadata_val] = remote_input_path
            if staged_by_identity:
                self.input_metadata_file_ids[metadata_val] = metadata_file.id
            return remote_input_path

        # No rewrite...
        return None

    def unstructured_path_rewrite(self, parameter_value):
        path_rewrites_unstructured = self.path_rewrites_unstructured
        if parameter_value in path_rewrites_unstructured:
            # Path previously mapped, use previous mapping.
            return path_rewrites_unstructured[parameter_value]

        rewrite, new_unstructured_path_rewrites = self.path_mapper.check_for_arbitrary_rewrite(parameter_value)
        if rewrite:
            path_rewrites_unstructured.update(new_unstructured_path_rewrites)
            return rewrite
        else:
            # Did not need to rewrite, use original path or value.
            return None

    def container_path_rewrite(self, container_path):
        # Container images are resolved against the Galaxy-side filesystem but
        # read on the compute node, which may expose them at a different path
        # (e.g. cvmfsexec mountrepo mode). A destination ``file_actions`` rule
        # with ``path_types: container`` remaps the image; unlike unstructured
        # paths, container images are never staged.
        #
        # getattr guards older pulsar-galaxy-lib releases lacking the method
        # (added in galaxyproject/pulsar#475); drop once the pin requires it.
        check = getattr(self.path_mapper, "check_for_container_rewrite", None)
        return check(container_path) if check else None

    def working_directory(self):
        return self._working_directory

    def remote_evaluation_job_io(self, job_io):
        io_dict = job_io.to_dict()
        io_dict["working_directory"] = self._job_directory
        io_dict["outputs_directory"] = "outputs"
        io_dict["outputs_to_working_directory"] = False
        for name in ("tool_directory", "version_path", "home_directory", "tmp_directory", "new_file_path"):
            io_dict[name] = getattr(self, name)()
        io_dict["tool_dir"] = self.tool_directory()
        return io_dict

    def remote_evaluation_unstructured_paths(self):
        return self.path_rewrites_unstructured

    def env_config_directory(self):
        return self.config_directory()

    def config_directory(self):
        return self._config_directory

    def new_file_path(self):
        return self.working_directory()  # Problems with doing this?

    def sep(self):
        return self._sep

    def version_path(self):
        return self._version_path

    def tool_directory(self):
        return self._tool_dir

    def home_directory(self):
        return self._target_to_directory(self.job_wrapper.home_target)

    def tmp_directory(self):
        return self._target_to_directory(self.job_wrapper.tmp_target)

    def _target_to_directory(self, target):
        tmp_dir = self._tmp_dir
        if target is None or (target == "job_tmp_if_explicit" and tmp_dir is None):
            return None
        elif target in ["job_tmp", "job_tmp_if_explicit"]:
            return "$_GALAXY_JOB_TMP_DIR"
        elif target == "shared_home":
            return self._shared_home_dir
        elif target == "job_home":
            return "$_GALAXY_JOB_HOME_DIR"
        elif target == "pwd":
            return self.working_directory()
        else:
            raise Exception(f"Unknown target type [{target}]")

    def galaxy_url(self):
        return self.job_wrapper.get_destination_configuration("galaxy_infrastructure_url")

    def get_file_sources_dict(self):
        return self.job_wrapper.job_io.file_sources_dict


class UnsupportedPulsarException(Exception):
    def __init__(self, needed):
        super().__init__(UPGRADE_PULSAR_ERROR % needed)


class GalaxyMisconfiguredException(ConfigurationError):
    """A destination misconfiguration the job fails with, so its message tells users to contact their administrator."""

    def __init__(self, message: str) -> None:
        super().__init__(f"{MISCONFIGURED_ERROR} {message}")
