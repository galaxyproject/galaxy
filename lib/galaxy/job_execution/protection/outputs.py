"""Protect the outputs of protected jobs before Galaxy persists them.

Runs on the compute host while collecting outputs (``set_metadata``). Every output
file is encrypted in place right before it would be pushed to the object store,
whatever way the output was produced (declared, ``from_work_dir``, discovered,
collection element, extra files). The metadata files of the output's format
(e.g. BAM indexes) are created from the plaintext and encrypted as well. The
result for every output is recorded in a sidecar file that Galaxy checks when
finishing the job, and from which it creates the grants to use the outputs in
further jobs.
"""

import hashlib
import logging
import os
import shutil
import sys
from typing import (
    Annotated,
    Any,
    Final,
    Literal,
    TYPE_CHECKING,
)

from pydantic import (
    BaseModel,
    Field,
    ValidationError,
)

from galaxy.datatypes import sniff
from galaxy.datatypes.crypt4gh import metadata_file_names
from galaxy.model.store.discover import (
    OutputPersistence,
    PLAIN_OUTPUT_PERSISTENCE,
)
from galaxy.util.crypt4gh import (
    check_crypt4gh,
    CRYPT4GH_FILE_EXT,
    iter_relpaths,
    unwrap_crypt4gh_file_ext,
    wrap_crypt4gh_file_ext,
)
from . import (
    ProtectionError,
    read_plan,
    user_message,
    user_traceback,
    UserTracebackFilter,
    write_private_file,
)
from .crypt4gh import (
    Crypt4GHJobRuntime,
    SessionKey,
)
from .metadata_files import create_metadata_files

if TYPE_CHECKING:
    from galaxy.datatypes.registry import Registry
    from galaxy.model import DatasetInstance

log = logging.getLogger(__name__)

SIDECAR_FILE = os.path.join("metadata", "outputs_populated", "protection.json")

OUTCOME_PROTECTED: Final = "protected"
OUTCOME_PURGED: Final = "purged"
OUTCOME_DEFERRED: Final = "deferred"
OUTCOME_FAILED: Final = "failed"
# Outputs without content, nothing to protect.
CONTENTLESS_OUTCOMES = (OUTCOME_PURGED, OUTCOME_DEFERRED)

UnprotectedOutcome = Literal["purged", "deferred", "failed"]


class ProtectedOutput(BaseModel):
    """An output encrypted for the job's user.

    The job encrypts every file of an output with the same session key, the primary file's unless
    that copies an encrypted input: they share one header.
    """

    outcome: Literal["protected"] = OUTCOME_PROTECTED
    ext: str
    header_sha256: str
    # None when the file copies an encrypted input, see ProtectedFileResult.
    compute_header: str | None
    # Relative paths of the extra files the job encrypted.
    extra_files: list[str] = Field(default_factory=list)
    # Relative paths of the extra files copying encrypted inputs, kept as they are.
    copied_extra_files: list[str] = Field(default_factory=list)
    # Names of the metadata files (e.g. BAM indexes) the job encrypted.
    metadata_files: list[str] = Field(default_factory=list)
    # The header of the extra files and metadata files the job encrypted, if any.
    files_header_sha256: str | None = None
    files_compute_header: str | None = None


class UnprotectedOutput(BaseModel):
    outcome: UnprotectedOutcome


OutputRecord = Annotated[ProtectedOutput | UnprotectedOutput, Field(discriminator="outcome")]


class ProtectionSidecar(BaseModel):
    """What the compute host reports about protecting the outputs of a job, for Galaxy to check."""

    # Compute keypair the outputs are encrypted to, None when the inputs were never staged.
    key_ref: str | None = None
    key_expiration: str | None = None
    # Outputs by dataset UUID.
    datasets: dict[str, OutputRecord] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)

    def write(self, job_directory: str) -> None:
        path = os.path.join(job_directory, SIDECAR_FILE)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # Compute headers are bearer capabilities.
        write_private_file(path, self.model_dump_json())

    @classmethod
    def read(cls, job_directory: str) -> "ProtectionSidecar | None":
        """The report of the compute host, ``None`` if it wrote none or an invalid one."""
        path = os.path.join(job_directory, SIDECAR_FILE)
        if not os.path.exists(path):
            return None
        with open(path) as f:
            content = f.read()
        try:
            return cls.model_validate_json(content)
        except ValidationError:
            # Errors would show the compute headers.
            log.error("Invalid protection results in %s", path)
            return None


def output_persistence_for_job(metadata_params: dict[str, Any], datatypes_registry: "Registry") -> OutputPersistence:
    """How the metadata script persists the outputs of the job: protected for jobs with a protection plan."""
    return OutputProtector.for_job(metadata_params, datatypes_registry) or PLAIN_OUTPUT_PERSISTENCE


class OutputProtector(OutputPersistence):
    """Persist the outputs of a job decrypting protected inputs encrypted, and nothing derived from the plaintext."""

    # Tool output, validation errors and job metadata may hold decrypted data.
    stores_tool_output = False
    validates_outputs = False
    writes_job_metadata = False
    # Store exactly the extra files that were protected, not whatever directory collect_extra_files() would find.
    collects_extra_files = False

    def __init__(self, runtime: Crypt4GHJobRuntime, datatypes_registry: "Registry"):
        self.runtime = runtime
        self.datatypes_registry = datatypes_registry
        self.records: dict[str, OutputRecord] = {}
        # The session key of each output by UUID, for its extra files protected later, see protect_extra_files().
        self._session_keys: dict[str, SessionKey] = {}
        self.errors: list[str] = []
        # Encrypted metadata files by output UUID and metadata name, stored once the outputs are.
        self.metadata_file_paths: dict[str, dict[str, str]] = {}

    @classmethod
    def for_job(cls, metadata_params: dict[str, Any], datatypes_registry: "Registry") -> "OutputProtector | None":
        plan_path = metadata_params.get("protection_plan")
        if not plan_path:
            return None
        try:
            plan = read_plan(plan_path)
        except FileNotFoundError:
            raise ProtectionError("The protection plan of this job is missing, its outputs can't be protected.")
        return cls(Crypt4GHJobRuntime(plan), datatypes_registry)

    @property
    def verbose_errors(self) -> bool:
        return self.runtime.plan.recryptor.verbose_errors

    def start(self, extended_metadata_collection: bool) -> None:
        if not extended_metadata_collection:
            raise ProtectionError("Outputs of protected jobs can only be protected with extended metadata collection.")
        # The job's stderr is shown to users, and error messages may quote decrypted data. Protected jobs
        # collect metadata in a process of their own (the 'extended' strategy), the filter goes away with it.
        for handler in logging.getLogger().handlers:
            handler.addFilter(UserTracebackFilter(self.verbose_errors))

    def check_unnamed_outputs(self, unnamed_outputs: list[dict[str, Any]], job_directory: str) -> None:
        if unnamed_outputs:
            raise self.fail(job_directory, "Tools writing unnamed outputs can't be used with encrypted datasets.")

    def format_exc(self) -> str:
        error = sys.exc_info()[1]
        assert error
        return user_traceback(error, self.verbose_errors)

    def before_storing(
        self,
        dataset_instance: "DatasetInstance",
        path: str,
        extra_files_path: str | None = None,
        link_data: bool = False,
    ) -> None:
        self.protect(dataset_instance, path, extra_files_path, link_data=link_data)

    def before_storing_all(self, outputs: list[tuple["DatasetInstance", str | None, bool, str | None]]) -> None:
        # Protect them all first, nothing unprotected may reach the object store.
        to_protect: list[tuple[DatasetInstance, str, str | None, bool]] = []
        for dataset_instance, path, link_data, extra_files_path in outputs:
            if path:
                to_protect.append((dataset_instance, path, extra_files_path, link_data))
            else:
                self.record_deferred(dataset_instance)
        self.protect_all(to_protect)

    def before_storing_declared(
        self, dataset_instance: "DatasetInstance", external_filename: str | None, link_data_only: bool
    ) -> bool:
        return self.protect_declared(dataset_instance, external_filename, link_data_only)

    def tool_provided_attributes(self, attributes: dict[str, Any]) -> dict[str, Any]:
        return self.without_tool_metadata(attributes)

    def discovered_attributes(self, dataset_instance: "DatasetInstance", attributes: dict[str, Any]) -> dict[str, Any]:
        if protected_ext := self.protected_ext(dataset_instance):
            # The data is encrypted now: keep the protected datatype.
            return {**self.without_tool_metadata(attributes), "ext": protected_ext}
        return attributes

    def protect(
        self,
        dataset_instance: "DatasetInstance",
        path: str,
        extra_files_path: str | None = None,
        link_data: bool = False,
    ) -> None:
        """Encrypt the files of an output in place and switch it to the matching Crypt4GH datatype.

        On failure the plaintext is removed, so nothing unprotected can be persisted afterwards.
        """
        uuid = self._uuid(dataset_instance)
        metadata_files_directory = os.path.join(self.runtime.plan.protected_directory, "metadata_files", uuid)
        try:
            if link_data:
                # Linked files stay where they are, they can't be encrypted in place.
                raise ProtectionError("outputs of protected jobs can't be linked data")
            ext = self._protected_ext(dataset_instance.extension, path)
            metadata_file_paths = self._create_metadata_files(ext, path, metadata_files_directory)
            record = ProtectedOutput(ext=ext, header_sha256="", compute_header=None)
            result = self.runtime.protect_file(path, lambda: self._session_key(uuid, record))
            record.header_sha256 = result.header_sha256
            record.compute_header = result.compute_header
            record.extra_files, record.copied_extra_files = self._protect_extra_files(uuid, record, extra_files_path)
            for metadata_path in metadata_file_paths.values():
                # Created from the plaintext, never a copy of an encrypted input.
                self.runtime.protect_file(metadata_path, lambda: self._session_key(uuid, record))
            record.metadata_files = list(metadata_file_paths)
        except Exception as e:
            self._session_keys.pop(uuid, None)
            if not link_data:
                self._discard(path, extra_files_path)
            shutil.rmtree(metadata_files_directory, ignore_errors=True)
            raise self._failed(dataset_instance, e) from e
        dataset_instance.extension = ext
        self.records[uuid] = record
        self.metadata_file_paths[uuid] = metadata_file_paths

    def _session_key(self, uuid: str, record: ProtectedOutput) -> SessionKey:
        """The session key of the files of output ``uuid``, created for its first file the job encrypts."""
        if uuid not in self._session_keys:
            session_key = self.runtime.new_session_key()
            self._session_keys[uuid] = session_key
            record.files_header_sha256 = hashlib.sha256(session_key.user_header).hexdigest()
            record.files_compute_header = session_key.compute_header
        return self._session_keys[uuid]

    def _create_metadata_files(self, ext: str, path: str, directory: str) -> dict[str, str]:
        """Create the metadata files of the plaintext of an output, see :func:`create_metadata_files`."""
        inner_ext = unwrap_crypt4gh_file_ext(ext)
        inner_datatype = self.datatypes_registry.get_datatype_by_extension(inner_ext) if inner_ext else None
        # Encrypted files (e.g. copies of encrypted inputs) have no plaintext to describe.
        if inner_datatype is None or not metadata_file_names(inner_datatype) or check_crypt4gh(path):
            return {}
        return create_metadata_files(inner_datatype, path, directory)

    def protect_declared(
        self, dataset_instance: "DatasetInstance", external_filename: str | None, link_data_only: bool
    ) -> bool:
        """Protect a declared output before anything queues it for the object store.

        Returns whether the output was stored already, while discovering outputs (assign_primary_output).
        """
        dataset = dataset_instance.dataset
        assert dataset
        if external_filename is None:
            self._record_outcome(dataset_instance, OUTCOME_DEFERRED)
        elif dataset.purged:
            self._record_outcome(dataset_instance, OUTCOME_PURGED)
        elif protected_ext := self.protected_ext(dataset_instance):
            # The tool provided extension may have been applied again since. Read it from the object
            # store, not from the declared file.
            dataset_instance.extension = protected_ext
            dataset.external_filename = None
            self.protect_extra_files(dataset_instance, dataset.external_extra_files_path)
            return True
        else:
            self.protect(
                dataset_instance, external_filename, dataset.external_extra_files_path, link_data=link_data_only
            )
        return False

    def protect_extra_files(self, dataset_instance: "DatasetInstance", extra_files_path: str | None) -> None:
        """Encrypt the extra files of an output protected earlier without them, see :meth:`protect`.

        Outputs assigned a discovered file (assign_primary_output) are protected before their
        extra files are located.
        """
        uuid = self._uuid(dataset_instance)
        record = self.records[uuid]
        if not isinstance(record, ProtectedOutput) or record.extra_files or record.copied_extra_files:
            return
        try:
            record.extra_files, record.copied_extra_files = self._protect_extra_files(uuid, record, extra_files_path)
        except Exception as e:
            self._discard_extra_files(extra_files_path)
            raise self._failed(dataset_instance, e) from e

    def _failed(self, dataset_instance: "DatasetInstance", error: Exception) -> ProtectionError:
        """Record that an output could not be protected, its plaintext must be discarded already."""
        message = user_message(error)
        self.records[self._uuid(dataset_instance)] = UnprotectedOutput(outcome=OUTCOME_FAILED)
        self.errors.append(f"Output '{dataset_instance.name}' could not be protected: {message}")
        return ProtectionError(message)

    def _protect_extra_files(
        self, uuid: str, record: ProtectedOutput, extra_files_path: str | None
    ) -> tuple[list[str], list[str]]:
        """Encrypt every extra file in place, return the relative paths of those encrypted and of those copied."""
        encrypted: list[str] = []
        copied: list[str] = []
        if not extra_files_path or not os.path.isdir(extra_files_path):
            return encrypted, copied
        for relpath in iter_relpaths(extra_files_path):
            result = self.runtime.protect_file(
                os.path.join(extra_files_path, relpath), lambda: self._session_key(uuid, record)
            )
            (encrypted if result.compute_header else copied).append(relpath)
        return encrypted, copied

    def protect_all(self, outputs: list[tuple["DatasetInstance", str, str | None, bool]]) -> None:
        """Protect several outputs, see :meth:`protect`: ``(dataset_instance, path, extra_files_path, link_data)``.

        Stops at the first failure: the job fails anyway, don't keep calling the key service. Galaxy purges
        what isn't protected, the plaintext of the remaining outputs is removed like for failed outputs.
        """
        for index, output in enumerate(outputs):
            try:
                self.protect(*output)
            except Exception:
                for _, path, extra_files_path, link_data in outputs[index + 1 :]:
                    if not link_data:
                        self._discard(path, extra_files_path)
                raise

    def _record_outcome(self, dataset_instance: "DatasetInstance", outcome: UnprotectedOutcome) -> None:
        self.records.setdefault(self._uuid(dataset_instance), UnprotectedOutput(outcome=outcome))

    def record_deferred(self, dataset_instance: "DatasetInstance") -> None:
        self._record_outcome(dataset_instance, OUTCOME_DEFERRED)

    @staticmethod
    def without_tool_metadata(attributes: dict[str, Any] | None) -> dict[str, Any]:
        """Tool provided attributes of an output, without those that may be derived from the decrypted data."""
        return {key: value for key, value in (attributes or {}).items() if key not in ("metadata", "info")}

    def protected_ext(self, dataset_instance: "DatasetInstance") -> str | None:
        """Extension of an output protected earlier, ``None`` for other datasets."""
        record = self.records.get(self._uuid(dataset_instance))
        return record.ext if isinstance(record, ProtectedOutput) else None

    def fail(self, job_directory: str, message: str) -> ProtectionError:
        """Fail the job before any output is stored, Galaxy shows the errors reported to it."""
        self.errors.append(message)
        self._write_sidecar(job_directory)
        return ProtectionError(message)

    def finish(self, dataset_instances: list["DatasetInstance"], job_directory: str) -> bool:
        """Report the protection of every output to Galaxy, return whether all of them were protected."""
        # Every file is protected by now.
        self._session_keys.clear()
        self._store_metadata_files(dataset_instances)
        self._check_complete(dataset_instances)
        self._write_sidecar(job_directory)
        return not self.errors

    def _store_metadata_files(self, dataset_instances: list["DatasetInstance"]) -> None:
        """Give the protected outputs their encrypted metadata files, and no other.

        Runs once the outputs are stored: their object store is settled. Metadata files set otherwise,
        e.g. copied from an input, weren't created and protected by this job.
        """
        stored: set[str] = set()
        for dataset_instance in dataset_instances:
            uuid = self._uuid(dataset_instance)
            # Outputs may be listed twice.
            if uuid in stored or (protected_ext := self.protected_ext(dataset_instance)) is None:
                continue
            stored.add(uuid)
            datatype = self.datatypes_registry.get_datatype_by_extension(protected_ext)
            names = metadata_file_names(datatype) if datatype else []
            paths = self.metadata_file_paths.get(uuid, {})
            try:
                for name in names:
                    metadata_file = None
                    if path := paths.get(name):
                        metadata_file = dataset_instance.metadata.spec[name].param.new_file(dataset=dataset_instance)
                        metadata_file.update_from_file(path)
                    setattr(dataset_instance.metadata, name, metadata_file)
            except Exception as e:
                # Galaxy purges the output, the other outputs are still reported.
                self._failed(dataset_instance, e)

    def _check_complete(self, dataset_instances: list["DatasetInstance"]) -> None:
        """Record an error for every output that went around the protection."""
        for dataset_instance in dataset_instances:
            dataset = dataset_instance.dataset
            if dataset is not None and dataset.purged:
                self._record_outcome(dataset_instance, OUTCOME_PURGED)
                continue
            if self._uuid(dataset_instance) not in self.records:
                self.records[self._uuid(dataset_instance)] = UnprotectedOutput(outcome=OUTCOME_FAILED)
                self.errors.append(f"Output '{dataset_instance.name}' was not protected.")

    def _write_sidecar(self, job_directory: str) -> None:
        sidecar = ProtectionSidecar(datasets=self.records, errors=self.errors)
        try:
            sidecar.key_ref = self.runtime.key_ref
            sidecar.key_expiration = self.runtime.key_expiration
        except ProtectionError:
            # The inputs were never staged, there are no outputs to use again.
            pass
        sidecar.write(job_directory)

    def _protected_ext(self, ext: str | None, path: str) -> str:
        inner_ext = unwrap_crypt4gh_file_ext(ext or "") or ext or "data"
        if inner_ext in ("auto", "_sniff_"):
            # Sniffing needs the plaintext, so it has to happen now.
            inner_ext = sniff.guess_ext(path, self.datatypes_registry.sniff_order)
        if inner_ext == CRYPT4GH_FILE_EXT:
            return CRYPT4GH_FILE_EXT
        protected_ext = wrap_crypt4gh_file_ext(inner_ext)
        if self.datatypes_registry.get_datatype_by_extension(protected_ext) is None:
            return CRYPT4GH_FILE_EXT
        return protected_ext

    @staticmethod
    def _uuid(dataset_instance: "DatasetInstance") -> str:
        assert dataset_instance.dataset
        return str(dataset_instance.dataset.uuid)

    @classmethod
    def _discard(cls, path: str, extra_files_path: str | None) -> None:
        try:
            if os.path.exists(path):
                os.remove(path)
        except OSError:
            log.exception("Could not remove an output that failed to be protected")
        cls._discard_extra_files(extra_files_path)

    @staticmethod
    def _discard_extra_files(extra_files_path: str | None) -> None:
        try:
            if extra_files_path and os.path.isdir(extra_files_path):
                shutil.rmtree(extra_files_path)
        except OSError:
            log.exception("Could not remove an output that failed to be protected")
