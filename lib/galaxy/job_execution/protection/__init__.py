"""Compute-side handling of jobs running on protected (encrypted) datasets.

Galaxy authorizes a protected job when preparing it and writes a
:class:`ProtectionPlan` into the job's configs directory. On the compute host,
outside of any tool container, the plan is used to decrypt the inputs into the
job's ``_protected`` directory before the tool runs, and to remove that plaintext
again afterwards. Once the inputs are decrypted, the plan moves into ``_protected``
too: it holds the compute headers of the inputs, and tools read the configs directory.

Crypt4GH is the only protection scheme: the plan, :mod:`.crypt4gh` and the grants of
:mod:`galaxy.managers.dataset_protection` are Crypt4GH's. The scheme recorded on jobs
and grants leaves room for another one, which would bring its own plan, runtime and
grant validation; the interface between them is best extracted then.

This module must stay importable with the ``galaxy-job-execution`` package only,
so it can run on Pulsar and other remote compute hosts.
"""

import json
import logging
import os
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import (
    Any,
    Final,
    TYPE_CHECKING,
)

from pydantic import (
    BaseModel,
    Field,
)

from galaxy.util import asbool

if TYPE_CHECKING:
    from galaxy.model import Job

PROTECTED_DIRECTORY_NAME = "_protected"
# Relative to the job directory, tool containers mount it read-only.
PROTECTED_INPUTS_SUBDIRECTORY = os.path.join(PROTECTED_DIRECTORY_NAME, "inputs")
PLAN_FILENAME = "protection_plan.json"
# Datatypes the compute host creates the metadata files of inputs with, next to the plan.
DATATYPES_CONFIG_FILENAME = "protection_datatypes.xml"
STATE_FILENAME = "state.json"
CRYPT4GH_SCHEME: Final = "crypt4gh"


class RecryptorSettings(BaseModel):
    url: str
    timeout: float = 30
    retries: int = 3
    ca_cert: str | None = None
    client_cert: str | None = None
    client_key: str | None = None
    # Include the underlying errors, which may show the service's address, in messages users see.
    verbose_errors: bool = False

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> "RecryptorSettings | None":
        """Read the compute service of a job destination, ``None`` if it has none."""
        url = params.get("crypt4gh_recryptor_url")
        if not url:
            return None
        return cls(
            url=url,
            timeout=float(params.get("crypt4gh_recryptor_timeout", 30)),
            ca_cert=params.get("crypt4gh_recryptor_ca_cert"),
            client_cert=params.get("crypt4gh_recryptor_client_cert"),
            client_key=params.get("crypt4gh_recryptor_client_key"),
            verbose_errors=asbool(params.get("crypt4gh_recryptor_verbose_errors", False)),
        )


class ProtectedFile(BaseModel):
    source_path: str = Field(description="Path of the encrypted file on the compute host.")
    staged_path: str = Field(description="Path the decrypted file is written to.")
    compute_header: str = Field(description="Base64 header of the file, encrypted to the compute keypair.")
    key_ref: str | None = Field(
        default=None, description="Compute keypair of this header, when not the one of its input."
    )


class ProtectedInput(BaseModel):
    dataset_id: int
    key_ref: str = Field(description="Compute keypair the headers of this input are encrypted to.")
    primary: ProtectedFile
    staged_extra_files_path: str
    source_extra_files_path: str | None = None
    extra_files: dict[str, ProtectedFile] = Field(default_factory=dict)
    # Metadata files of the decrypted format (e.g. BAM indexes) by metadata name, where the tool reads them.
    metadata_files: dict[str, ProtectedFile] = Field(
        default_factory=dict, description="Metadata files stored encrypted with the dataset, decrypted like it."
    )
    created_metadata_files: dict[str, str] = Field(
        default_factory=dict,
        description="Paths of the metadata files created from the decrypted file, for datasets stored without them.",
    )
    ext: str = Field(description="Extension of the decrypted datatype.")

    def staged_metadata_file(self, name: str) -> str | None:
        """Where the tool reads the decrypted metadata file ``name``, ``None`` if the job has none."""
        if metadata_file := self.metadata_files.get(name):
            return metadata_file.staged_path
        return self.created_metadata_files.get(name)


class ProtectionPlan(BaseModel):
    job_directory: str
    output_key_ref: str = Field(description="Compute keypair outputs get encrypted to.")
    recryptor: RecryptorSettings
    inputs: list[ProtectedInput]
    datatypes_config: str | None = Field(
        default=None, description="Datatypes registry for creating the metadata files of inputs, when needed."
    )
    encrypted_inputs: list[str] = Field(
        default_factory=list,
        description="Paths of protected inputs passed to the tool encrypted, outputs copying them are kept as they are.",
    )

    @property
    def protected_directory(self) -> str:
        return protected_directory(self.job_directory)

    @property
    def inputs_directory(self) -> str:
        return protected_inputs_directory(self.job_directory)

    @cached_property
    def inputs_by_dataset_id(self) -> dict[int, ProtectedInput]:
        # Paths of every input are rewritten while building the command line.
        return {protected_input.dataset_id: protected_input for protected_input in self.inputs}

    def staged_input(self, dataset_id: int) -> ProtectedInput | None:
        return self.inputs_by_dataset_id.get(dataset_id)

    def write(self, path: str) -> None:
        # The plan carries bearer capabilities (headers sealed to the compute key).
        write_private_file(path, self.model_dump_json())

    @classmethod
    def read(cls, path: str) -> "ProtectionPlan":
        with open(path) as f:
            return cls.model_validate(json.load(f))


def write_private_file(path: str, content: str) -> None:
    """Write a file only its owner can read, for files holding bearer capabilities."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        # The mode only applies to new files.
        os.fchmod(f.fileno(), 0o600)
        f.write(content)


def protected_directory(job_directory: str) -> str:
    # Next to working/ rather than inside it, so output discovery never sees decrypted inputs.
    return os.path.join(job_directory, PROTECTED_DIRECTORY_NAME)


def plan_job_directory(plan_path: str) -> str:
    """The job directory of the plan at ``plan_path``, in the job's configs directory."""
    return os.path.dirname(os.path.dirname(os.path.abspath(plan_path)))


def protected_plan_path(plan_path: str) -> str:
    """Where the plan at ``plan_path`` is moved to once the inputs are decrypted, out of the tool's reach."""
    return os.path.join(protected_directory(plan_job_directory(plan_path)), PLAN_FILENAME)


def read_plan(plan_path: str) -> "ProtectionPlan":
    """The plan of the job, wherever it is: moved once the inputs are decrypted, still at ``plan_path`` otherwise."""
    moved_path = protected_plan_path(plan_path)
    return ProtectionPlan.read(moved_path if os.path.exists(moved_path) else plan_path)


def protected_inputs_directory(job_directory: str) -> str:
    """Where the inputs of a protected job are decrypted."""
    return os.path.join(job_directory, PROTECTED_INPUTS_SUBDIRECTORY)


class ProtectionError(Exception):
    """A user-facing error preparing or finishing a protected job. Never contains key material."""


def insecure_destination_error(problems: list[str]) -> ProtectionError:
    """Refuse a job whose destination can't keep the decrypted data of its inputs safe."""
    return ProtectionError(
        "This job uses encrypted datasets but its destination can't run it securely: "
        + "; ".join(problems)
        + ". Contact your Galaxy administrator."
    )


class JobProtectionPolicy:
    """How a job keeps the data it decrypts safe, asked at fixed points of every job's lifecycle.

    This one is for jobs decrypting nothing, it changes nothing. Jobs decrypting protected inputs get
    theirs from ``DatasetProtectionManager.job_policy``.
    """

    # Whether the job directory may be kept after the job, or archived when the job is resubmitted.
    keeps_job_directory = True
    # Whether tool output (streams, the job messages quoting them, dataset info) may be stored.
    stores_tool_output = True
    # Whether the job may use the outputs of an equivalent job instead of running.
    may_use_cached_job = True
    # Whether failed jobs store what the tool wrote into the job directory as their outputs, otherwise
    # :meth:`fail` cleans up their outputs.
    stores_outputs_of_failed_jobs = True

    def setup_failure(self, job_directory: str) -> str | None:
        """Why preparing the job on the compute host failed, if it did: the tool never ran."""
        return None

    def purged_outputs(self, job: "Job") -> set[str]:
        """What :meth:`finish` needs to know of the outputs before importing what the compute host reports."""
        return set()

    def fail(self, job: "Job", job_directory: str) -> str | None:
        """Clean up the outputs of the failed job, returns the errors explaining the failure."""
        return None

    def finish(self, job: "Job", job_directory: str, purged_outputs: set[str]) -> str | None:
        """Check the outputs of the finished job, returns why the job must fail."""
        return None


NO_JOB_PROTECTION = JobProtectionPolicy()


def user_message(error: BaseException) -> str:
    """What users may see of an error: unexpected errors may show decrypted data, only their type is shown."""
    return str(error) if isinstance(error, ProtectionError) else f"Unexpected error ({type(error).__name__})"


def user_traceback(error: BaseException, verbose_errors: bool = False) -> str:
    """The traceback of an error for the logs of protected jobs, which users see.

    It locates the error with its stack and ends with :func:`user_message`, without the errors it was
    raised from. Administrators get the full traceback with verbose errors.
    """
    if verbose_errors:
        return "".join(traceback.format_exception(type(error), error, error.__traceback__))
    stack = traceback.format_tb(error.__traceback__)
    return "".join(["Traceback (most recent call last):\n", *stack, f"{user_message(error)}\n"])


class UserTracebackFilter(logging.Filter):
    """Log records with the tracebacks of :func:`user_traceback`, for log handlers of protected jobs."""

    def __init__(self, verbose_errors: bool = False):
        super().__init__()
        self.verbose_errors = verbose_errors

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        if error is not None and not self.verbose_errors:
            record.msg = f"{record.getMessage()}\n{user_traceback(error).rstrip()}"
            record.args = None
            record.exc_info = None
            record.exc_text = None
        return True


@dataclass
class ProtectionDestination:
    """What the job's runner and destination provide, as far as running protected jobs is concerned.

    Runners describe themselves, see ``BaseJobRunner.protection_capabilities``.
    """

    metadata_strategy: str
    # Metadata, and so output encryption, is collected within the job, on the compute host.
    metadata_in_job: bool
    rewrite_parameters: bool
    recryptor: RecryptorSettings | None
    live_tool_output_reporting: bool = False
    runs_job_script_in_container: bool = False
    # The job is split into tasks, see TaskedJobRunner.
    has_tasks: bool = False
    is_pulsar: bool = False
    # Pulsar runs the tool right after evaluating it remotely, its inputs can't be decrypted in between.
    runs_tool_right_after_remote_evaluation: bool = False

    @classmethod
    def from_params(
        cls,
        params: Mapping[str, Any],
        *,
        metadata_strategy: str,
        metadata_in_job: bool,
        runs_job_script_in_container: bool,
    ) -> "ProtectionDestination":
        """Read the parameters of a job destination, along with what its runner decided for the job."""
        return cls(
            metadata_strategy=metadata_strategy,
            metadata_in_job=metadata_in_job,
            rewrite_parameters=asbool(params.get("rewrite_parameters", False)),
            recryptor=RecryptorSettings.from_params(params),
            live_tool_output_reporting=asbool(params.get("live_tool_output_reporting", False)),
            runs_job_script_in_container=runs_job_script_in_container,
        )

    def check(self, outputs_in_job_directory: bool) -> None:
        problems = []
        if self.metadata_strategy != "extended":
            problems.append("metadata_strategy must be 'extended'")
        if not outputs_in_job_directory:
            # Otherwise tools write decrypted data directly to the object store.
            problems.append(
                "tools must write outputs into the job directory (enable outputs_to_working_directory, "
                "or stage the outputs of Pulsar destinations)"
            )
        if self.has_tasks:
            problems.append("jobs can't be split into tasks")
        if not self.metadata_in_job:
            # Runners collecting metadata afterwards can't encrypt the outputs before the protected data is removed.
            problems.append(
                "metadata must be collected within the job (embed_metadata_in_job, remote_metadata on Pulsar)"
            )
        if self.is_pulsar and not self.rewrite_parameters:
            # Otherwise the protection plan would hold paths of the Galaxy server.
            problems.append("Pulsar destinations must use rewrite_parameters")
        if self.runs_tool_right_after_remote_evaluation:
            problems.append("Pulsar destinations can't use remote tool evaluation")
        if self.live_tool_output_reporting:
            # The API would serve the tool's live output, which may contain decrypted data.
            problems.append("live_tool_output_reporting must be disabled")
        if self.runs_job_script_in_container:
            # The inputs are decrypted by the job script, outside of the tool's container.
            problems.append("its runner runs the whole job script in the tool's container")
        if self.recryptor is None:
            problems.append("it has no Crypt4GH recryptor service (crypt4gh_recryptor_url) configured")
        if problems:
            raise insecure_destination_error(problems)


@dataclass
class ProtectedFileResult:
    """An output file that was encrypted in place for the job's user, or was encrypted already."""

    # SHA-256 of the header the file now starts with.
    header_sha256: str
    # Base64 header of the file encrypted to the compute keypair, i.e. the grant to compute on it again.
    # None for files that were encrypted already: users authorize them like uploads.
    compute_header: str | None
