"""Unit tests for Pulsar job runner utility methods and client construction."""

import logging
import os
import queue
import re
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)
from unittest import mock
from unittest.mock import MagicMock
from urllib.parse import (
    parse_qs,
    urlparse,
)
from uuid import uuid4

import pytest
from packaging.version import Version
from pulsar.client.action_mapper import FileActionMapper
from pulsar.client.client import (
    JobClient,
    MessageJobClient,
    RelayJobClient,
)
from pulsar.client.gcp import (
    GcpMessageCoexecutionJobClient,
    GcpPollingCoexecutionJobClient,
)
from pulsar.client.kubernetes import (
    K8sMessageCoexecutionJobClient,
    K8sPollingCoexecutionJobClient,
)
from pulsar.client.server_interface import (
    HttpPulsarInterface,
    LocalPulsarInterface,
)
from pulsar.client.tes import (
    TesMessageCoexecutionJobClient,
    TesPollingCoexecutionJobClient,
)

from galaxy import model
from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
)
from galaxy.job_execution.datasets import DatasetPath
from galaxy.job_metrics.instrumenters.pulsar import PulsarPlugin
from galaxy.jobs.runners import (
    AsynchronousJobRunner,
    AsynchronousJobState,
    JobState,
    pulsar as pulsar_runner,
)
from galaxy.jobs.runners.pulsar import (  # type: ignore[attr-defined]
    build_client_manager,
    effective_dependency_resolution,
    FAILED_REMOTE_ERROR,
    LOST_REMOTE_ERROR,
    MINIMUM_PULSAR_VERSIONS,
    MISSING_EXIT_CODE_REMOTE_ERROR,
    OUTDATED_PULSAR_REMOTE_ERROR,
    PulsarComputeEnvironment,
    PulsarFinishJobResult,
    PulsarJobRunner,
)
from galaxy.jobs.runners.runner_state_definitions import RUNNER_STATE_DEFINITIONS
from galaxy.jobs.runners.state_handlers import resubmit
from galaxy.model import HistoryDatasetAssociation
from galaxy.model.metadata import MetadataTempFile
from galaxy.model.unittest_utils import GalaxyDataTestApp
from galaxy.security.idencoding import IdEncodingHelper
from galaxy.security.staging_signer import StagingUrlSigner
from galaxy.tool_util.output_checker import DETECTED_JOB_STATE


@dataclass
class MockContainer:
    container_id: str = "busybox"
    image_identifier_is_path: bool = True
    resolve_dependencies: bool = False


class _ComputeEnvironment:
    """Minimal stand-in exposing only container_path_rewrite."""

    def __init__(self, rewrites):
        self._rewrites = rewrites

    def container_path_rewrite(self, path):
        return self._rewrites.get(path)


IMAGE = "/cvmfs/singularity.galaxyproject.org/all/img"
REWRITTEN = "/job/dir/.cvmfsexec/dist/cvmfs/singularity.galaxyproject.org/all/img"


def test_rewrite_container_applies_compute_environment_rewrite():
    container = MockContainer(IMAGE)
    compute_environment = _ComputeEnvironment({IMAGE: REWRITTEN})
    PulsarJobRunner._rewrite_container_for_compute_environment(container, compute_environment)
    assert container.container_id == REWRITTEN


def test_rewrite_container_noop_without_matching_rule():
    # container_path_rewrite returns None when no file_actions rule matches.
    container = MockContainer(IMAGE)
    compute_environment = _ComputeEnvironment({})
    PulsarJobRunner._rewrite_container_for_compute_environment(container, compute_environment)
    assert container.container_id == IMAGE


def test_rewrite_container_noop_when_identifier_not_a_path():
    # A registry/docker:// identifier is resolved by the compute node itself;
    # never route it through the path rewriter even if a rule would match.
    container = MockContainer("docker://quay.io/biocontainers/bwa", image_identifier_is_path=False)
    compute_environment = _ComputeEnvironment({"docker://quay.io/biocontainers/bwa": REWRITTEN})
    PulsarJobRunner._rewrite_container_for_compute_environment(container, compute_environment)
    assert container.container_id == "docker://quay.io/biocontainers/bwa"


def test_rewrite_container_noop_without_compute_environment():
    # No compute environment => not rewrite_parameters mode; leave image as-is.
    container = MockContainer(IMAGE)
    PulsarJobRunner._rewrite_container_for_compute_environment(container, None)
    assert container.container_id == IMAGE


def test_rewrite_container_noop_without_container():
    # Should not raise when there is no resolved container.
    compute_environment = _ComputeEnvironment({IMAGE: REWRITTEN})
    PulsarJobRunner._rewrite_container_for_compute_environment(None, compute_environment)


def test_finishing_uses_the_version_the_job_was_submitted_for(tmp_path):
    PulsarPlugin.write_version_target(
        str(tmp_path), client_version="0.15.16", target_version="0.15.0.dev1", source="container_image"
    )
    assert PulsarJobRunner.submitted_pulsar_version(str(tmp_path), {}) == Version("0.15.0.dev1")
    assert PulsarJobRunner.submitted_pulsar_version(str(tmp_path), {"pulsar_version": "0.16.0"}) == Version(
        "0.15.0.dev1"
    )


def test_finishing_a_job_submitted_before_versions_were_recorded(tmp_path):
    assert PulsarJobRunner.submitted_pulsar_version(str(tmp_path), {"pulsar_version": "0.15.13"}) == Version("0.15.13")
    assert PulsarJobRunner.submitted_pulsar_version(str(tmp_path), {}) == Version("0.6.0")


def test_finish_job_describes_outputs_for_the_submitted_version(tmp_path, monkeypatch):
    metadata_directory = tmp_path / "metadata"
    PulsarPlugin.write_version_target(
        str(metadata_directory), client_version="0.15.16", target_version="0.15.16", source="destination"
    )
    # Polling coexecution status comes from the platform and carries no version at all.
    client = SimpleNamespace(full_status=lambda: {}, destination_params={})
    job_wrapper = SimpleNamespace(
        job_id=1,
        working_directory=str(tmp_path),
        cleanup_job="never",
        get_state=lambda: model.Job.states.RUNNING,
    )
    job_state = cast(Any, object.__new__(AsynchronousJobState))
    job_state.job_wrapper = job_wrapper
    described_for = []
    runner = cast(Any, object.__new__(PulsarJobRunner))
    runner.get_client_from_state = lambda job_state: client
    runner._PulsarJobRunner__client_outputs = lambda client, job_wrapper, version: described_for.append(version)
    runner._complete_staged_job = lambda *args, **kwargs: None
    monkeypatch.setattr(pulsar_runner, "pulsar_finish_job", lambda **kwargs: False)
    runner.finish_job(job_state)
    assert described_for == [Version("0.15.16")]


class RecordingClient:
    def __init__(self, destination_params, **kwargs):
        self.destination_params = destination_params
        self.killed = False
        for key, value in kwargs.items():
            setattr(self, key, value)

    def kill(self):
        self.killed = True


class RecordingClientManager:
    def __init__(self):
        self.calls = []
        self.clients = []

    def get_client(self, destination_params, **kwargs):
        self.calls.append((destination_params, kwargs))
        client = RecordingClient(destination_params, **kwargs)
        self.clients.append(client)
        return client


def _runner():
    """A runner with just enough wired up to build clients."""
    runner = cast(Any, object.__new__(PulsarJobRunner))
    runner.app = SimpleNamespace(
        security=SimpleNamespace(encode_id=lambda job_id, kind=None: f"enc{job_id}"),
        config=SimpleNamespace(nginx_upload_job_files_path=None),
    )
    runner.galaxy_url = "http://galaxy.example"
    runner.client_manager = RecordingClientManager()
    return runner


@pytest.mark.parametrize(
    "options,destination,message_class,polling_class",
    [
        ({"k8s_enabled": True}, {"k8s_enabled": True}, K8sMessageCoexecutionJobClient, K8sPollingCoexecutionJobClient),
        (
            {"tes_enabled": True},
            {"tes_url": "http://tes.example"},
            TesMessageCoexecutionJobClient,
            TesPollingCoexecutionJobClient,
        ),
        (
            {"gcp_batch_enabled": True},
            {"project_id": "test-project"},
            GcpMessageCoexecutionJobClient,
            GcpPollingCoexecutionJobClient,
        ),
    ],
)
@pytest.mark.parametrize("messaging", [False, True])
def test_real_client_manager_selects_coexecution_backend(options, destination, message_class, polling_class, messaging):
    """Galaxy's factory must retain every backend for both status transports."""
    runner = _runner()
    runner.client_manager = build_client_manager(**options, **({"amqp_url": "memory://"} if messaging else {}))
    try:
        client = runner.get_client(destination, 543)
        assert isinstance(client, message_class if messaging else polling_class)
        assert client.job_id == "543"
        assert client.job_directory
    finally:
        runner.client_manager.shutdown()


@pytest.mark.parametrize(
    "options,expected_class",
    [
        ({}, JobClient),
        ({"job_manager": SimpleNamespace()}, JobClient),
        ({"amqp_url": "memory://"}, MessageJobClient),
        (
            {"relay_url": "https://relay.example", "relay_username": "test", "relay_password": "test"},
            RelayJobClient,
        ),
    ],
    ids=["http", "local", "amqp", "relay"],
)
def test_real_client_manager_preserves_standard_transports(options, expected_class):
    runner = _runner()
    runner.client_manager = build_client_manager(**options)
    try:
        client = runner.get_client({"url": "http://pulsar.example", "jobs_directory": "/jobs"}, 543)
        assert isinstance(client, expected_class)
        assert client.job_id == "543"
        if expected_class is JobClient:
            expected_interface = LocalPulsarInterface if "job_manager" in options else HttpPulsarInterface
            assert isinstance(client.job_manager_interface, expected_interface)
    finally:
        runner.client_manager.shutdown()


def _job_state(galaxy_job_id, external_id):
    job = SimpleNamespace(get_job_runner_external_id=lambda: external_id)
    job_wrapper = SimpleNamespace(job_id=galaxy_job_id, get_job=lambda: job)
    return SimpleNamespace(
        job_destination=SimpleNamespace(params={"url": "http://pulsar.example"}),
        job_wrapper=job_wrapper,
        job_id=external_id or str(galaxy_job_id),
    )


def test_get_client_omits_external_id_when_absent():
    runner = _runner()
    runner.get_client({}, 543)
    _destination_params, kwargs = runner.client_manager.calls[0]
    assert "external_id" not in kwargs
    assert kwargs["job_id"] == "543"


def test_get_client_passes_external_id_through():
    runner = _runner()
    runner.get_client({}, 543, external_id="tes-task-abc")
    _destination_params, kwargs = runner.client_manager.calls[0]
    assert kwargs["external_id"] == "tes-task-abc"
    # The Galaxy id still drives the job files and token endpoints.
    assert kwargs["job_id"] == "543"
    assert "enc543" in kwargs["files_endpoint"]


def test_get_client_from_state_supplies_the_recorded_external_id():
    """TES status polling has to use the id returned by create_task."""
    runner = _runner()
    runner.get_client_from_state(_job_state(543, "tes-task-abc"))
    _destination_params, kwargs = runner.client_manager.calls[0]
    assert kwargs["job_id"] == "543"
    assert kwargs["external_id"] == "tes-task-abc"


def test_get_client_from_state_does_not_invent_an_external_id():
    """job_state.job_id falls back to the Galaxy id; that is not a backend name."""
    runner = _runner()
    runner.get_client_from_state(_job_state(543, None))
    _destination_params, kwargs = runner.client_manager.calls[0]
    assert "external_id" not in kwargs


def test_stop_job_supplies_recorded_external_id_to_kill_client():
    runner = _runner()
    external_id = "tes-task-abc"
    job = SimpleNamespace(
        id=543,
        job_runner_external_id=external_id,
        job_runner_name="pulsar",
        destination_params={"url": "http://pulsar.example", "remote_metadata": True},
        get_external_output_metadata=lambda: [],
    )
    job_wrapper = SimpleNamespace(get_job=lambda: job)

    runner.stop_job(job_wrapper)

    _destination_params, kill_kwargs = runner.client_manager.calls[-1]
    assert kill_kwargs["external_id"] == external_id
    assert runner.client_manager.clients[-1].killed


@pytest.mark.parametrize("remote", [False, True])
def test_metadata_container_uses_execution_host_paths(monkeypatch, remote):
    """Pulsar's staging directory need not exist on the Galaxy host, or vice versa."""
    storage_paths = {"/galaxy/objects"}

    def get_disk_paths(object_store):
        assert not remote, "Remote metadata must not query Galaxy's disk object store"
        return storage_paths

    monkeypatch.setattr("galaxy.jobs.runners.get_disk_paths", get_disk_paths)
    finder = SimpleNamespace(find_container=lambda tool_info, destination_info, job_info: job_info)
    runner = _runner()
    runner.app = SimpleNamespace(container_finder=finder, object_store=object())
    wrapper = SimpleNamespace(
        working_directory="/galaxy/jobs/1",
        job_destination=SimpleNamespace(params={"metadata_config": {"containerize": True}}),
    )
    job_info = runner._get_metadata_container(
        wrapper,
        job_directory_type="pulsar" if remote else "galaxy",
        working_directory="/pulsar/staging/1" if remote else None,
    )
    expected_directory = "/pulsar/staging/1" if remote else "/galaxy/jobs/1"
    assert job_info.working_directory == expected_directory
    assert job_info.job_directory == expected_directory
    assert job_info.output_paths == (set() if remote else storage_paths)


@pytest.mark.parametrize("version", ["26.1.1", "26.2.dev0"])
@pytest.mark.parametrize("image", [None, "registry.example/metadata@sha256:custom"])
def test_metadata_container_tracks_galaxy_release(monkeypatch, version, image):
    profile = float(".".join(version.split(".")[:2]))
    monkeypatch.setattr("galaxy.jobs.runners.VERSION", version)
    monkeypatch.setattr("galaxy.jobs.runners.VERSION_MAJOR", str(profile))
    runner = _runner()
    captured = []

    def find_container(tool_info, destination_info, job_info):
        captured.append(tool_info)
        return object()

    runner.app = SimpleNamespace(container_finder=SimpleNamespace(find_container=find_container))
    config = {"containerize": True}
    if image is not None:
        config["image"] = image
    wrapper = SimpleNamespace(
        working_directory="/galaxy/jobs/1",
        job_destination=SimpleNamespace(params={"metadata_config": config}),
    )
    runner._get_metadata_container(wrapper, job_directory_type="pulsar", working_directory="/pulsar/staging/1")
    tool_info = captured[0]
    assert tool_info.profile == profile
    assert tool_info.tool_version == version
    assert tool_info.container_descriptions[0].identifier == (
        image or f"quay.io/galaxyproject/galaxy-job-execution:{version}"
    )


@pytest.mark.parametrize("remote", [False, True])
def test_requested_metadata_container_must_resolve(monkeypatch, remote):
    monkeypatch.setattr("galaxy.jobs.runners.get_disk_paths", lambda _: set())
    runner = _runner()
    runner.app = SimpleNamespace(
        object_store=object(),
        container_finder=SimpleNamespace(find_container=lambda *args: None),
    )
    wrapper = SimpleNamespace(
        working_directory="/jobs/1",
        job_destination=SimpleNamespace(params={"metadata_config": {"containerize": True, "image": "site/metadata:1"}}),
    )
    with pytest.raises(ConfigurationError, match="Cannot resolve metadata container 'site/metadata:1' using 'docker'"):
        runner._get_metadata_container(wrapper, job_directory_type="pulsar" if remote else "galaxy")


@pytest.mark.parametrize("config", [{}, {"metadata_config": {"containerize": False}}])
def test_host_metadata_does_not_resolve_container(config):
    runner = _runner()
    wrapper = SimpleNamespace(job_destination=SimpleNamespace(params=config))
    assert runner._get_metadata_container(wrapper) is None


def test_rejected_job_fails_without_resubmission():
    runner = cast(Any, object.__new__(PulsarJobRunner))
    runner.work_queue = queue.Queue()
    client = SimpleNamespace(
        destination_params={"remote_container_handling": True}, setup=lambda *args: {"pulsar_version": "0.16.0"}
    )
    runner.get_client_from_wrapper = lambda job_wrapper: client

    def find_container(job_wrapper, **kwargs):
        raise AssertionError("container resolved for a rejected job")

    runner._find_container = find_container
    runner._job_state = lambda job, job_wrapper: SimpleNamespace()

    def reject(**kwargs):
        raise InsufficientPermissionsException("Container 'busybox' is not allowed")

    failures = []
    job_wrapper = SimpleNamespace(
        job_id=1,
        tool=SimpleNamespace(id="cat", version="1.0", requires_galaxy_python_environment=False),
        remote_command_line=False,
        prepare=reject,
        get_job=lambda: SimpleNamespace(resubmission_count=0),
        fail=lambda message, **kwargs: failures.append(message),
    )

    job_destination = SimpleNamespace(params={})
    command_line, *_ = runner._PulsarJobRunner__prepare_job(job_wrapper, job_destination)

    assert command_line is None
    assert failures == ["Container 'busybox' is not allowed"]
    assert runner.work_queue.empty()


@pytest.mark.parametrize(
    "destination_params, container, expected",
    [
        ({}, None, "remote"),
        ({"dependency_resolution": "local"}, None, "local"),
        ({}, MockContainer(), "none"),
        ({"dependency_resolution": "local"}, MockContainer(), "none"),
        ({}, MockContainer(resolve_dependencies=True), "remote"),
        ({"dependency_resolution": "local"}, MockContainer(resolve_dependencies=True), "local"),
        ({"dependency_resolution": "none"}, MockContainer(resolve_dependencies=True), "none"),
    ],
)
def test_dependency_resolution_skipped_for_containers(destination_params, container, expected):
    assert effective_dependency_resolution(destination_params, container) == expected


@pytest.mark.parametrize("container", [None, MockContainer()])
def test_unknown_dependency_resolution_rejected(container):
    with pytest.raises(Exception, match="Unknown dependency_resolution value encountered conda"):
        effective_dependency_resolution({"dependency_resolution": "conda"}, container)


def _failing_job_state():
    job_state = MagicMock(
        spec=["job_id", "job_wrapper", "runner_state", "job_destination", "runner_state_handled", "old_state"]
    )
    job_state.old_state = None
    job_state.runner_state = None
    job_state.runner_state_handled = False
    job_state.job_wrapper.get_state.return_value = model.Job.states.RUNNING
    job_state.job_wrapper.get_job.return_value.finished = False
    return job_state


def _update(job_state, pulsar_status, full_status=None):
    runner = MagicMock()
    PulsarJobRunner._update_job_state_for_status(runner, job_state, pulsar_status, full_status=full_status)
    return runner


def _fail_message(runner):
    return runner.fail_job.call_args.kwargs["message"]


def _remote_state(full_status):
    job_state = SimpleNamespace(job_id="1", runner_state=None)
    message = pulsar_runner._apply_remote_runner_state(cast(AsynchronousJobState, job_state), full_status)
    return job_state.runner_state, message


@pytest.mark.parametrize("full_status", [None, {"status": "failed"}])
def test_failure_without_runner_state_has_no_message(full_status):
    assert _remote_state(full_status) == (None, None)


@pytest.mark.parametrize(
    "runner_state",
    [
        JobState.runner_states.MEMORY_LIMIT_REACHED,
        JobState.runner_states.WALLTIME_REACHED,
        JobState.runner_states.NODE_FAILURE,
        JobState.runner_states.PREEMPTED,
        JobState.runner_states.CANCELLED,
        JobState.runner_states.INPUT_STAGING_FAILED,
        JobState.runner_states.OUTPUT_STAGING_FAILED,
    ],
)
def test_failure_with_runner_state_is_classified(runner_state):
    assert _remote_state({"status": "failed", "runner_state": runner_state}) == (
        runner_state,
        RUNNER_STATE_DEFINITIONS[runner_state].fail_message,
    )


def test_reason_without_definition_is_kept_for_resubmit_conditions():
    assert _remote_state({"status": "failed", "runner_state": "from_the_future"}) == ("from_the_future", None)


@pytest.mark.parametrize("runner_state", ["not a reason; DROP", 42, ["memory_limit_reached"], {"state": "oom"}])
def test_malformed_runner_state_is_logged_and_ignored(runner_state, caplog):
    with caplog.at_level(logging.WARNING):
        assert _remote_state({"status": "failed", "runner_state": runner_state}) == (None, None)
    assert "malformed runner state" in caplog.text


def test_runner_state_message_is_preferred_over_the_definition():
    full_status = {
        "status": "failed",
        "runner_state": JobState.runner_states.MEMORY_LIMIT_REACHED,
        "runner_state_message": "Held by the pool for exceeding request_memory",
    }
    assert _remote_state(full_status) == (
        JobState.runner_states.MEMORY_LIMIT_REACHED,
        "Held by the pool for exceeding request_memory",
    )


def test_runner_state_message_without_a_reason_is_shown():
    full_status = {"status": "failed", "runner_state_message": "Slurm reported: RaisedSignal:9"}
    assert _remote_state(full_status) == (None, "Slurm reported: RaisedSignal:9")


def test_failed_job_is_failed_with_the_remote_message_and_full_status():
    job_state = _failing_job_state()
    full_status = {"status": "failed", "runner_state": JobState.runner_states.MEMORY_LIMIT_REACHED}
    runner = _update(job_state, "failed", full_status)
    assert job_state.runner_state == JobState.runner_states.MEMORY_LIMIT_REACHED
    assert _fail_message(runner) == RUNNER_STATE_DEFINITIONS[JobState.runner_states.MEMORY_LIMIT_REACHED].fail_message
    assert runner.fail_job.call_args.kwargs["full_status"] == full_status


@pytest.mark.parametrize("runner_state", ["input_staging_failed", "output_staging_failed"])
def test_staging_failure_is_failed_with_the_registered_message(runner_state):
    job_state = _failing_job_state()
    runner = _update(job_state, "failed", {"status": "failed", "runner_state": runner_state})
    assert job_state.runner_state == runner_state
    assert _fail_message(runner) == RUNNER_STATE_DEFINITIONS[runner_state].fail_message


def test_failed_job_without_runner_state_keeps_generic_message():
    runner = _update(_failing_job_state(), "failed", None)
    assert _fail_message(runner) == FAILED_REMOTE_ERROR


def test_lost_job_ignores_runner_state():
    job_state = _failing_job_state()
    runner = _update(job_state, "lost", {"status": "lost", "runner_state": JobState.runner_states.MEMORY_LIMIT_REACHED})
    assert job_state.runner_state is None
    assert _fail_message(runner) == LOST_REMOTE_ERROR


def _polling_runner(client):
    runner = MagicMock()
    runner.get_client_from_state.return_value = client
    return runner


def test_polling_passes_full_status_for_failed_jobs():
    full_status = {"status": "failed", "runner_state": JobState.runner_states.MEMORY_LIMIT_REACHED}
    client = MagicMock()
    client.get_status.return_value = "failed"
    client.full_status.return_value = full_status
    runner = _polling_runner(client)
    job_state = _failing_job_state()
    PulsarJobRunner.check_watched_item_state(runner, job_state)
    runner._update_job_state_for_status.assert_called_once_with(job_state, "failed", full_status=full_status)


def test_polling_still_fails_job_when_full_status_unavailable():
    client = MagicMock()
    client.get_status.return_value = "failed"
    client.full_status.side_effect = OSError("gone away")
    runner = _polling_runner(client)
    job_state = _failing_job_state()
    PulsarJobRunner.check_watched_item_state(runner, job_state)
    runner._update_job_state_for_status.assert_called_once_with(job_state, "failed", full_status=None)


def _tool_failure_runner(job_state, handled):
    runner = MagicMock()

    def handle(_, state):
        state.runner_state_handled = handled

    runner._handle_runner_state.side_effect = handle
    return runner


RESULT = PulsarFinishJobResult(
    tool_stdout="o",
    tool_stderr="e",
    exit_code=42,
    job_stdout="",
    job_stderr="",
    remote_metadata_directory=None,
    job_metrics_directory="",
)
resubmit_for_detected_state = AsynchronousJobRunner._resubmit_for_detected_state
check_output_for_resubmission = PulsarJobRunner._check_output_for_resubmission


def test_successful_tool_is_not_resubmitted():
    job_state = _failing_job_state()
    runner = _tool_failure_runner(job_state, handled=True)
    assert resubmit_for_detected_state(runner, job_state, DETECTED_JOB_STATE.OK) is False
    runner._handle_runner_state.assert_not_called()


def test_job_already_finished_is_not_resubmitted():
    job_state = _failing_job_state()
    job_state.job_destination.resubmit = [{"condition": "any_failure"}]
    job_state.job_wrapper.get_job.return_value.finished = True
    assert check_output_for_resubmission(MagicMock(), job_state, RESULT) is None


def test_client_from_wrapper_reports_resubmission_count():
    runner = _runner()
    job = SimpleNamespace(user=None, resubmission_count=2)
    job_wrapper = SimpleNamespace(
        job_id=543,
        get_job=lambda: job,
        job_destination=SimpleNamespace(params={"url": "http://pulsar.example"}, env=[]),
    )
    runner.get_client_from_wrapper(job_wrapper)
    destination_params, _kwargs = runner.client_manager.calls[0]
    assert destination_params["resubmission_count"] == 2
    # The destination itself stays untouched, it is persisted and reused.
    assert "resubmission_count" not in job_wrapper.job_destination.params


FAILED_JOB_FULL_STATUS = {
    "job_id": "1",
    "complete": "true",
    "status": "failed",
    "returncode": 137,
    "stdout": "",
    "stderr": "line 24: 18 Killed  env -i $(which awk)",
    "job_stdout": "",
    "job_stderr": "slurmstepd: error: Detected 1 oom-kill event(s) in StepId=12279237.batch",
    "working_directory_contents": [],
    "metadata_directory_contents": ["__instrument_core_galaxy_slots"],
    "outputs_directory_contents": [],
    "job_directory_contents": [],
}


def _staged_failure(tmp_path, monkeypatch, cleanup_job="always", stage=None):
    staged = []

    def finish_job(**kwargs):
        staged.append(kwargs)
        if stage:
            stage()
        metadata_directory = tmp_path / "metadata"
        metadata_directory.mkdir(exist_ok=True)
        (metadata_directory / "__instrument_core_galaxy_slots").write_text("1")
        return []

    monkeypatch.setattr(pulsar_runner, "pulsar_finish_job", finish_job)
    runner = cast(Any, object.__new__(PulsarJobRunner))
    runner.work_queue = queue.Queue()
    runner.runner_state_handlers = {}
    runner._staged_failures = set()
    runner._staged_failures_lock = threading.Lock()
    runner.stop_job = MagicMock()
    runner.get_client_from_state = lambda job_state: SimpleNamespace(destination_params={})
    runner._PulsarJobRunner__client_outputs = lambda client, job_wrapper, version: None
    job_wrapper = MagicMock()
    job_wrapper.job_id = 1
    job_wrapper.working_directory = str(tmp_path)
    job_wrapper.cleanup_job = cleanup_job
    job_wrapper.get_state.return_value = model.Job.states.RUNNING
    job_wrapper.get_job.return_value.finished = False
    job_state = SimpleNamespace(
        job_id="1",
        job_wrapper=job_wrapper,
        runner_state=None,
        runner_state_handled=False,
        stop_job=True,
        old_state=None,
    )
    return runner, job_state, staged


def _run_queued(runner):
    method, arg = runner.work_queue.get_nowait()
    method(arg)
    assert runner.work_queue.empty()


@pytest.mark.parametrize("cleanup_job,remote_cleanup", [("always", "always"), ("onsuccess", "never")])
def test_failed_job_is_failed_with_its_streams_and_metrics(tmp_path, monkeypatch, cleanup_job, remote_cleanup):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch, cleanup_job=cleanup_job)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    job_state.job_wrapper.fail.assert_not_called()
    _run_queued(runner)
    assert staged[0]["cleanup_job"] == remote_cleanup
    assert staged[0]["job_completed_normally"] is True
    assert (
        staged[0]["pulsar_outputs"].metadata_directory_contents == FAILED_JOB_FULL_STATUS["metadata_directory_contents"]
    )
    # Pulsar already reported the job as over, so it is not killed after staging.
    runner.stop_job.assert_not_called()
    job_state.job_wrapper.fail.assert_called_once()
    args, kwargs = job_state.job_wrapper.fail.call_args
    assert args == (FAILED_REMOTE_ERROR,)
    assert kwargs["tool_stderr"] == FAILED_JOB_FULL_STATUS["stderr"]
    assert kwargs["job_stderr"] == FAILED_JOB_FULL_STATUS["job_stderr"]
    assert kwargs["exit_code"] == 137
    assert kwargs["job_metrics_directory"] == str(tmp_path / "metadata")


def test_failed_job_keeps_the_reason_pulsar_reported(tmp_path, monkeypatch):
    runner, job_state, _ = _staged_failure(tmp_path, monkeypatch)
    full_status = {**FAILED_JOB_FULL_STATUS, "runner_state": JobState.runner_states.MEMORY_LIMIT_REACHED}
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=full_status)
    _run_queued(runner)
    assert job_state.runner_state == JobState.runner_states.MEMORY_LIMIT_REACHED
    message = RUNNER_STATE_DEFINITIONS[JobState.runner_states.MEMORY_LIMIT_REACHED].fail_message
    assert job_state.job_wrapper.fail.call_args.args == (message,)


def test_failed_job_is_failed_even_if_staging_fails(tmp_path, monkeypatch):
    def stage():
        raise OSError("Pulsar went away")

    runner, job_state, _ = _staged_failure(tmp_path, monkeypatch, stage=stage)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    _run_queued(runner)
    args, kwargs = job_state.job_wrapper.fail.call_args
    assert args == (FAILED_REMOTE_ERROR,)
    assert kwargs["job_stderr"] == FAILED_JOB_FULL_STATUS["job_stderr"]


@pytest.mark.parametrize("state", [model.Job.states.ERROR, model.Job.states.DELETING, model.Job.states.RESUBMITTED])
def test_failed_job_finished_before_staging_is_left_alone(tmp_path, monkeypatch, state):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    job_state.job_wrapper.get_state.return_value = state
    _run_queued(runner)
    assert staged == []
    job_state.job_wrapper.fail.assert_not_called()


def test_failed_job_stopped_before_staging_is_finished_as_stopped(tmp_path, monkeypatch):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    job_state.job_wrapper.get_state.return_value = model.Job.states.STOPPED
    method, arg = runner.work_queue.get_nowait()
    method(arg)
    assert staged == []
    job_state.job_wrapper.fail.assert_not_called()
    method, arg = runner.work_queue.get_nowait()
    assert method == runner.finish_job
    assert arg is job_state


def test_repeated_failed_status_is_staged_once(tmp_path, monkeypatch):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=FAILED_JOB_FULL_STATUS)
    _run_queued(runner)
    assert len(staged) == 1
    job_state.job_wrapper.fail.assert_called_once()
    # Once failed, the job is no longer in flight.
    assert runner._staged_failures == set()


def test_failed_job_without_a_job_directory_fails_without_staging(tmp_path, monkeypatch):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch)
    full_status = {"job_id": "1", "complete": "true", "status": "failed", "returncode": None}
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=full_status)
    assert runner.work_queue.empty()
    assert staged == []
    assert job_state.job_wrapper.fail.call_args.args == (FAILED_REMOTE_ERROR,)


def test_interactive_tool_at_walltime_without_job_files_is_failed(tmp_path, monkeypatch):
    runner, job_state, _ = _staged_failure(tmp_path, monkeypatch)
    job_state.job_wrapper.tool.produces_entry_points = True
    # What Pulsar's Kubernetes client reports for a job that exceeded its deadline.
    full_status = {"complete": "true", "status": "failed", "runner_state": JobState.runner_states.WALLTIME_REACHED}
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=full_status)
    assert runner.work_queue.empty()
    message = RUNNER_STATE_DEFINITIONS[JobState.runner_states.WALLTIME_REACHED].fail_message
    assert job_state.job_wrapper.fail.call_args.args == (message,)


def test_error_finishing_interactive_tool_at_walltime_is_not_a_walltime_failure(tmp_path, monkeypatch):
    runner, staged_job_state, _ = _staged_failure(tmp_path, monkeypatch)
    job_wrapper = staged_job_state.job_wrapper
    job_wrapper.tool.produces_entry_points = True
    job_state = AsynchronousJobState(job_wrapper, MagicMock(), files_dir=str(tmp_path), job_id="1")
    full_status = {**FAILED_JOB_FULL_STATUS, "runner_state": JobState.runner_states.WALLTIME_REACHED}
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "failed", full_status=full_status)
    assert job_wrapper.change_state.call_args.args == (model.Job.states.STOPPED,)

    offered_runner_states = []
    runner.app = None
    runner.runner_state_handlers = {
        "failure": [lambda app, runner, state: offered_runner_states.append(state.runner_state)]
    }
    runner.get_client_from_state = MagicMock(side_effect=OSError("Pulsar went away"))
    _run_queued(runner)
    assert offered_runner_states == [None]
    job_wrapper.fail.assert_called_once()


def test_lost_job_fails_without_staging(tmp_path, monkeypatch):
    runner, job_state, staged = _staged_failure(tmp_path, monkeypatch)
    full_status = {**FAILED_JOB_FULL_STATUS, "status": "lost"}
    PulsarJobRunner._update_job_state_for_status(runner, job_state, "lost", full_status=full_status)
    assert runner.work_queue.empty()
    assert staged == []
    assert job_state.job_wrapper.fail.call_args.args == (LOST_REMOTE_ERROR,)
    runner.stop_job.assert_called_once_with(job_state.job_wrapper)


COMPLETE_JOB_FULL_STATUS = {
    **FAILED_JOB_FULL_STATUS,
    "status": "complete",
    "returncode": 0,
    "stdout": "tool output",
    "stderr": "",
    "job_stderr": "",
    "system_properties": {"separator": "/"},
}
JOB_WITHOUT_EXIT_CODE_FULL_STATUS = {
    **COMPLETE_JOB_FULL_STATUS,
    "returncode": None,
    "stdout": "",
    "stderr": "Input/output error",
    "job_stderr": "mkdir: cannot create directory '/cvmfs': Stale file handle",
}


def _finish_job(tmp_path, monkeypatch, full_status, state=model.Job.states.RUNNING):
    runner, staged_job_state, _ = _staged_failure(tmp_path, monkeypatch, cleanup_job="onsuccess")
    runner.get_client_from_state = lambda job_state: SimpleNamespace(
        full_status=lambda: full_status, destination_params={}
    )
    runner._complete_staged_job = MagicMock()
    job_state = cast(Any, object.__new__(AsynchronousJobState))
    job_state.job_id = "1"
    job_state.job_wrapper = staged_job_state.job_wrapper
    job_state.job_wrapper.get_state.return_value = state
    job_state.runner_state = None
    job_state.runner_state_handled = False
    job_state.stop_job = True
    runner.finish_job(job_state)
    return runner, job_state


def test_complete_job_without_exit_code_is_failed_as_unknown_error(tmp_path, monkeypatch):
    runner, job_state = _finish_job(tmp_path, monkeypatch, JOB_WITHOUT_EXIT_CODE_FULL_STATUS)
    runner._complete_staged_job.assert_not_called()
    assert job_state.runner_state == JobState.runner_states.UNKNOWN_ERROR
    _run_queued(runner)
    args, kwargs = job_state.job_wrapper.fail.call_args
    assert args == (MISSING_EXIT_CODE_REMOTE_ERROR,)
    assert kwargs["job_stderr"] == JOB_WITHOUT_EXIT_CODE_FULL_STATUS["job_stderr"]


def _record_submission(tmp_path, required_version):
    # Over a message queue Galaxy can only assume the server runs its own client's version.
    PulsarPlugin.write_version_target(
        str(tmp_path / "metadata"),
        client_version="0.16.6.dev1",
        target_version="0.16.6.dev1",
        source="client",
        required_version=required_version,
    )


@pytest.mark.parametrize(
    "server_version",
    [
        "0.16.4",
        pytest.param("0.16.5", id="release_without_output_uploads"),
    ],
)
def test_job_finished_by_a_pulsar_too_old_for_its_outputs_is_failed(tmp_path, monkeypatch, server_version):
    # The server ignored the job's upload targets, so its outputs never reached the object store.
    required_version = str(MINIMUM_PULSAR_VERSIONS["object_store_staging_outputs"])
    _record_submission(tmp_path, required_version=required_version)
    full_status = {**COMPLETE_JOB_FULL_STATUS, "pulsar_version": server_version}
    runner, job_state = _finish_job(tmp_path, monkeypatch, full_status)
    runner._complete_staged_job.assert_not_called()
    _run_queued(runner)
    args, kwargs = job_state.job_wrapper.fail.call_args
    # Server versions are for admins, users are only told what is needed.
    assert args == (OUTDATED_PULSAR_REMOTE_ERROR % required_version,)
    assert kwargs["tool_stdout"] == full_status["stdout"]


def test_job_failed_by_a_pulsar_too_old_for_its_outputs_is_not_resubmitted(tmp_path, monkeypatch):
    # Resubmitting may send the job back to the same server, which can't return its outputs either.
    _record_submission(tmp_path, required_version=str(MINIMUM_PULSAR_VERSIONS["object_store_staging_outputs"]))
    full_status = {**COMPLETE_JOB_FULL_STATUS, "pulsar_version": "0.16.5"}
    _, job_state = _finish_job(tmp_path, monkeypatch, full_status)
    job_state.job_destination = MagicMock(resubmit=[{"condition": "True", "destination": "elsewhere"}])

    resubmit.failure(MagicMock(), MagicMock(), job_state)

    assert not job_state.runner_state_handled


@pytest.mark.parametrize(
    "required_version,full_status",
    [
        pytest.param(
            "0.16.6.dev1", {**COMPLETE_JOB_FULL_STATUS, "pulsar_version": "0.16.6.dev1"}, id="server_new_enough"
        ),
        pytest.param(
            "0.16.6.dev1", {**COMPLETE_JOB_FULL_STATUS, "pulsar_version": "0.16.6.dev1+3169809"}, id="local_build"
        ),
        pytest.param("0.16.6.dev1", {"status": "complete", "complete": "true"}, id="status_from_container_platform"),
        pytest.param(None, {**COMPLETE_JOB_FULL_STATUS, "pulsar_version": "0.16.4"}, id="nothing_required"),
    ],
)
def test_job_finished_by_a_pulsar_able_to_return_its_outputs_completes(
    tmp_path, monkeypatch, required_version, full_status
):
    _record_submission(tmp_path, required_version=required_version)
    runner, job_state = _finish_job(tmp_path, monkeypatch, full_status)
    runner._complete_staged_job.assert_called_once()
    assert runner.work_queue.empty()
    job_state.job_wrapper.fail.assert_not_called()


@pytest.mark.parametrize(
    "full_status,expected",
    [
        pytest.param(JOB_WITHOUT_EXIT_CODE_FULL_STATUS, True, id="no_exit_code"),
        pytest.param({"status": "complete", "returncode": None}, True, id="no_exit_code_or_system_properties"),
        pytest.param(COMPLETE_JOB_FULL_STATUS, False, id="exit_code_reported"),
        pytest.param(
            {**JOB_WITHOUT_EXIT_CODE_FULL_STATUS, "system_properties": {"separator": "\\"}},
            False,
            id="windows_server",
        ),
        pytest.param({"status": "complete", "complete": "true"}, False, id="status_from_container_platform"),
        pytest.param({**JOB_WITHOUT_EXIT_CODE_FULL_STATUS, "status": "cancelled"}, False, id="cancelled"),
    ],
)
def test_lacks_exit_code(full_status, expected):
    assert pulsar_runner._lacks_exit_code(full_status) is expected


@pytest.mark.parametrize(
    "state,exit_code",
    [
        (model.Job.states.STOPPED, 0),
        (model.Job.states.STOPPING, None),
        (model.Job.states.DELETING, None),
    ],
)
def test_job_ended_by_its_user_without_exit_code_is_finished(tmp_path, monkeypatch, state, exit_code):
    runner, job_state = _finish_job(tmp_path, monkeypatch, JOB_WITHOUT_EXIT_CODE_FULL_STATUS, state=state)
    assert runner.work_queue.empty()
    job_state.job_wrapper.fail.assert_not_called()
    assert runner._complete_staged_job.call_args.args[1].exit_code == exit_code


# Staging inputs by object store identity (``object_store_staging``).

STAGING_SECRET = "1234567890abcdef"
INPUT_CACHE_PATH = "/galaxy/cache/0/00/dataset_5.dat"
METADATA_CACHE_PATH = "/galaxy/cache/_metadata_files/0/00/metadata_9.dat"
EXTRA_FILES_CACHE_PATH = "/galaxy/cache/0/00/dataset_5_files"


class _RecordingJobIO:
    def __init__(self, input_paths):
        self.input_paths = input_paths
        self.sync_cache = None

    def get_input_datasets(self):
        return []

    def get_input_paths(self, materialized_objects, sync_cache=True):
        self.sync_cache = sync_cache
        return self.input_paths

    def get_input_path(self, dataset, sync_cache=True):
        self.sync_cache = sync_cache
        return INPUT_CACHE_PATH


def _staging_runner():
    runner = cast(Any, object.__new__(PulsarJobRunner))
    runner.app = SimpleNamespace(security=IdEncodingHelper(id_secret=STAGING_SECRET))
    runner.galaxy_url = "http://galaxy.example"
    return runner


def _staging_job_wrapper(dataset_id=5, path=INPUT_CACHE_PATH):
    input_path = DatasetPath(dataset_id, path, dataset_uuid=uuid4(), object_store_id="s3")
    return SimpleNamespace(job_id=7, job_io=_RecordingJobIO([input_path]))


def _staging_compute_environment(staging, metadata_file_ids=None, extra_files=None, file_actions=None):
    metadata_file_ids = metadata_file_ids or {}
    extra_files = extra_files or {}
    action_mapper = FileActionMapper(config={"default_action": "remote_transfer", "paths": file_actions or []})
    return SimpleNamespace(
        object_store_staging=staging,
        path_mapper=SimpleNamespace(action_mapper=action_mapper),
        materialized_objects={},
        path_rewrites_input_extra={path: f"/pulsar/inputs/{os.path.basename(path)}" for path in extra_files},
        path_rewrites_input_metadata={path: f"/pulsar/inputs/{os.path.basename(path)}" for path in metadata_file_ids},
        input_metadata_file_ids=metadata_file_ids,
        input_extra_files=extra_files,
    )


def _assert_signed_input_url(url, kind, object_id, redirect, path=""):
    security = IdEncodingHelper(id_secret=STAGING_SECRET)
    parsed = urlparse(url)
    assert parsed.path == f"/api/jobs/{security.encode_id(7)}/staging/inputs/{kind}/{security.encode_id(object_id)}"
    query = parse_qs(parsed.query)
    assert query.get("path", [""]) == [path]
    assert (
        StagingUrlSigner(STAGING_SECRET).refusal(7, kind, object_id, path, int(query["exp"][0]), query["sig"][0])
        is None
    )
    assert (query.get("redirect") == ["1"]) is redirect


def test_inputs_are_staged_from_signed_urls_without_pulling_them():
    runner, job_wrapper = _staging_runner(), _staging_job_wrapper()
    compute_environment = _staging_compute_environment("stream")
    client_inputs = runner._client_inputs(job_wrapper, compute_environment, {})
    (client_input,) = list(client_inputs)
    assert client_input.path == INPUT_CACHE_PATH
    _assert_signed_input_url(client_input.url, "dataset", 5, redirect=False)
    assert job_wrapper.job_io.sync_cache is False


def test_redirect_is_requested_from_a_pulsar_that_follows_redirects():
    runner = _staging_runner()
    remote_job_config = {"pulsar_version": "0.15.16"}
    client_inputs = runner._client_inputs(
        _staging_job_wrapper(), _staging_compute_environment("redirect"), remote_job_config
    )
    _assert_signed_input_url(next(iter(client_inputs)).url, "dataset", 5, redirect=True)


def test_redirect_is_not_requested_from_a_pulsar_that_cannot_follow_it():
    runner = _staging_runner()
    remote_job_config = {"pulsar_version": "0.15.15"}
    client_inputs = runner._client_inputs(
        _staging_job_wrapper(), _staging_compute_environment("redirect"), remote_job_config
    )
    _assert_signed_input_url(next(iter(client_inputs)).url, "dataset", 5, redirect=False)


def test_input_metadata_files_are_staged_from_signed_urls():
    runner = _staging_runner()
    compute_environment = _staging_compute_environment("stream", {METADATA_CACHE_PATH: 9})
    client_inputs = runner._client_inputs(_staging_job_wrapper(), compute_environment, {})
    metadata_input = next(i for i in client_inputs if i.path == METADATA_CACHE_PATH)
    _assert_signed_input_url(metadata_input.url, "metadata_file", 9, redirect=False)


def test_input_extra_files_are_staged_from_signed_urls():
    runner = _staging_runner()
    compute_environment = _staging_compute_environment(
        "stream", extra_files={EXTRA_FILES_CACHE_PATH: (5, ["Sequences", "sub/deep.txt"])}
    )
    client_inputs = runner._client_inputs(_staging_job_wrapper(), compute_environment, {})
    extra_files_input = next(i for i in client_inputs if i.path == EXTRA_FILES_CACHE_PATH)
    assert list(extra_files_input.extra_files) == ["Sequences", "sub/deep.txt"]
    for name, url in extra_files_input.extra_files.items():
        _assert_signed_input_url(url, "extra_file", 5, redirect=False, path=name)


def test_input_without_extra_files_stages_no_extra_files_directory():
    # There is no directory on Galaxy's disk for Pulsar to fall back to.
    runner = _staging_runner()
    compute_environment = _staging_compute_environment("stream", extra_files={EXTRA_FILES_CACHE_PATH: (5, [])})
    client_inputs = runner._client_inputs(_staging_job_wrapper(), compute_environment, {})
    assert [i.path for i in client_inputs] == [INPUT_CACHE_PATH]


def test_materialized_inputs_keep_path_staging():
    # A deferred input materialized into the job directory has no object store identity.
    runner = _staging_runner()
    client_inputs = runner._client_inputs(
        _staging_job_wrapper(dataset_id=None), _staging_compute_environment("stream"), {}
    )
    assert next(iter(client_inputs)).url is None


def test_inputs_keep_path_staging_without_object_store_staging():
    runner, job_wrapper = _staging_runner(), _staging_job_wrapper()
    compute_environment = _staging_compute_environment(None, {METADATA_CACHE_PATH: 9})
    client_inputs = runner._client_inputs(job_wrapper, compute_environment, {})
    assert [client_input.url for client_input in client_inputs] == [None, None]
    assert job_wrapper.job_io.sync_cache is True


# Galaxy leaves an input staged from its URL unpulled, so an action reading its path finds nothing.
@pytest.mark.parametrize(
    "path,metadata_file_ids,extra_files",
    [
        (INPUT_CACHE_PATH, None, None),
        (METADATA_CACHE_PATH, {METADATA_CACHE_PATH: 9}, None),
        (f"{EXTRA_FILES_CACHE_PATH}/sub/deep.txt", None, {EXTRA_FILES_CACHE_PATH: (5, ["Sequences", "sub/deep.txt"])}),
    ],
    ids=["dataset", "metadata-file", "extra-file"],
)
def test_file_action_reading_the_path_of_an_input_staged_from_its_url_is_a_misconfiguration(
    path, metadata_file_ids, extra_files
):
    runner = _staging_runner()
    compute_environment = _staging_compute_environment(
        "stream", metadata_file_ids, extra_files, file_actions=[{"path": path, "action": "copy"}]
    )
    with pytest.raises(ConfigurationError, match=f"^Galaxy is misconfigured.* {re.escape(path)} .*'copy'"):
        runner._client_inputs(_staging_job_wrapper(), compute_environment, {})


# A store Galaxy reads in place, such as a disk store on a mount Pulsar shares, has the input at its path.
@pytest.mark.parametrize("action", ["none", "copy"])
@pytest.mark.parametrize("kind", ["dataset", "metadata-file", "extra-file"])
def test_file_action_may_read_the_path_of_an_input_staged_from_its_url_where_galaxy_has_it(tmp_path, kind, action):
    dataset_path, metadata_path, extra_dir = tmp_path / "dataset_5.dat", tmp_path / "metadata_9.dat", tmp_path / "files"
    (extra_dir / "sub").mkdir(parents=True)
    for path in (dataset_path, metadata_path, extra_dir / "sub" / "deep.txt"):
        path.write_text("on Galaxy's disk")
    runner = _staging_runner()
    compute_environment = _staging_compute_environment(
        "stream",
        {str(metadata_path): 9} if kind == "metadata-file" else None,
        {str(extra_dir): (5, ["sub/deep.txt"])} if kind == "extra-file" else None,
        file_actions=[{"path": str(tmp_path), "action": action}],
    )

    client_inputs = runner._client_inputs(_staging_job_wrapper(path=str(dataset_path)), compute_environment, {})

    _assert_signed_input_url(next(iter(client_inputs)).url, "dataset", 5, redirect=False)


@pytest.mark.parametrize(
    "staging,dataset_id",
    [("stream", None), (None, 5)],
    ids=["materialized-input", "path-staging"],
)
def test_inputs_staged_by_path_keep_any_file_action(staging, dataset_id):
    runner = _staging_runner()
    compute_environment = _staging_compute_environment(
        staging, file_actions=[{"path": INPUT_CACHE_PATH, "action": "copy"}]
    )
    client_inputs = runner._client_inputs(_staging_job_wrapper(dataset_id=dataset_id), compute_environment, {})
    assert [client_input.url for client_input in client_inputs] == [None]


def _queue_job(tmp_path, compute_environment):
    """Queue a job prepared with ``compute_environment``: the messages it failed with."""
    compute_environment.path_rewrites_unstructured = {}
    compute_environment.output_names = getattr(compute_environment, "output_names", lambda: [])
    compute_environment.output_targets_url = getattr(compute_environment, "output_targets_url", None)
    client = SimpleNamespace(destination_params={"rewrite_parameters": "true"})
    runner = _staging_runner()
    runner._populate_parameter_defaults = lambda job_destination: None
    runner._PulsarJobRunner__prepare_job = lambda job_wrapper, job_destination: (
        "cat input",
        client,
        {"pulsar_version": "0.16.3"},
        compute_environment,
        None,
        None,
    )
    fail_messages: list[str] = []
    job_wrapper = _staging_job_wrapper()
    job_wrapper.job_destination = SimpleNamespace(params={})
    job_wrapper.remote_command_line = False
    job_wrapper.working_directory = str(tmp_path)
    job_wrapper.fail = lambda message, exception=False: fail_messages.append(message)
    os.makedirs(tmp_path / "metadata")

    runner.queue_job(job_wrapper)

    return fail_messages


def test_job_whose_input_a_file_action_would_read_from_galaxy_fails_naming_it(tmp_path):
    compute_environment = _staging_compute_environment(
        "stream", file_actions=[{"path": INPUT_CACHE_PATH, "action": "copy"}]
    )

    (fail_message,) = _queue_job(tmp_path, compute_environment)

    assert fail_message.startswith(MISCONFIGURED)
    assert INPUT_CACHE_PATH in fail_message


def test_job_failing_on_a_configuration_error_not_meant_for_users_fails_without_its_message(tmp_path):
    compute_environment = _staging_compute_environment("stream")

    def output_names():
        raise ConfigurationError("an internal detail")

    compute_environment.output_names = output_names

    assert _queue_job(tmp_path, compute_environment) == ["failure running job"]


def _staging_compute_environment_for_rewrites(staging):
    compute_environment = cast(Any, object.__new__(PulsarComputeEnvironment))
    compute_environment.object_store_staging = staging
    compute_environment.job_wrapper = SimpleNamespace(job_io=_RecordingJobIO([]))
    compute_environment.local_path_config = SimpleNamespace(input_path_rewrite=lambda dataset: INPUT_CACHE_PATH)
    compute_environment.path_mapper = SimpleNamespace(
        remote_input_path_rewrite=lambda path, **kwd: f"/pulsar/inputs/{os.path.basename(path)}"
    )
    compute_environment.path_rewrites_input_metadata = {}
    compute_environment.input_metadata_file_ids = {}
    compute_environment.path_rewrites_input_extra = {}
    compute_environment.input_extra_files = {}
    return compute_environment


def test_input_path_rewrite_does_not_pull_an_input_staged_by_identity():
    compute_environment = _staging_compute_environment_for_rewrites("stream")
    assert compute_environment.input_path_rewrite(object()) == "/pulsar/inputs/dataset_5.dat"
    assert compute_environment.job_wrapper.job_io.sync_cache is False


def test_input_metadata_rewrite_records_the_metadata_file_to_stage_by_identity(tmp_path):
    app = GalaxyDataTestApp()
    hda = HistoryDatasetAssociation(extension="bam", create_dataset=True, sa_session=app.model.session)
    index = tmp_path / "index"
    index.write_text("bam index")
    app.model.session.add(hda)
    app.model.session.commit()
    hda.metadata.from_JSON_dict(
        json_dict={"bam_index": MetadataTempFile.from_JSON({"kwds": {}, "filename": str(index)})}
    )
    app.model.session.commit()
    metadata_file = hda.metadata.bam_index
    metadata_path = metadata_file.get_file_name(sync_cache=False)

    compute_environment = _staging_compute_environment_for_rewrites("stream")
    remote_path = compute_environment.input_metadata_rewrite(hda, "bam_index", metadata_file)
    assert remote_path == f"/pulsar/inputs/{os.path.basename(metadata_path)}"
    assert compute_environment.input_metadata_file_ids == {metadata_path: metadata_file.id}


# The job fails with these messages, so they tell users to contact their administrator.
MISCONFIGURED = "Galaxy is misconfigured, please contact administrator. "


def _prepare_job(monkeypatch, destination_params, default_file_action="remote_transfer"):
    """Prepare a job for a Pulsar destination: how the job was prepared, and the messages it failed with."""
    monkeypatch.setattr("galaxy.jobs.runners.pulsar.PulsarComputeEnvironment", lambda *args: "compute environment")
    client = SimpleNamespace(
        destination_params=destination_params,
        default_file_action=default_file_action,
        setup=lambda *args: {"pulsar_version": "0.16.0"},
    )
    prepared: list[dict] = []
    fail_messages: list[str] = []

    def prepare(**kwds):
        prepared.append(kwds)
        # Stops after preparing, before the command line is built.
        return False

    job_wrapper = SimpleNamespace(
        job_id=7,
        tool=SimpleNamespace(id="cat1", version="1.0.0", requires_galaxy_python_environment=False),
        prepare=prepare,
        get_job=lambda: SimpleNamespace(resubmission_count=0),
        remote_command_line=False,
    )
    runner = _staging_runner()
    runner.get_client_from_wrapper = lambda job_wrapper: client
    runner._job_state = lambda job, job_wrapper: SimpleNamespace()
    runner.work_queue = SimpleNamespace(put=lambda item: fail_messages.append(item[1].fail_message))
    runner._PulsarJobRunner__prepare_job(job_wrapper, SimpleNamespace(params={}))
    return prepared, fail_messages


@pytest.mark.parametrize(
    "destination_params,default_file_action",
    [
        ({"object_store_staging": "stream", "rewrite_parameters": "true"}, "remote_transfer"),
        ({"object_store_staging": "redirect", "rewrite_parameters": "true"}, "remote_transfer_tus"),
        # Any file action reads inputs staged by path.
        ({"rewrite_parameters": "true"}, "transfer"),
    ],
    ids=["stream", "redirect", "path-staging"],
)
def test_job_is_prepared_for_a_destination_that_can_stage_its_inputs(
    monkeypatch, destination_params, default_file_action
):
    prepared, fail_messages = _prepare_job(monkeypatch, destination_params, default_file_action)
    assert prepared == [{"compute_environment": "compute environment"}]
    assert fail_messages == []


# 'transfer' is the REST runner's default; these actions read the input's path on Galaxy, which
# object store staging leaves unpulled.
@pytest.mark.parametrize("default_file_action", ["transfer", "copy", "remote_object_store_copy"])
def test_object_store_staging_with_a_default_file_action_that_cannot_fetch_urls_fails_the_job_unprepared(
    monkeypatch, default_file_action
):
    destination_params = {"object_store_staging": "stream", "rewrite_parameters": "true"}
    prepared, fail_messages = _prepare_job(monkeypatch, destination_params, default_file_action)
    assert prepared == []
    (fail_message,) = fail_messages
    assert fail_message.startswith(MISCONFIGURED)
    assert re.search(f"default_file_action.*not '{default_file_action}'", fail_message)


def test_unknown_object_store_staging_mode_fails_the_job_unprepared(monkeypatch):
    prepared, fail_messages = _prepare_job(monkeypatch, {"object_store_staging": "true", "rewrite_parameters": "true"})
    assert prepared == []
    (fail_message,) = fail_messages
    assert fail_message.startswith(MISCONFIGURED)
    assert "object_store_staging must be one of" in fail_message


def test_object_store_staging_without_rewrite_parameters_fails_the_job_unprepared(monkeypatch):
    # Without rewrite_parameters, Galaxy hands Pulsar its own paths, and object store staging has no effect.
    prepared, fail_messages = _prepare_job(monkeypatch, {"object_store_staging": "stream"})
    assert prepared == []
    (fail_message,) = fail_messages
    assert fail_message.startswith(MISCONFIGURED)
    assert "object_store_staging needs rewrite_parameters" in fail_message


def test_input_path_rewrite_keeps_the_local_path_without_object_store_staging():
    compute_environment = _staging_compute_environment_for_rewrites(None)
    assert compute_environment.input_path_rewrite(object()) == "/pulsar/inputs/dataset_5.dat"
    assert compute_environment.job_wrapper.job_io.sync_cache is None  # the local path config was used


def test_input_metadata_rewrite_stages_a_regenerated_metadata_file_by_path(tmp_path):
    # As for a materialized deferred input, whose metadata files have no object store identity.
    regenerated = MetadataTempFile(metadata_tmp_files_dir=str(tmp_path))

    compute_environment = _staging_compute_environment_for_rewrites("stream")
    remote_path = compute_environment.input_metadata_rewrite(object(), "bam_index", regenerated)
    assert remote_path == f"/pulsar/inputs/{os.path.basename(regenerated.get_file_name())}"
    assert compute_environment.path_rewrites_input_metadata == {regenerated.get_file_name(): remote_path}
    assert compute_environment.input_metadata_file_ids == {}


def _composite_hda(app, tmp_path, *names) -> HistoryDatasetAssociation:
    hda = HistoryDatasetAssociation(extension="velvet", create_dataset=True, sa_session=app.model.session)
    app.model.session.add(hda)
    app.model.session.commit()
    dataset = hda.dataset
    assert dataset is not None
    source = tmp_path / "extra_file"
    source.write_text("extra file")
    for name in names:
        app.object_store.update_from_file(
            dataset, extra_dir=dataset.extra_files_path_name, alt_name=name, file_name=str(source), create=True
        )
    return hda


def test_input_extra_files_rewrite_lists_the_files_to_stage_by_identity(tmp_path):
    app = GalaxyDataTestApp()
    hda = _composite_hda(app, tmp_path, "Sequences", "sub/deep.txt")

    compute_environment = _staging_compute_environment_for_rewrites("stream")
    remote_path = compute_environment.input_extra_files_rewrite(hda)
    assert remote_path == "/pulsar/inputs/dataset_5_files"
    assert hda.dataset is not None
    assert compute_environment.input_extra_files == {
        hda.extra_files_path: (hda.dataset.id, ["Sequences", "sub/deep.txt"])
    }


def test_input_extra_files_are_listed_once_however_often_the_tool_reads_their_path(tmp_path):
    # Each listing is a remote call on a cloud store.
    app = GalaxyDataTestApp()
    hda = _composite_hda(app, tmp_path, "Sequences")

    compute_environment = _staging_compute_environment_for_rewrites("stream")
    with mock.patch.object(app.object_store, "list_files", wraps=app.object_store.list_files) as list_files:
        compute_environment.input_extra_files_rewrite(hda)
        compute_environment.input_extra_files_rewrite(hda)
    list_files.assert_called_once()


def test_input_extra_files_rewrite_for_a_store_that_cannot_list_them_says_to_stage_by_path(tmp_path):
    # Raised while the job is prepared, so the job fails with this message.
    app = GalaxyDataTestApp()
    hda = _composite_hda(app, tmp_path)
    cannot_list = NotImplementedError("IRODSObjectStore cannot list the files in a directory")

    compute_environment = _staging_compute_environment_for_rewrites("stream")
    with mock.patch.object(app.object_store, "list_files", side_effect=cannot_list):
        with pytest.raises(ConfigurationError) as raised:
            compute_environment.input_extra_files_rewrite(hda)
    message = str(raised.value)
    assert message.startswith(
        "Galaxy is misconfigured, please contact administrator. object_store_staging cannot stage the extra files"
    )
    assert "IRODSObjectStore cannot list the files in a directory" in message
    assert "by path" in message


OUTPUT_STAGING_DIRECTORY = "/pulsar/staging/7/object_store_staging"
OUTPUT_STAGING_JOB_CONFIG = {
    "object_store_staging_directory": OUTPUT_STAGING_DIRECTORY,
    "pulsar_version": "0.16.6.dev1",
}


def _output_staging_runner(app):
    runner = _staging_runner()
    runner.app.object_store = app.object_store
    return runner


def _output_staging_job_wrapper(app, extended_metadata=True):
    output = HistoryDatasetAssociation(create_dataset=True, sa_session=app.model.session)
    job = model.Job()
    job.add_output_dataset("output", output)
    app.model.session.add_all([output, job])
    app.model.session.commit()
    return SimpleNamespace(
        job_id=7,
        get_job=lambda: job,
        external_output_metadata=SimpleNamespace(write_object_store_conf=extended_metadata),
    )


def test_outputs_go_to_upload_targets_with_remote_extended_metadata():
    app = GalaxyDataTestApp()
    runner = _output_staging_runner(app)

    staging_directory, targets_url = runner._output_staging(
        _output_staging_job_wrapper(app), _staging_compute_environment("stream"), OUTPUT_STAGING_JOB_CONFIG, True
    )

    assert staging_directory == OUTPUT_STAGING_DIRECTORY
    parsed = urlparse(targets_url)
    assert parsed.path == f"/api/jobs/{runner.app.security.encode_id(7)}/staging/outputs/targets"
    query = parse_qs(parsed.query)
    assert (
        StagingUrlSigner(STAGING_SECRET).refusal(7, "output_targets", 7, "", int(query["exp"][0]), query["sig"][0])
        is None
    )


@pytest.mark.parametrize(
    "staging, remote_metadata, extended_metadata",
    [(None, True, True), ("stream", False, True), ("stream", True, False)],
)
def test_outputs_go_back_as_before_unless_staged_with_remote_extended_metadata(
    staging, remote_metadata, extended_metadata
):
    # Outputs then reach Galaxy through the job files API, or metadata is set where credentials already are.
    app = GalaxyDataTestApp()
    output_staging = _output_staging_runner(app)._output_staging(
        _output_staging_job_wrapper(app, extended_metadata),
        _staging_compute_environment(staging),
        OUTPUT_STAGING_JOB_CONFIG,
        remote_metadata,
    )
    assert output_staging is None


@pytest.mark.parametrize(
    "remote_job_config",
    [
        {"pulsar_version": "0.16.6.dev1"},
        # 0.16.4 stages inputs from URLs but cannot upload outputs.
        {"object_store_staging_directory": OUTPUT_STAGING_DIRECTORY, "pulsar_version": "0.16.4"},
        # The 0.16.5 release came out without output uploads.
        {"object_store_staging_directory": OUTPUT_STAGING_DIRECTORY, "pulsar_version": "0.16.5"},
        # Pulsar's development version before it could upload outputs.
        {"object_store_staging_directory": OUTPUT_STAGING_DIRECTORY, "pulsar_version": "0.16.6.dev0"},
    ],
)
def test_pulsar_that_cannot_upload_outputs_is_refused(remote_job_config):
    # Rather than giving the job the store's credentials.
    app = GalaxyDataTestApp()
    with pytest.raises(ConfigurationError):
        _output_staging_runner(app)._output_staging(
            _output_staging_job_wrapper(app), _staging_compute_environment("stream"), remote_job_config, True
        )


def test_outputs_stored_by_id_are_refused():
    # Galaxy places staged files by uuid; a dataset stored by id has no path before Galaxy imports it.
    app = GalaxyDataTestApp()
    job_wrapper = _output_staging_job_wrapper(app)
    app.object_store.store_by = "id"
    with pytest.raises(ConfigurationError):
        _output_staging_runner(app)._output_staging(
            job_wrapper, _staging_compute_environment("stream"), OUTPUT_STAGING_JOB_CONFIG, True
        )
