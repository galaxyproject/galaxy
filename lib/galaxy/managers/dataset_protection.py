"""Server-managed authorization for computing on protected (encrypted) datasets.

Protected datasets are stored encrypted. Decrypting them for a job requires a
*grant*: scheme-specific material (for Crypt4GH, the dataset header re-encrypted
to a compute keypair) that a user submits for themselves. Grants are bound to a
``(user, Dataset)`` pair and kept out of dataset metadata, so copying, sharing,
importing or exporting a dataset never transfers the ability to decrypt it.

Crypt4GH is the only protection scheme. Grants record their scheme, so that another
one can be added next to it.
"""

import base64
import hashlib
import io
import logging
import os
from collections.abc import (
    Callable,
    Collection,
)
from datetime import (
    datetime,
    timedelta,
)
from typing import (
    Any,
    TYPE_CHECKING,
)

from pydantic import (
    BaseModel,
    Field,
    TypeAdapter,
    ValidationError,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from galaxy.config import GalaxyAppConfiguration
from galaxy.datatypes.crypt4gh import (
    Crypt4GH,
)
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.job_execution.protection import (
    CRYPT4GH_SCHEME,
    DATATYPES_CONFIG_FILENAME,
    JobProtectionPolicy,
    NO_JOB_PROTECTION,
    protected_inputs_directory,
    ProtectedFile,
    ProtectedInput,
    ProtectionDestination,
    ProtectionError,
    ProtectionPlan,
)
from galaxy.job_execution.protection.outputs import (
    CONTENTLESS_OUTCOMES,
    OUTCOME_PURGED,
    ProtectedOutput,
    ProtectionSidecar,
)
from galaxy.job_execution.protection.stage import (
    CLEANUP_FAILURE_FILE,
    PROTECTION_SETUP_FAILURE_FILE,
)
from galaxy.model import (
    Dataset,
    DatasetInstance,
    DatasetProtectionGrant,
    Job,
    User,
)
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.schema.dataset_protection import (
    Crypt4GHGrantPayload,
    DatasetProtectionStatus,
    KeyExpirationDate,
    MAX_GRANT_LIFETIME,
)
from galaxy.tool_util_models.tool_source import FileSourceConfigFile
from galaxy.tools.parameters import visit_input_values
from galaxy.tools.parameters.basic import (
    BaseDataToolParameter,
    DataToolParameter,
)
from galaxy.util import now
from galaxy.util.crypt4gh import (
    check_crypt4gh,
    is_crypt4gh_file_ext,
    iter_relpaths,
    MAX_CRYPT4GH_HEADER_SIZE,
    read_crypt4gh_header,
    unwrap_crypt4gh_file_ext,
)

if TYPE_CHECKING:
    from galaxy.job_execution.compute_environment import ComputeEnvironment
    from galaxy.tools import Tool

log = logging.getLogger(__name__)

_KEY_EXPIRATION_DATE = TypeAdapter(KeyExpirationDate)

GRANT_SOURCE_USER = "user"
# Tool types that run a plain command line on the compute host. Others (interactive tools,
# data managers, expression tools, ...) would expose decrypted data outside of the job.
PROTECTED_TOOL_TYPES = ("default",)
# For grants of key services not reporting their minimum (crypt4gh-recryptor-service before 0.10.0):
# they refuse compute keypairs expiring within a day also while the outputs are encrypted, after the
# tool ran, so the keypair must outlive the job by that day.
KEY_SERVICE_EXPIRY_MARGIN = timedelta(days=1)
JOB_TTL_MARGIN = timedelta(hours=1)


class ExtraFilesKey(BaseModel):
    """The compute keypair of the extra files and metadata files of a job output copying an encrypted input.

    The job encrypted them with a session key of their own, the user only authorizes the primary file.
    """

    key_ref: str
    expires_at: datetime
    min_remaining_secs: int | None = None


class Crypt4GHGrantData(BaseModel):
    """The ``grant_data`` of Crypt4GH grants. Headers are bearer capabilities."""

    # How long before its expiration the compute service stops starting jobs with the grant's keypair, from
    # the user's authorization. Unknown with key services that don't report it.
    min_remaining_secs: int | None = None
    # Header of the primary file encrypted to the grant's compute keypair. Missing for job outputs
    # copying an encrypted input, until the user authorizes them.
    compute_header: str | None = None
    # Relative paths of the extra files the job that created the dataset encrypted.
    extra_files: list[str] = Field(default_factory=list)
    # Names of the metadata files (e.g. BAM indexes) the job that created the dataset encrypted.
    # Jobs encrypt every file of an output with the session key of its primary file: these share its header.
    metadata_files: list[str] = Field(default_factory=list)
    # Unless the primary file copies an encrypted input: the header of the extra files and metadata files then,
    # and its compute keypair.
    files_compute_header: str | None = None
    extra_files_key: ExtraFilesKey | None = None
    # Extra files copying encrypted inputs of the job that created them, they can't be decrypted.
    copied_extra_files: list[str] = Field(default_factory=list)


def _grant_data(grant: DatasetProtectionGrant) -> Crypt4GHGrantData:
    return Crypt4GHGrantData.model_validate(grant.grant_data or {})


def _job_files_key(grant: DatasetProtectionGrant) -> ExtraFilesKey:
    """The compute keypair of the extra files and metadata files of the dataset of ``grant``."""
    grant_data = _grant_data(grant)
    return grant_data.extra_files_key or ExtraFilesKey(
        key_ref=grant.key_ref, expires_at=grant.expires_at, min_remaining_secs=grant_data.min_remaining_secs
    )


def _job_files_header(grant: DatasetProtectionGrant) -> str | None:
    """The compute header of the extra files and metadata files of the dataset of ``grant``."""
    grant_data = _grant_data(grant)
    return grant_data.files_compute_header or grant_data.compute_header


def _usable_until(expires_at: datetime, min_remaining_secs: int | None, fallback_margin: timedelta) -> datetime:
    """Until when new jobs can use a compute keypair.

    The compute service refuses to start jobs with keypairs expiring within its minimum, which covers
    the time jobs queue and run. ``fallback_margin`` applies when the minimum is unknown.
    """
    margin = fallback_margin if min_remaining_secs is None else timedelta(seconds=min_remaining_secs)
    return expires_at - margin


def _key_usable_until(key: ExtraFilesKey, fallback_margin: timedelta) -> datetime:
    return _usable_until(key.expires_at, key.min_remaining_secs, fallback_margin)


def _grant_usable_until(grant: DatasetProtectionGrant, fallback_margin: timedelta) -> datetime:
    return _usable_until(grant.expires_at, _grant_data(grant).min_remaining_secs, fallback_margin)


def _set_grant_data(grant: DatasetProtectionGrant, grant_data: Crypt4GHGrantData) -> None:
    # Only what was set and known, the stored data stays as small as it was.
    grant.grant_data = grant_data.model_dump(mode="json", exclude_unset=True, exclude_none=True)


def _can_decrypt_inputs(tool: "Tool") -> bool:
    if tool.tool_type not in PROTECTED_TOOL_TYPES:
        return False
    # Tools given the user's file sources (e.g. export_remote) would send the decrypted data out of Galaxy.
    return not any(isinstance(config_file, FileSourceConfigFile) for config_file in tool.config_files)


def _shown_name(dataset_instance: DatasetInstance) -> str:
    """The name of the dataset users see, for conversions the one of the dataset they convert."""
    shown = dataset_instance
    for association in getattr(dataset_instance, "implicitly_converted_parent_datasets", []):
        if source := association.parent_hda or association.parent_ldda:
            shown = source
            break
    return shown.name or ""


def _lacks_extra_files(grant: DatasetProtectionGrant) -> bool:
    """Whether the dataset's extra files were protected by another user's job: users only authorize the primary file."""
    if _grant_data(grant).extra_files:
        return False
    return any(
        _grant_data(other).extra_files
        for other in grant.dataset.protection_grants
        if other.scheme == grant.scheme and other.user_id != grant.user_id
    )


def _unsupported_tool_message(tool: "Tool") -> str:
    return f"Tool '{tool.name}' can't be used with encrypted datasets."


def _decrypted_ext(dataset_instance: DatasetInstance) -> str:
    """The extension tools read a decrypted input as: its inner format, ``data`` for the generic wrapper."""
    return unwrap_crypt4gh_file_ext(dataset_instance.extension) or "data"


def _job_outputs(job: Job) -> list[DatasetInstance]:
    """Every dataset a job produced, including discovered datasets and collection elements."""
    # HDAs and LDDAs have separate id sequences.
    outputs: dict[tuple[type, int], DatasetInstance] = {}
    associations: list[Any] = [*job.output_datasets, *job.output_library_datasets]
    for association in associations:
        outputs[(type(association.dataset), association.dataset.id)] = association.dataset
    collections: list[Any] = [
        association.dataset_collection_instance for association in job.output_dataset_collection_instances
    ]
    collections.extend(association.dataset_collection for association in job.output_dataset_collections)
    for collection in collections:
        if collection is not None:
            for dataset_instance in collection.dataset_instances:
                # Jobs mapped over a collection share its implicit output collections, skip the other jobs' elements.
                creating_job_id = dataset_instance.dataset.job_id
                if creating_job_id is None or creating_job_id == job.id:
                    outputs[(type(dataset_instance), dataset_instance.id)] = dataset_instance
    return list(outputs.values())


def _outputs_in_directory(job: Job, compute_environment: "ComputeEnvironment", directory: str) -> bool:
    """Whether the tool writes every declared output of the job inside ``directory``."""
    associations: list[Any] = [*job.output_datasets, *job.output_library_datasets]
    for association in associations:
        # None when a runner doesn't relocate the output: the tool writes to its final location.
        path = compute_environment.output_path_rewrite(association.dataset)
        # Remote paths for Pulsar, they can't be resolved on the Galaxy server.
        if not path or not os.path.abspath(path).startswith(os.path.join(os.path.abspath(directory), "")):
            return False
    return True


def _extra_files_usable_until(grant: DatasetProtectionGrant, fallback_margin: timedelta) -> datetime | None:
    """Until when new jobs can use the compute keypair of extra files kept from an earlier grant, if any."""
    grant_data = _grant_data(grant)
    if not grant_data.extra_files_key or not grant_data.extra_files:
        return None
    return _key_usable_until(grant_data.extra_files_key, fallback_margin)


def _extra_files_expire(grant: DatasetProtectionGrant, fallback_margin: timedelta) -> bool:
    """Whether extra files kept from an earlier grant use a compute keypair new jobs can't use anymore."""
    usable_until = _extra_files_usable_until(grant, fallback_margin)
    return usable_until is not None and usable_until <= now()


_ENCRYPTED_USE_HINT = "It can still be used as-is by tools taking Crypt4GH formats (e.g. c4gh) as input."


def _grant_refusal(
    grant: DatasetProtectionGrant, dataset_instance: DatasetInstance, fallback_margin: timedelta
) -> str | None:
    """Why a usable grant still can't decrypt the dataset in a new job, if it can't."""
    name = _shown_name(dataset_instance)
    if _grant_data(grant).copied_extra_files:
        return (
            f"The extra files of dataset '{name}' copy encrypted inputs of the job that created them and can't be "
            f"decrypted. {_ENCRYPTED_USE_HINT}"
        )
    if _lacks_extra_files(grant):
        return (
            f"The extra files of dataset '{name}' were encrypted by a job of another user and can only be decrypted "
            f"in their jobs. {_ENCRYPTED_USE_HINT}"
        )
    if _extra_files_expire(grant, fallback_margin):
        return (
            f"The extra files of dataset '{name}' can't be decrypted anymore: their authorization comes from the job "
            f"that created them, and it expires too soon to start this job. {_ENCRYPTED_USE_HINT}"
        )
    return None


def _needs_grant(record: ProtectedOutput) -> bool:
    """Whether an output has files sealed to the job's compute keypair, or extra files copying encrypted inputs.

    Outputs only copying an encrypted input are used with the grant of the input's copy.
    """
    return bool(record.compute_header or record.files_compute_header or record.copied_extra_files)


def _summarize(errors: list[str], limit: int = 3) -> str:
    """Errors for job and dataset info, outputs of large collections may all fail the same way."""
    summary = " ".join(errors[:limit])
    if len(errors) > limit:
        summary += f" ({len(errors) - limit} more errors)"
    return summary


def _read_report(job_directory: str, relative_path: str, default: str) -> str | None:
    """A failure the compute host reported in a file of the job directory, ``None`` if it reported none."""
    path = os.path.join(job_directory, relative_path)
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return f.read().strip() or default


def _parse_key_expiration(value: str) -> datetime:
    """Expiration date reported by the key service, as naive UTC. Raises ``ValidationError`` without a timezone."""
    # datetime.fromisoformat() only accepts a 'Z' suffix from Python 3.11 on.
    return _KEY_EXPIRATION_DATE.validate_python(value)


def _has_header(path: str, header_sha256: str | None) -> bool:
    """Whether the file at ``path`` is a Crypt4GH file starting with the header of hash ``header_sha256``."""
    if header_sha256 is None:
        return False
    try:
        with open(path, "rb") as f:
            header = read_crypt4gh_header(f)
    except (OSError, ValueError):
        return False
    return hashlib.sha256(header).hexdigest() == header_sha256


def _has_content(dataset_instance: DatasetInstance) -> bool:
    dataset = dataset_instance.dataset
    return bool(dataset and not dataset.purged and dataset.state != Dataset.states.DEFERRED and dataset.file_size)


def _purge(dataset_instance: DatasetInstance) -> None:
    dataset_instance.state = Dataset.states.ERROR
    dataset_instance.purged = True
    dataset_instance.deleted = True
    _remove_stored_data(dataset_instance)


def _remove_stored_data(dataset_instance: DatasetInstance) -> None:
    """Remove everything stored for an output that may not be encrypted, its metadata files too."""
    dataset = dataset_instance.dataset
    assert dataset
    dataset.full_delete()
    # Purging the dataset leaves them.
    for name in dataset_instance.metadata_file_types:
        if metadata_file := dataset_instance.metadata.get(name):
            metadata_file.purge()
            # purge() only logs a file it couldn't remove, which may hold data derived from the plaintext.
            if not metadata_file.purged:
                raise RuntimeError(
                    f"Could not remove metadata file {metadata_file.id} of an output not shown encrypted"
                )


def _dataset_instances(value: Any) -> list[DatasetInstance]:
    if value is None:
        return []
    if isinstance(value, DatasetInstance):
        return [value]
    if isinstance(value, (list, tuple)):
        return [instance for item in value for instance in _dataset_instances(item)]
    if hasattr(value, "dataset_instances"):
        # Collections, collection elements and collection adapters.
        return list(value.dataset_instances)
    return []


def _existing_conversion(dataset_instance: DatasetInstance, formats: list[Any]) -> DatasetInstance | None:
    """The existing conversion of the dataset to one of ``formats``, as the tool action finds it."""
    direct_match, target_ext, converted_dataset = dataset_instance.find_conversion_destination(formats)
    if not direct_match and target_ext and converted_dataset:
        return converted_dataset
    return None


def _format_ext(format: Any) -> str:
    return format if isinstance(format, str) else format.file_ext


def _read_datasets(
    input: BaseDataToolParameter, dataset_instance: DatasetInstance
) -> list[tuple[DatasetInstance, bool]]:
    """The datasets a tool reads for an input dataset, and whether it reads them encrypted.

    Explicit conversions (``<conversion>``) are passed to the tool next to the input.
    """
    # Implicit conversions replace the input in the job parameters already.
    read = [(dataset_instance, any(is_crypt4gh_file_ext(ext) for ext in input.extensions))]
    if isinstance(input, DataToolParameter):
        for _, conversion_ext, conversion_datatypes in input.conversions:
            if converted_dataset := _existing_conversion(dataset_instance, conversion_datatypes):
                read.append((converted_dataset, is_crypt4gh_file_ext(conversion_ext)))
    return read


class GrantRecord:
    def __init__(self, key_ref: str, expires_at: datetime, grant_data: Crypt4GHGrantData):
        self.key_ref = key_ref
        # Stored as naive UTC, like every other Galaxy timestamp.
        self.expires_at = expires_at
        self.grant_data = grant_data


def validate_crypt4gh_grant(payload: Crypt4GHGrantPayload, fallback_margin: timedelta) -> GrantRecord:
    """Check the compute header returned by the user's key service, and that jobs can use its keypair.

    ``fallback_margin`` is how long before its expiration the keypair stops being usable by jobs, for
    key services that don't report it.
    """
    try:
        header = base64.b64decode(payload.crypt4gh_compute_header, validate=True)
    except ValueError:
        raise RequestParameterInvalidException("crypt4gh_compute_header is not valid base64.")
    try:
        parsed_header = read_crypt4gh_header(io.BytesIO(header))
    except ValueError as e:
        raise RequestParameterInvalidException(f"crypt4gh_compute_header is not a Crypt4GH header: {e}")
    if parsed_header != header:
        raise RequestParameterInvalidException("crypt4gh_compute_header must contain only the Crypt4GH header.")

    expires_at = payload.crypt4gh_compute_keypair_expiration_date
    min_remaining_secs = payload.crypt4gh_compute_keypair_min_remaining_secs
    current_time = now()
    if expires_at <= current_time:
        raise RequestParameterInvalidException("The compute keypair has already expired, recrypt the dataset.")
    # Key services reporting their minimum hand out a new keypair once less than it is left.
    if min_remaining_secs is None and expires_at <= current_time + fallback_margin:
        raise RequestParameterInvalidException(
            "The compute keypair expires too soon for jobs to use it. Authorize the dataset again, and contact "
            "your Galaxy administrator if this keeps happening."
        )
    if expires_at > current_time + MAX_GRANT_LIFETIME:
        raise RequestParameterInvalidException("crypt4gh_compute_keypair_expiration_date is too far in the future.")

    return GrantRecord(
        key_ref=payload.crypt4gh_compute_keypair_id,
        expires_at=expires_at,
        grant_data=Crypt4GHGrantData(
            compute_header=payload.crypt4gh_compute_header, min_remaining_secs=min_remaining_secs
        ),
    )


class ProtectedJobPolicy(JobProtectionPolicy):
    """The policy of jobs decrypting protected inputs: what they decrypt never stays in Galaxy unprotected."""

    # The job directory and the tool output may hold decrypted data.
    keeps_job_directory = False
    stores_tool_output = False
    # Their outputs are encrypted for the job's user.
    may_use_cached_job = False
    # What the tool wrote may be plaintext, outputs are only stored once encrypted.
    stores_outputs_of_failed_jobs = False

    def __init__(self, manager: "DatasetProtectionManager"):
        self.manager = manager

    def setup_failure(self, job_directory: str) -> str | None:
        return self.manager.setup_failure(job_directory)

    def purged_outputs(self, job: Job) -> set[str]:
        return self.manager.purged_outputs(job)

    def fail(self, job: Job, job_directory: str) -> str | None:
        return self.manager.fail_job(job, job_directory)

    def finish(self, job: Job, job_directory: str, purged_outputs: set[str]) -> str | None:
        return self.manager.finish_job(job, job_directory, purged_outputs)


class DatasetProtectionManager:
    def __init__(
        self, config: GalaxyAppConfiguration, sa_session: galaxy_scoped_session, walltime: timedelta | None = None
    ):
        self.sa_session = sa_session
        self.enabled = bool(config.crypt4gh_enabled)
        # Without the minimum of the key service: outputs are encrypted after the job ran, and the key service
        # must still accept the keypair then.
        self.fallback_margin = KEY_SERVICE_EXPIRY_MARGIN + JOB_TTL_MARGIN + (walltime or timedelta(0))

    def job_policy(self, job: Job) -> JobProtectionPolicy:
        """The protection policy of ``job``, from the protection scheme recorded on it while preparing it.

        Any recorded scheme gets the protected policy, even with protection disabled since.
        """
        return ProtectedJobPolicy(self) if job.protection_scheme else NO_JOB_PROTECTION

    def is_protected(self, dataset_instance: DatasetInstance) -> bool:
        return self.enabled and isinstance(dataset_instance.datatype, Crypt4GH)

    def has_protected_inputs(self, job: Job) -> bool:
        """Whether any input of the job is protected, including collection elements."""
        associations: list[Any] = [*job.input_datasets, *job.input_library_datasets]
        return any(association.dataset and self.is_protected(association.dataset) for association in associations)

    def get_grant(self, user: User, dataset: Dataset) -> DatasetProtectionGrant | None:
        stmt = select(DatasetProtectionGrant).filter_by(user_id=user.id, dataset_id=dataset.id, scheme=CRYPT4GH_SCHEME)
        return self.sa_session.scalars(stmt).one_or_none()

    def get_grants(self, user: User, dataset_ids: Collection[int], key_ref: str) -> list[DatasetProtectionGrant]:
        """The user's grants on the datasets ``dataset_ids`` with the compute keypair ``key_ref``."""
        if not dataset_ids:
            return []
        stmt = select(DatasetProtectionGrant).filter(
            DatasetProtectionGrant.user_id == user.id,
            DatasetProtectionGrant.dataset_id.in_(dataset_ids),
            DatasetProtectionGrant.scheme == CRYPT4GH_SCHEME,
            DatasetProtectionGrant.key_ref == key_ref,
        )
        return list(self.sa_session.scalars(stmt))

    def _get_or_create_grant(self, user: User, dataset: Dataset) -> DatasetProtectionGrant:
        grant = self.get_grant(user, dataset)
        if grant is None:
            grant = DatasetProtectionGrant(user=user, dataset=dataset, scheme=CRYPT4GH_SCHEME)
            self.sa_session.add(grant)
        return grant

    def get_usable_grant(self, user: User, dataset_instance: DatasetInstance) -> DatasetProtectionGrant | None:
        """Return the user's grant on this dataset if the key service still starts jobs with it."""
        dataset = dataset_instance.dataset
        if not self.is_protected(dataset_instance) or dataset is None or dataset.purged:
            return None
        grant = self.get_grant(user, dataset)
        if (
            grant is None
            or _grant_usable_until(grant, self.fallback_margin) <= now()
            or _grant_data(grant).compute_header is None
        ):
            # Without a compute header, the user still has to authorize the primary file.
            return None
        return grant

    def retire_unusable_conversion(
        self, user: User | None, dataset_instance: DatasetInstance, converted: DatasetInstance, formats: list[Any]
    ) -> bool:
        """Whether the dataset has to be converted again, because the user can't decrypt this conversion.

        Conversions are decrypted with the grants of the jobs that converted them, users can't renew
        those. Every unusable conversion of the dataset is retired then, also those of converter
        dependencies, so they are converted again with the grant of the user on the dataset.
        Users who can't decrypt the dataset either keep the conversions, which may be another user's.
        """
        if user is None or not self.is_protected(converted) or converted.state != DatasetInstance.states.OK:
            return False
        if any(is_crypt4gh_file_ext(_format_ext(format)) for format in formats):
            # Passed to the tool encrypted.
            return False
        if self.get_usable_grant(user, converted) is not None:
            return False
        if self.get_usable_grant(user, dataset_instance) is None:
            # Their job is refused anyway.
            return False
        for association in dataset_instance.implicitly_converted_datasets:
            conversion = association.dataset or association.dataset_ldda
            if (
                not association.deleted
                and conversion is not None
                and conversion.state == DatasetInstance.states.OK
                and self.is_protected(conversion)
                and self.get_usable_grant(user, conversion) is None
            ):
                association.deleted = True
        return True

    def register_user_grant(
        self, user: User, dataset_instance: DatasetInstance, payload: Crypt4GHGrantPayload
    ) -> DatasetProtectionStatus:
        """Store (or replace) the user's grant to compute on an accessible protected dataset.

        Callers are responsible for checking the user can access ``dataset_instance``.
        """
        if not self.enabled:
            raise ConfigDoesNotAllowException("Protected datasets are not enabled on this Galaxy server.")
        if not self.is_protected(dataset_instance):
            raise RequestParameterInvalidException(f"This dataset is not protected with the '{payload.scheme}' scheme.")
        dataset = dataset_instance.dataset
        if dataset is None or dataset.purged:
            raise RequestParameterInvalidException("Cannot grant access to a purged dataset.")
        record = validate_crypt4gh_grant(payload, self.fallback_margin)

        try:
            self._store_user_grant(user, dataset, record)
        except IntegrityError:
            # Authorized concurrently (e.g. from another tab), replace the grant that was just stored.
            self.sa_session.rollback()
            self._store_user_grant(user, dataset, record)
        log.info("Registered grant for user %s on dataset %s", user.id, dataset.id)
        return self.grant_status(user, dataset_instance)

    def _store_user_grant(self, user: User, dataset: Dataset, record: GrantRecord) -> None:
        grant = self._get_or_create_grant(user, dataset)
        previous = _grant_data(grant)
        grant_data = record.grant_data.model_copy()
        if previous.copied_extra_files:
            grant_data.copied_extra_files = previous.copied_extra_files
        if previous.extra_files:
            grant_data.extra_files = previous.extra_files
        if previous.metadata_files:
            grant_data.metadata_files = previous.metadata_files
        if previous.files_compute_header:
            # Not encrypted with the session key of the primary file, which copies an encrypted input: they keep
            # the compute keypair of the job until it expires. The others share the header just authorized.
            grant_data.files_compute_header = previous.files_compute_header
            grant_data.extra_files_key = _job_files_key(grant)
        grant.key_ref = record.key_ref
        grant.expires_at = record.expires_at
        _set_grant_data(grant, grant_data)
        grant.source = GRANT_SOURCE_USER
        self.sa_session.commit()

    def inputs_needing_decryption(self, tool: "Tool", param_values: dict[str, Any]) -> list[DatasetInstance]:
        """Protected datasets the tool reads as their inner datatype, so must be decrypted.

        Inputs of parameters explicitly accepting Crypt4GH formats are passed encrypted.
        """
        return self._protected_inputs(tool, param_values)[0]

    def tool_input_extensions(self, tool: "Tool", param_values: dict[str, Any]) -> dict[int, str]:
        """The extensions the tool reads the inputs it decrypts as, by dataset id, as in the protection plan.

        Empty for jobs decrypting nothing, and for jobs the input checks refuse.
        """
        try:
            to_decrypt = self.inputs_needing_decryption(tool, param_values)
        except ProtectionError:
            return {}
        return {
            dataset_instance.dataset.id: _decrypted_ext(dataset_instance)
            for dataset_instance in to_decrypt
            if dataset_instance.dataset
        }

    def _protected_inputs(
        self, tool: "Tool", param_values: dict[str, Any]
    ) -> tuple[list[DatasetInstance], list[DatasetInstance]]:
        """The protected inputs to decrypt, and those passed to the tool encrypted."""
        if not self.enabled or (tool.id or "").startswith("__"):
            # Galaxy's internal tools (metadata, export, ...) work with the encrypted data.
            return [], []
        decrypted: dict[int, DatasetInstance] = {}
        encrypted: dict[int, DatasetInstance] = {}

        def visitor(input: Any, value: Any, **kwargs: Any) -> None:
            if not isinstance(input, BaseDataToolParameter):
                return
            for input_instance in _dataset_instances(value):
                for dataset_instance, read_encrypted in _read_datasets(input, input_instance):
                    dataset = dataset_instance.dataset
                    if dataset is None or not self.is_protected(dataset_instance):
                        continue
                    if read_encrypted:
                        encrypted[dataset.id] = dataset_instance
                    else:
                        decrypted[dataset.id] = dataset_instance

        visit_input_values(tool.inputs, param_values, visitor)
        if encrypted.keys() & decrypted.keys():
            raise ProtectionError(
                "The same encrypted dataset can't be used both as an encrypted and as a decrypted input of a job."
            )
        return list(decrypted.values()), list(encrypted.values())

    def check_job_inputs(self, user: User | None, tool: "Tool", param_values: dict[str, Any]) -> None:
        """Early, user-facing version of the :meth:`authorize_job` checks, run when a job is requested.

        Inputs that are not ready yet (e.g. outputs of upstream workflow steps) are checked when the
        job is prepared.
        """
        try:
            to_decrypt = self.inputs_needing_decryption(tool, param_values)
        except ProtectionError as e:
            raise RequestParameterInvalidException(str(e))
        if not to_decrypt:
            return
        if not _can_decrypt_inputs(tool):
            raise RequestParameterInvalidException(_unsupported_tool_message(tool))
        for dataset_instance in to_decrypt:
            if dataset_instance.state != DatasetInstance.states.OK:
                continue
            grant = self.get_usable_grant(user, dataset_instance) if user else None
            if grant is None:
                raise RequestParameterInvalidException(
                    f"Dataset '{_shown_name(dataset_instance)}' is encrypted and you are not authorized to decrypt it in jobs, "
                    "or your authorization expires too soon to start this job. Authorize the dataset (key icon)."
                )
            if refusal := _grant_refusal(grant, dataset_instance, self.fallback_margin):
                raise RequestParameterInvalidException(refusal)

    def authorize_job(
        self,
        job: Job,
        tool: "Tool",
        param_values: dict[str, Any],
        get_destination: Callable[[], ProtectionDestination],
        compute_environment: "ComputeEnvironment",
    ) -> ProtectionPlan | None:
        """Check the job may decrypt its protected inputs and build its protection plan.

        Returns ``None`` for jobs without inputs to decrypt, raises :class:`ProtectionError`
        when the job must not run. Jobs decrypting their inputs are marked protected.
        """
        to_decrypt, passed_encrypted = self._protected_inputs(tool, param_values)
        if not to_decrypt:
            return None
        if not _can_decrypt_inputs(tool):
            raise ProtectionError(_unsupported_tool_message(tool))
        job_directory = os.path.dirname(compute_environment.config_directory().rstrip("/"))
        # Only jobs decrypting data depend on their destination.
        destination = get_destination()
        destination.check(outputs_in_job_directory=_outputs_in_directory(job, compute_environment, job_directory))
        assert destination.recryptor

        inputs_directory = protected_inputs_directory(job_directory)
        protected_inputs: list[ProtectedInput] = []
        grants: list[DatasetProtectionGrant] = []
        for dataset_instance in to_decrypt:
            grant = self.get_usable_grant(job.user, dataset_instance) if job.user else None
            if grant is None:
                raise ProtectionError(
                    f"You are not authorized to decrypt dataset '{_shown_name(dataset_instance)}', or your authorization "
                    "expires too soon to start this job. Authorize the dataset again (key icon) and rerun the job."
                )
            if refusal := _grant_refusal(grant, dataset_instance, self.fallback_margin):
                raise ProtectionError(refusal)
            grants.append(grant)
            protected_inputs.append(
                self._protected_input(dataset_instance, grant, compute_environment, inputs_directory)
            )

        job.protection_scheme = CRYPT4GH_SCHEME
        creates_metadata_files = any(protected_input.created_metadata_files for protected_input in protected_inputs)
        return ProtectionPlan(
            job_directory=job_directory,
            output_key_ref=max(grants, key=lambda grant: grant.expires_at).key_ref,
            recryptor=destination.recryptor,
            inputs=protected_inputs,
            datatypes_config=(
                os.path.join(compute_environment.config_directory(), DATATYPES_CONFIG_FILENAME)
                if creates_metadata_files
                else None
            ),
            encrypted_inputs=[
                compute_environment.input_path_rewrite(dataset_instance) for dataset_instance in passed_encrypted
            ],
        )

    def _protected_input(
        self,
        dataset_instance: DatasetInstance,
        grant: DatasetProtectionGrant,
        compute_environment: "ComputeEnvironment",
        inputs_directory: str,
    ) -> ProtectedInput:
        dataset = dataset_instance.dataset
        assert dataset
        staged_directory = os.path.join(inputs_directory, str(dataset.id))
        inner_ext = _decrypted_ext(dataset_instance)
        staged_extra_files_path = os.path.join(staged_directory, "plaintext_files")
        source_extra_files_path = None
        extra_files: dict[str, ProtectedFile] = {}
        grant_data = _grant_data(grant)
        # The extra files of job outputs copying an encrypted input keep the job's compute keypair.
        extra_files_key_ref = grant_data.extra_files_key.key_ref if grant_data.extra_files_key else None
        # Only ask for extra files that exist: Pulsar stages every directory it is asked about.
        if dataset_instance.extra_files_path_exists() and (files_header := _job_files_header(grant)):
            source_extra_files_path = compute_environment.input_extra_files_rewrite(dataset_instance)
            extra_files = {
                relpath: ProtectedFile(
                    source_path=os.path.join(source_extra_files_path, relpath),
                    staged_path=os.path.join(staged_extra_files_path, relpath),
                    compute_header=files_header,
                    key_ref=extra_files_key_ref,
                )
                for relpath in grant_data.extra_files
            }
        metadata_files, created_metadata_files = self._staged_metadata_files(
            dataset_instance, grant, compute_environment, os.path.join(staged_directory, "metadata_files")
        )
        return ProtectedInput(
            dataset_id=dataset.id,
            key_ref=grant.key_ref,
            primary=ProtectedFile(
                source_path=compute_environment.input_path_rewrite(dataset_instance),
                staged_path=os.path.join(staged_directory, f"plaintext.{inner_ext}"),
                compute_header=grant_data.compute_header,
            ),
            staged_extra_files_path=staged_extra_files_path,
            source_extra_files_path=source_extra_files_path,
            extra_files=extra_files,
            metadata_files=metadata_files,
            created_metadata_files=created_metadata_files,
            ext=inner_ext,
        )

    def _staged_metadata_files(
        self,
        dataset_instance: DatasetInstance,
        grant: DatasetProtectionGrant,
        compute_environment: "ComputeEnvironment",
        staged_directory: str,
    ) -> tuple[dict[str, ProtectedFile], dict[str, str]]:
        """The metadata files (e.g. BAM indexes) of a protected input to decrypt, and those to create instead.

        Stored metadata files can be decrypted by the user of the job that created them, with the header
        of the dataset they renew by authorizing it. Otherwise the job creates them from the decrypted file,
        and can only tell then which ones the datatype creates: the tool sees a path for every metadata file
        of the format.
        """
        names = dataset_instance.metadata_file_types
        key = _job_files_key(grant)
        compute_header = _job_files_header(grant)
        stored: dict[str, ProtectedFile] = {}
        if compute_header and _key_usable_until(key, self.fallback_margin) > now():
            for name in _grant_data(grant).metadata_files:
                if name in names and (metadata_file := dataset_instance.metadata.get(name)):
                    path = metadata_file.get_file_name()
                    stored[name] = ProtectedFile(
                        # Runners staging inputs (Pulsar) stage the metadata files they rewrite.
                        source_path=compute_environment.input_metadata_rewrite(dataset_instance, name, metadata_file)
                        or path,
                        staged_path=os.path.join(staged_directory, name),
                        compute_header=compute_header,
                        # Like extra files, the input's keypair unless they keep the one of their job.
                        key_ref=key.key_ref if key.key_ref != grant.key_ref else None,
                    )
        if stored:
            return stored, {}
        return {}, {name: os.path.join(staged_directory, name) for name in names}

    def setup_failure(self, job_directory: str) -> str | None:
        """Why decrypting the inputs of a protected job failed, if it did: the tool never ran."""
        return _read_report(
            job_directory, PROTECTION_SETUP_FAILURE_FILE, "Could not decrypt the protected inputs of this job."
        )

    def purged_outputs(self, job: Job) -> set[str]:
        """UUIDs of the outputs of a job that Galaxy purged, e.g. users while it ran.

        Read before importing what the compute host reports, which may purge outputs too.
        """
        return {
            str(dataset_instance.dataset.uuid)
            for dataset_instance in _job_outputs(job)
            if dataset_instance.dataset and dataset_instance.dataset.purged
        }

    def finish_job(self, job: Job, job_directory: str, purged_outputs: Collection[str] = ()) -> str | None:
        """Verify every output of a finished protected job was protected, record the grants to reuse them.

        Returns why the job must fail, if it must. Outputs that can't be shown to be encrypted are purged.
        Grants are added to the current session, to be committed together with the job's final state.
        The compute host may only report the ``purged_outputs`` (see :meth:`purged_outputs`) as purged.
        """
        errors: list[str] = []
        if cleanup_failure := _read_report(
            job_directory, CLEANUP_FAILURE_FILE, "Could not remove the decrypted data of this job."
        ):
            errors.append(cleanup_failure)

        sidecar = ProtectionSidecar.read(job_directory)
        if sidecar is None:
            sidecar = ProtectionSidecar()
            errors.append("The outputs of this job could not be verified to be encrypted.")
        errors.extend(sidecar.errors)
        expires_at: datetime | None = None
        if key_expiration := sidecar.key_expiration:
            try:
                expires_at = _parse_key_expiration(key_expiration)
            except ValidationError:
                errors.append("The key service returned an invalid expiration date for the keys of this job's outputs.")

        protected: list[tuple[DatasetInstance, ProtectedOutput]] = []
        unprotected: list[DatasetInstance] = []
        missing: list[DatasetInstance] = []
        for dataset_instance in _job_outputs(job):
            assert dataset_instance.dataset
            uuid = str(dataset_instance.dataset.uuid)
            record = sidecar.datasets.get(uuid)
            if isinstance(record, ProtectedOutput) and self._is_verified(dataset_instance, record):
                protected.append((dataset_instance, record))
            elif record and record.outcome in CONTENTLESS_OUTCOMES and not _has_content(dataset_instance):
                if record.outcome == OUTCOME_PURGED and uuid not in purged_outputs:
                    # Not written by the tool, or looked for in the wrong place: the job would end ok without it.
                    missing.append(dataset_instance)
            else:
                unprotected.append(dataset_instance)

        if missing:
            names = ", ".join(f"'{dataset_instance.name}'" for dataset_instance in missing)
            errors.append(f"Output(s) {names} were not found after the job ran.")
            for dataset_instance in missing:
                _purge(dataset_instance)

        if unprotected:
            names = ", ".join(f"'{dataset_instance.name}'" for dataset_instance in unprotected)
            errors.append(f"Output(s) {names} could not be verified to be encrypted and were purged.")
            for dataset_instance in unprotected:
                _purge(dataset_instance)
        if errors:
            return _summarize(errors)
        needing_grants = [(instance, record) for instance, record in protected if _needs_grant(record)]
        if job.user and needing_grants:
            key_ref = sidecar.key_ref
            if not (expires_at and key_ref):
                # Users couldn't decrypt the outputs in further jobs, without knowing why.
                return "The key service didn't say until when the outputs of this job can be decrypted in further jobs."
            self._record_output_grants(job, key_ref, expires_at, needing_grants)
        return None

    def fail_job(self, job: Job, job_directory: str) -> str | None:
        """Remove the data stored for the outputs of a failed protected job, unless it is shown to be encrypted.

        Failed jobs may leave plaintext behind. Their outputs stay in the history, in error state.
        Returns the errors the compute host recorded while protecting the outputs, they explain the failure.
        """
        try:
            sidecar = ProtectionSidecar.read(job_directory) or ProtectionSidecar()
        except Exception:
            log.exception("Could not read the protection results of failed job %s", job.id)
            sidecar = ProtectionSidecar()
        for dataset_instance in _job_outputs(job):
            dataset = dataset_instance.dataset
            assert dataset
            record = sidecar.datasets.get(str(dataset.uuid))
            if not dataset.purged and not (
                isinstance(record, ProtectedOutput) and self._is_verified(dataset_instance, record)
            ):
                _remove_stored_data(dataset_instance)
        return _summarize(sidecar.errors) if sidecar.errors else None

    def _is_verified(self, dataset_instance: DatasetInstance, record: ProtectedOutput) -> bool:
        try:
            return self._is_protected_as_recorded(dataset_instance, record)
        except Exception:
            log.exception("Could not verify that dataset %s is encrypted", dataset_instance.id)
            return False

    def _is_protected_as_recorded(self, dataset_instance: DatasetInstance, record: ProtectedOutput) -> bool:
        if dataset_instance.extension != record.ext or not self.is_protected(dataset_instance):
            return False
        header = dataset_instance.metadata.crypt4gh_header
        if not header or hashlib.sha256(base64.b64decode(header)).hexdigest() != record.header_sha256:
            return False
        dataset = dataset_instance.dataset
        assert dataset and dataset.object_store
        # The stored data is checked independently of the compute host, read from the object store's backend:
        # Galaxy's cached copy of data written from another host (e.g. by Pulsar to a cloud store) can be stale.
        head = dataset.object_store.get_data_head(dataset, MAX_CRYPT4GH_HEADER_SIZE)
        try:
            stored_header = read_crypt4gh_header(io.BytesIO(head))
        except ValueError:
            return False
        if hashlib.sha256(stored_header).hexdigest() != record.header_sha256:
            return False
        if record.compute_header and record.files_header_sha256 not in (None, record.header_sha256):
            # Jobs encrypt every file of an output with the session key of its primary file.
            return False
        if dataset.extra_files_path_exists() and os.path.isdir(extra_files_path := dataset.extra_files_path):
            for relpath in iter_relpaths(extra_files_path):
                path = os.path.join(extra_files_path, relpath)
                if relpath in record.copied_extra_files:
                    if not check_crypt4gh(path):
                        return False
                elif relpath not in record.extra_files or not _has_header(path, record.files_header_sha256):
                    return False
        for name in dataset_instance.metadata_file_types:
            metadata_file = dataset_instance.metadata.get(name)
            if metadata_file and (
                name not in record.metadata_files
                or not _has_header(metadata_file.get_file_name(), record.files_header_sha256)
            ):
                return False
        return True

    def _record_output_grants(
        self,
        job: Job,
        key_ref: str,
        expires_at: datetime,
        protected: list[tuple[DatasetInstance, ProtectedOutput]],
    ) -> None:
        assert job.user
        min_remaining_secs = self._input_min_remaining_secs(job, key_ref)
        for dataset_instance, record in protected:
            assert dataset_instance.dataset
            grant = self._get_or_create_grant(job.user, dataset_instance.dataset)
            grant.key_ref = key_ref
            grant.expires_at = expires_at
            grant_data = Crypt4GHGrantData(min_remaining_secs=min_remaining_secs)
            if record.extra_files:
                grant_data.extra_files = record.extra_files
            if record.metadata_files:
                grant_data.metadata_files = record.metadata_files
            if record.compute_header:
                grant_data.compute_header = record.compute_header
            elif record.files_compute_header:
                # The primary file copies an encrypted input, the user authorizes it as any other dataset
                # and the files the job encrypted keep the job's compute keypair.
                grant_data.files_compute_header = record.files_compute_header
                grant_data.extra_files_key = ExtraFilesKey(
                    key_ref=key_ref, expires_at=expires_at, min_remaining_secs=min_remaining_secs
                )
            if record.copied_extra_files:
                # Copies of encrypted inputs, their headers were never sealed to a compute key.
                grant_data.copied_extra_files = sorted(record.copied_extra_files)
            _set_grant_data(grant, grant_data)
            grant.source = f"job:{job.id}"

    def _input_min_remaining_secs(self, job: Job, key_ref: str) -> int | None:
        """The minimum of the keypair ``key_ref`` stored with the job user's grants on inputs using it.

        Kept from the user's authorization, never taken from what the compute host reports.
        """
        assert job.user
        associations: list[Any] = [*job.input_datasets, *job.input_library_datasets]
        dataset_ids = {
            association.dataset.dataset_id for association in associations if association.dataset is not None
        }
        minimums = [
            minimum
            for grant in self.get_grants(job.user, dataset_ids, key_ref)
            if (minimum := _grant_data(grant).min_remaining_secs) is not None
        ]
        # Grants of the same keypair store the same minimum, unless the administrator changed it in between.
        return max(minimums, default=None)

    def grant_status(self, user: User | None, dataset_instance: DatasetInstance) -> DatasetProtectionStatus:
        if not self.is_protected(dataset_instance):
            return DatasetProtectionStatus(protected=False)
        grant = self.get_usable_grant(user, dataset_instance) if user else None
        usable_until = None
        if grant:
            # Authorizing the dataset again doesn't renew the keypair of extra files kept from its job.
            candidates = [
                _grant_usable_until(grant, self.fallback_margin),
                _extra_files_usable_until(grant, self.fallback_margin),
            ]
            usable_until = min(c for c in candidates if c is not None)
        return DatasetProtectionStatus(
            protected=True,
            scheme=CRYPT4GH_SCHEME,
            ready=grant is not None,
            expires_at=usable_until,
        )
