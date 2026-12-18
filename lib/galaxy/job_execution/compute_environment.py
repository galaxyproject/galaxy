import os
from abc import (
    ABCMeta,
    abstractmethod,
)
from typing import (
    Any,
    TYPE_CHECKING,
    TypedDict,
)

from galaxy.job_execution.datasets import DeferrableObjectsT
from galaxy.job_execution.setup import JobIO
from galaxy.model import (
    Dataset,
    Job,
    MetadataFile,
)

if TYPE_CHECKING:
    from galaxy.job_execution.protection import (
        ProtectedInput,
        ProtectionPlan,
    )


def dataset_path_to_extra_path(path: str) -> str:
    base_path = path[0 : -len(".dat")]
    return f"{base_path}_files"


class ComputeEnvironment(metaclass=ABCMeta):
    """Definition of the job as it will be run on the (potentially) remote
    compute server.
    """

    def __init__(self):
        self.materialized_objects: dict[str, DeferrableObjectsT] = {}

    @abstractmethod
    def output_names(self):
        """Output unqualified filenames defined by job."""

    @abstractmethod
    def input_path_rewrite(self, dataset):
        """Input path for specified dataset."""

    @abstractmethod
    def output_path_rewrite(self, dataset):
        """Output path for specified dataset."""

    @abstractmethod
    def input_extra_files_rewrite(self, dataset):
        """Input extra files path rewrite for specified dataset."""

    @abstractmethod
    def output_extra_files_rewrite(self, dataset):
        """Output extra files path rewrite for specified dataset."""

    def input_extra_files_path(self, dataset) -> str | None:
        """Where the tool finds an input's extra files folder, or ``None`` if the input has none.

        Rewriting the path makes Pulsar stage the folder and fail the job if it is missing,
        so the rewrite is only requested for a folder that exists.
        """
        extra_files_path: str = dataset.extra_files_path
        if not os.path.exists(extra_files_path):
            return None
        rewrite: str | None = self.input_extra_files_rewrite(dataset)
        return rewrite or extra_files_path

    @abstractmethod
    def input_metadata_rewrite(self, dataset, metadata_name: str, metadata_file: MetadataFile | None) -> str | None:
        """Path rewrite for the input dataset's metadata file of this name, ``metadata_file`` is ``None`` if unset."""

    def input_extension_rewrite(self, dataset) -> str | None:
        """The extension the tool sees for an input (``$input.ext``), ``None`` to keep the dataset's own."""
        return None

    def input_metadata_files_rewrite(self, dataset) -> list[tuple[str, str]] | None:
        """``(file extension, path)`` of the metadata files the tool reads for an input.

        ``None`` to list the stored ones, each rewritten with :meth:`input_metadata_rewrite`.
        """
        return None

    @abstractmethod
    def unstructured_path_rewrite(self, path):
        """Rewrite loc file paths, etc.."""

    def container_path_rewrite(self, path):
        """Rewrite a resolved container image path for the compute environment.

        No-op by default; overridden where Galaxy and the compute environment
        may resolve container images at different filesystem paths (e.g. Pulsar
        in ``rewrite_parameters`` mode).
        """
        return None

    def remote_evaluation_job_io(self, job_io: JobIO):
        """Contents of ``job_io.json`` for evaluating the tool where the job runs."""
        return job_io.to_dict()

    def remote_evaluation_unstructured_paths(self) -> dict[str, str]:
        """Unstructured paths rewritten while Galaxy prepared the job, for remote evaluation."""
        return {}

    @abstractmethod
    def working_directory(self):
        """Job working directory (potentially remote)"""

    @abstractmethod
    def config_directory(self):
        """Directory containing config files (potentially remote)"""

    @abstractmethod
    def env_config_directory(self):
        """Working directory (possibly as environment variable evaluation)."""

    @abstractmethod
    def sep(self):
        """os.path.sep for the platform this job will execute in."""

    @abstractmethod
    def new_file_path(self):
        """Absolute path to dump new files for this job on compute server."""

    @abstractmethod
    def tool_directory(self):
        """Absolute path to tool files for this job on compute server."""

    @abstractmethod
    def version_path(self):
        """Location of the version file for the underlying tool."""

    @abstractmethod
    def home_directory(self):
        """Home directory of target job - none if HOME should not be set."""

    @abstractmethod
    def tmp_directory(self):
        """Temp directory of target job - none if HOME should not be set."""

    @abstractmethod
    def galaxy_url(self):
        """URL to access Galaxy API from for this compute environment."""

    @abstractmethod
    def get_file_sources_dict(self) -> dict[str, Any]:
        """Return file sources dict for current user."""


class SimpleComputeEnvironment:
    def config_directory(self):
        return os.path.join(self.working_directory(), "configs")  # type: ignore[attr-defined]

    def sep(self):
        return os.path.sep


class SharedComputeEnvironment(SimpleComputeEnvironment, ComputeEnvironment):
    """Default ComputeEnvironment for job and task wrapper to pass
    to ToolEvaluator - valid when Galaxy and compute share all the relevant
    file systems.
    """

    job_id: JobIO
    job: Job

    def __init__(self, job_io: JobIO, job: Job):
        self.job_io = job_io
        self.job = job

    def get_file_sources_dict(self) -> dict[str, Any]:
        return self.job_io.file_sources_dict

    def output_names(self):
        return self.job_io.get_output_basenames()

    def output_paths(self):
        return self.job_io.get_output_fnames()

    def input_path_rewrite(self, dataset):
        return str(self.job_io.get_input_path(dataset))

    def output_path_rewrite(self, dataset):
        return str(self.job_io.get_output_path(dataset))

    def input_extra_files_rewrite(self, dataset):
        input_path_rewrite = self.input_path_rewrite(dataset)
        return dataset_path_to_extra_path(input_path_rewrite)

    def output_extra_files_rewrite(self, dataset):
        output_path_rewrite = self.output_path_rewrite(dataset)
        return dataset_path_to_extra_path(output_path_rewrite)

    def input_metadata_rewrite(self, dataset, metadata_name: str, metadata_file: MetadataFile | None) -> str | None:
        return None

    def unstructured_path_rewrite(self, path):
        return None

    def working_directory(self):
        return self.job_io.working_directory

    def env_config_directory(self):
        """Working directory (possibly as environment variable evaluation)."""
        return "$_GALAXY_JOB_DIR"

    def new_file_path(self):
        return self.job_io.new_file_path

    def version_path(self):
        return self.job_io.version_path

    def tool_directory(self):
        return self.job_io.tool_directory

    def home_directory(self):
        return self.job_io.home_directory

    def tmp_directory(self):
        return self.job_io.tmp_directory

    def galaxy_url(self):
        return self.job_io.galaxy_url


class RemoteEvaluationPaths(TypedDict):
    """Compute paths of a job's files, the contents of ``compute_environment.json``."""

    datasets: dict[str, str]
    extra_files: dict[str, str]
    metadata_files: dict[str, str]
    unstructured: dict[str, str]


class RemoteComputeEnvironment(SharedComputeEnvironment):
    """Resolve job files through the compute paths Galaxy recorded for remote tool evaluation.

    Files are looked up by database ids, which the imported job model keeps, so evaluation
    needs no object store.
    """

    def __init__(self, job_io: JobIO, job: Job, paths: RemoteEvaluationPaths):
        super().__init__(job_io, job)
        self.paths = paths

    def input_path_rewrite(self, dataset):
        path = self.paths["datasets"].get(str(dataset.dataset.id))
        if path is None:
            # Deferred inputs are materialized by the evaluator, into files outside the object store.
            return super().input_path_rewrite(dataset)
        return path

    def output_path_rewrite(self, dataset):
        return self.paths["datasets"][str(dataset.dataset.id)]

    def input_extra_files_rewrite(self, dataset):
        path = self.paths["extra_files"].get(str(dataset.dataset.id))
        if path is None:
            return super().input_extra_files_rewrite(dataset)
        return path

    def input_extra_files_path(self, dataset) -> str | None:
        # Galaxy recorded the folders that exist, there is no object store to look them up in.
        return self.paths["extra_files"].get(str(dataset.dataset.id))

    def input_metadata_rewrite(self, dataset, metadata_name: str, metadata_file: MetadataFile | None) -> str | None:
        return self.paths["metadata_files"].get(metadata_file_key(dataset, metadata_name))

    def unstructured_path_rewrite(self, path):
        return self.paths["unstructured"].get(path)


def metadata_file_key(dataset_instance, metadata_name: str) -> str:
    # Metadata file uuids may be missing or shared between rows, and their ids aren't exported.
    return f"{dataset_instance.__class__.__name__}:{dataset_instance.id}:{metadata_name}"


def remote_evaluation_paths(
    job_io: JobIO, compute_environment: ComputeEnvironment, unstructured: dict[str, str] | None = None
) -> RemoteEvaluationPaths:
    """Record where the job's files are for the compute environment, by dataset id and metadata name."""
    datasets: dict[str, str] = {}
    extra_files: dict[str, str] = {}
    metadata_files: dict[str, str] = {}
    for dataset in job_io.get_input_datasets():
        if dataset.state == Dataset.states.DEFERRED:
            # The evaluator materializes these.
            continue
        assert dataset.dataset
        dataset_id = str(dataset.dataset.id)
        datasets[dataset_id] = compute_environment.input_path_rewrite(dataset) or str(job_io.get_input_path(dataset))
        if dataset.dataset.extra_files_path_exists():
            extra_files[dataset_id] = compute_environment.input_extra_files_rewrite(dataset)
        for name, value in dataset.metadata.items():
            if isinstance(value, MetadataFile):
                metadata_files[metadata_file_key(dataset, name)] = (
                    compute_environment.input_metadata_rewrite(dataset, name, value) or value.get_file_name()
                )
    for output_dataset, path in job_io.get_output_hdas_and_fnames().values():
        assert output_dataset.dataset
        datasets[str(output_dataset.dataset.id)] = compute_environment.output_path_rewrite(output_dataset) or str(path)
    return {
        "datasets": datasets,
        "extra_files": extra_files,
        "metadata_files": metadata_files,
        "unstructured": unstructured or {},
    }


class ProtectedInputsComputeEnvironment(ComputeEnvironment):
    """Point the tool at decrypted copies of protected inputs, delegate everything else.

    The decrypted copies are produced on the compute host before the tool runs, as
    described by the job's :class:`~galaxy.job_execution.protection.ProtectionPlan`.
    """

    def __init__(self, base: ComputeEnvironment, plan: "ProtectionPlan"):
        self.base = base
        self.plan = plan

    @property
    def materialized_objects(self) -> dict[str, DeferrableObjectsT]:
        return self.base.materialized_objects

    @materialized_objects.setter
    def materialized_objects(self, value: dict[str, DeferrableObjectsT]) -> None:
        # Set by the tool evaluator, read by runners from the environment they created.
        self.base.materialized_objects = value

    def input_path_rewrite(self, dataset):
        base_path = self.base.input_path_rewrite(dataset)
        protected_input = self.plan.staged_input(dataset.dataset.id)
        return protected_input.primary.staged_path if protected_input else base_path

    def input_extra_files_rewrite(self, dataset):
        base_path = self.base.input_extra_files_rewrite(dataset)
        protected_input = self.plan.staged_input(dataset.dataset.id)
        return protected_input.staged_extra_files_path if protected_input else base_path

    def input_extra_files_path(self, dataset) -> str | None:
        protected_input = self.plan.staged_input(dataset.dataset.id)
        if protected_input is None:
            return self.base.input_extra_files_path(dataset)
        # Decrypted before the tool runs, when the input has extra files.
        return protected_input.staged_extra_files_path if protected_input.extra_files else None

    def output_names(self):
        return self.base.output_names()

    def output_path_rewrite(self, dataset):
        return self.base.output_path_rewrite(dataset)

    def output_extra_files_rewrite(self, dataset):
        return self.base.output_extra_files_rewrite(dataset)

    def _protected_input(self, dataset) -> "ProtectedInput | None":
        """The decrypted input ``dataset`` is, ``None`` for inputs the tool reads as stored."""
        # Unset optional inputs (NoneDataset) have no dataset id.
        dataset_id = getattr(dataset.dataset, "id", None)
        return self.plan.staged_input(dataset_id) if isinstance(dataset_id, int) else None

    def input_metadata_rewrite(self, dataset, metadata_name: str, metadata_file: MetadataFile | None) -> str | None:
        if (protected_input := self._protected_input(dataset)) is None:
            return self.base.input_metadata_rewrite(dataset, metadata_name, metadata_file)
        # The stored metadata files of decrypted inputs are encrypted, the tool reads the decrypted ones.
        return protected_input.staged_metadata_file(metadata_name) or str(dataset.metadata.spec[metadata_name].no_value)

    def input_extension_rewrite(self, dataset) -> str | None:
        if (protected_input := self._protected_input(dataset)) is None:
            return self.base.input_extension_rewrite(dataset)
        # Tools read decrypted inputs in their inner format, e.g. `bam` for a `bam.c4gh` dataset.
        return protected_input.ext

    def input_metadata_files_rewrite(self, dataset) -> list[tuple[str, str]] | None:
        if (protected_input := self._protected_input(dataset)) is None:
            return self.base.input_metadata_files_rewrite(dataset)
        # Decrypted, or created by the job when the input is stored without them (e.g. a BAM index).
        return [
            (dataset.metadata.spec[name].file_ext, path)
            for name in dataset.metadata_file_types
            if (path := protected_input.staged_metadata_file(name))
        ]

    def unstructured_path_rewrite(self, path):
        return self.base.unstructured_path_rewrite(path)

    def remote_evaluation_job_io(self, job_io: JobIO):
        return self.base.remote_evaluation_job_io(job_io)

    def remote_evaluation_unstructured_paths(self) -> dict[str, str]:
        return self.base.remote_evaluation_unstructured_paths()

    def container_path_rewrite(self, path):
        return self.base.container_path_rewrite(path)

    def working_directory(self):
        return self.base.working_directory()

    def config_directory(self):
        return self.base.config_directory()

    def env_config_directory(self):
        return self.base.env_config_directory()

    def sep(self):
        return self.base.sep()

    def new_file_path(self):
        return self.base.new_file_path()

    def tool_directory(self):
        return self.base.tool_directory()

    def version_path(self):
        return self.base.version_path()

    def home_directory(self):
        return self.base.home_directory()

    def tmp_directory(self):
        return self.base.tmp_directory()

    def galaxy_url(self):
        return self.base.galaxy_url()

    def get_file_sources_dict(self) -> dict[str, Any]:
        return self.base.get_file_sources_dict()
