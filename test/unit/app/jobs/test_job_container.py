"""Containerized jobs must be submitted in the container recorded for them."""

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)

import pytest

from galaxy.job_metrics import JobMetrics
from galaxy.jobs.runners import (
    BaseJobRunner,
    RunnerParams,
)
from galaxy.jobs.runners.aws import AWSBatchJobRunner
from galaxy.jobs.runners.gcp_batch import GoogleCloudBatchJobRunner
from galaxy.jobs.runners.kubernetes import (
    KubernetesJobRunner,
    RUNNER_PARAM_SPECS,
)
from galaxy.model import Job
from galaxy.tool_util.deps.container_classes import DockerContainer
from galaxy.tool_util.deps.dependencies import (
    AppInfo,
    JobInfo,
    ToolInfo,
)

TOOL_IMAGE = "quay.io/biocontainers/samtools:1.22"
DEFAULT_IMAGE = "quay.io/galaxyproject/galaxy-min:26.2"


class UnreliableContainerFinder:
    """Resolves the next of the given images on each lookup, None stands for finding no container."""

    def __init__(self, *images: str | None) -> None:
        self.images = list(images)
        self.lookups = 0

    def find_container(
        self, tool_info: ToolInfo, destination_info: dict[str, Any], job_info: JobInfo
    ) -> DockerContainer | None:
        image = self.images[self.lookups]
        self.lookups += 1
        if image is None:
            return None
        return DockerContainer(image, AppInfo(), tool_info, destination_info, job_info, None)


class RecordingBatchClient:
    """Stands in for the AWS Batch API and keeps the job definitions registered with it."""

    def __init__(self) -> None:
        self.job_definitions: list[dict[str, Any]] = []

    def describe_job_definitions(self, **kwargs: Any) -> dict[str, Any]:
        return {"jobDefinitions": []}

    def register_job_definition(self, **kwargs: Any) -> dict[str, Any]:
        self.job_definitions.append(kwargs)
        return {"jobDefinitionArn": "arn", "ResponseMetadata": {"HTTPStatusCode": 200}}


def _runner(runner_class: type[BaseJobRunner], container_finder: UnreliableContainerFinder) -> Any:
    runner = cast(Any, object.__new__(runner_class))
    runner.app = SimpleNamespace(
        container_finder=container_finder,
        object_store=None,
        job_metrics=JobMetrics(conf_dict=[{"type": "core"}]),
    )
    return runner


def _job_wrapper(job_directory: Path) -> Any:
    tool = SimpleNamespace(
        containers=[],
        requirements=[],
        requires_galaxy_python_environment=False,
        docker_env_pass_through=[],
        environment_variables=[],
        runtime_environment_variables=[],
        id="samtools",
        version="1.0",
        profile=24.0,
        tool_dir="/tools/samtools",
    )
    return SimpleNamespace(
        tool=tool,
        shell="/bin/sh",
        strict_shell=False,
        commands_in_new_shell=False,
        dependency_shell_commands=[],
        prepare_input_files_cmds=None,
        guest_ports=None,
        container=None,
        working_directory=str(job_directory),
        tool_working_directory=str(job_directory / "working"),
        tmp_directory=lambda: None,
        home_directory=lambda: None,
        job_destination=SimpleNamespace(id="containers", params={"docker_enabled": "true"}, tool_env_names=[]),
        get_command_line=lambda: "samtools --version",
        get_id_tag=lambda: "1",
        container_monitor_command=lambda *args, **kwargs: None,
        set_container=lambda container: None,
        is_cwl_job=False,
        job_id=1,
        remote_command_line=False,
        job_io=SimpleNamespace(version_path=None, check_job_script_integrity=False, get_output_fnames=lambda: []),
    )


def _kubernetes_image(runner: Any, job_wrapper: Any) -> str:
    runner.runner_params = RunnerParams(specs=RUNNER_PARAM_SPECS, params={})
    runner.runner_params["k8s_volume_mounts"] = []
    runner._default_pull_policy = None
    job_state = SimpleNamespace(job_wrapper=job_wrapper, job_file="job.sh", exit_code_file="job.ec")
    (container,) = runner._KubernetesJobRunner__get_k8s_containers(job_state)
    return str(container["image"])


def _gcp_batch_image(runner: Any, job_wrapper: Any) -> str:
    return str(runner._get_container_image(job_wrapper))


def _aws_batch_image(runner: Any, job_wrapper: Any) -> str:
    runner._batch_client = RecordingBatchClient()
    destination_params = {
        "job_queue": "queue/galaxy",
        "platform": "EC2",
        "vcpu": 1,
        "memory": 2048,
        "retry_attempts": 1,
    }
    runner._get_job_definition(job_wrapper, destination_params)
    (job_definition,) = runner._batch_client.job_definitions
    return str(job_definition["containerProperties"]["image"])


SUBMITTED_IMAGE = [
    pytest.param(KubernetesJobRunner, _kubernetes_image, id="kubernetes"),
    pytest.param(GoogleCloudBatchJobRunner, _gcp_batch_image, id="gcp_batch"),
    pytest.param(AWSBatchJobRunner, _aws_batch_image, id="aws_batch"),
]


@pytest.fixture(autouse=True)
def _no_disk_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("galaxy.jobs.runners.get_disk_paths", lambda object_store: set())


def _build_command_line(runner: Any, job_wrapper: Any) -> None:
    runner.build_command_line(job_wrapper, include_work_dir_outputs=False, modify_command_for_container=False)


def _prepare_job(runner: Any, job_wrapper: Any) -> bool:
    runner.runner_params = RunnerParams(specs=RUNNER_PARAM_SPECS, params={})
    job_wrapper.get_state = lambda: Job.states.QUEUED
    job_wrapper.prepare = lambda: True
    return bool(runner.prepare_job(job_wrapper, include_work_dir_outputs=False, modify_command_for_container=False))


def _recorded_image(runner: Any, job_wrapper: Any) -> str:
    core_plugin = runner.app.job_metrics.default_job_instrumenter.get_configured_plugin("core")
    with open(core_plugin.get_container_file_path(job_wrapper.working_directory)) as container_file:
        return str(json.load(container_file)["container_id"])


@pytest.mark.parametrize("images", [(TOOL_IMAGE, DEFAULT_IMAGE), (DEFAULT_IMAGE, TOOL_IMAGE)])
@pytest.mark.parametrize("runner_class, submitted_image", SUBMITTED_IMAGE)
def test_job_is_submitted_in_recorded_container(
    tmp_path: Path,
    runner_class: type[BaseJobRunner],
    submitted_image: Callable[[Any, Any], str],
    images: tuple[str, str],
) -> None:
    container_finder = UnreliableContainerFinder(*images)
    runner = _runner(runner_class, container_finder)
    job_wrapper = _job_wrapper(tmp_path)
    _build_command_line(runner, job_wrapper)

    assert submitted_image(runner, job_wrapper) == _recorded_image(runner, job_wrapper) == images[0]
    assert container_finder.lookups == 1


def test_rebuilding_command_line_resolves_container_again(tmp_path: Path) -> None:
    # A resubmitted job can go to a destination that uses other containers.
    runner = _runner(GoogleCloudBatchJobRunner, UnreliableContainerFinder(DEFAULT_IMAGE, TOOL_IMAGE))
    job_wrapper = _job_wrapper(tmp_path)
    _build_command_line(runner, job_wrapper)
    _build_command_line(runner, job_wrapper)

    assert _gcp_batch_image(runner, job_wrapper) == _recorded_image(runner, job_wrapper) == TOOL_IMAGE


@pytest.mark.parametrize("runner_class, submitted_image", SUBMITTED_IMAGE)
def test_job_requeued_with_new_wrapper_is_submitted_in_recorded_container(
    tmp_path: Path, runner_class: type[BaseJobRunner], submitted_image: Callable[[Any, Any], str]
) -> None:
    # A handler restarted before the job was submitted prepares it again, using a new job wrapper.
    container_finder = UnreliableContainerFinder(DEFAULT_IMAGE, TOOL_IMAGE)
    runner = _runner(runner_class, container_finder)
    assert _prepare_job(runner, _job_wrapper(tmp_path))
    job_wrapper = _job_wrapper(tmp_path)
    assert _prepare_job(runner, job_wrapper)

    assert submitted_image(runner, job_wrapper) == _recorded_image(runner, job_wrapper) == TOOL_IMAGE
    assert container_finder.lookups == 2


def test_job_without_container_is_not_resolved_again_at_submission(tmp_path: Path) -> None:
    container_finder = UnreliableContainerFinder(DEFAULT_IMAGE, None, TOOL_IMAGE)
    runner = _runner(GoogleCloudBatchJobRunner, container_finder)
    job_wrapper = _job_wrapper(tmp_path)
    job_wrapper.requires_containerization = False
    _build_command_line(runner, job_wrapper)
    _build_command_line(runner, job_wrapper)

    with pytest.raises(ValueError, match="No container image found"):
        _gcp_batch_image(runner, job_wrapper)
    assert container_finder.lookups == 2
