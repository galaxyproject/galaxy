"""Crypt4GH implementation of protected job execution.

Decrypting an input never needs a long-lived private key on the compute host:

1. A fresh X25519 *job key* is generated in memory.
2. The compute-side recryptor service (Service B of ``crypt4gh-recryptor-service``)
   re-encrypts the dataset header from the compute keypair to the job key.
3. The re-encrypted header is spliced in front of the unchanged encrypted body and
   the file is decrypted with the job key.

Only headers ever travel to the service, never the encrypted bodies or plaintext.
"""

import base64
import filecmp
import hashlib
import io
import json
import logging
import os
import shutil
import time
from collections.abc import (
    Callable,
    Iterator,
)
from concurrent.futures import (
    ThreadPoolExecutor,
    wait,
)
from contextlib import contextmanager
from dataclasses import (
    dataclass,
    field,
)
from typing import BinaryIO

import requests
from pydantic import (
    BaseModel,
    ValidationError,
)

from galaxy.util.crypt4gh import (
    check_crypt4gh,
    iter_relpaths,
    read_crypt4gh_header,
)
from galaxy.util.requests import Session
from . import (
    protected_plan_path,
    ProtectedFile,
    ProtectedFileResult,
    ProtectionError,
    ProtectionPlan,
    RecryptorSettings,
    STATE_FILENAME,
)

log = logging.getLogger(__name__)

# The crypt4gh library logs private, shared and session keys at DEBUG level.
# Never let those reach job logs, whatever the logging configuration.
logging.getLogger("crypt4gh").setLevel(logging.WARNING)

# Inputs are decrypted within the job's slots, up to this many at once.
MAX_DECRYPT_WORKERS = 8
# Copies of decrypted inputs made for links to them, in the protected directory.
COPIES_FILENAME = "copied_inputs.json"
RETRY_BACKOFF_SECONDS = 0.5

ERROR_MESSAGES = {
    404: "The key service does not know the compute key of this dataset, authorize the dataset again.",
    # Also before the tool runs, for keypairs expiring too soon for a job to start, e.g. after queueing long.
    410: "The compute key of this dataset has expired or expires too soon, authorize the dataset again.",
    422: "The key service could not open the header of this dataset, authorize the dataset again.",
}


class RecryptorResponse(BaseModel):
    """A header the recryptor service re-encrypted, with the compute keypair it used."""

    crypt4gh_header: str
    crypt4gh_compute_keypair_id: str | None = None
    crypt4gh_compute_keypair_expiration_date: str | None = None
    # Only when re-encrypting to a job key.
    crypt4gh_compute_public_key: str | None = None


class OutputKey(BaseModel):
    """The compute keypair outputs get encrypted to, as found when staging the inputs."""

    key_ref: str
    compute_public_key: str
    compute_keypair_expiration_date: str | None = None


def format_public_key(public_key: bytes) -> str:
    encoded = base64.b64encode(public_key).decode()
    return f"-----BEGIN CRYPT4GH PUBLIC KEY-----\n{encoded}\n-----END CRYPT4GH PUBLIC KEY-----\n"


def parse_public_key(public_key: str) -> bytes:
    lines = [line.strip() for line in public_key.strip().splitlines() if line.strip()]
    if len(lines) < 3 or "CRYPT4GH PUBLIC KEY" not in lines[0]:
        raise ProtectionError("The key service returned an invalid compute public key.")
    return base64.b64decode("".join(lines[1:-1]))


def describe_error(error: BaseException, verbose: bool) -> str:
    """The error's type, and its message only when the destination asks for verbose errors.

    Messages of underlying errors can show the key service's address, and job errors are shown to users.
    """
    return f"{type(error).__name__}: {error}" if verbose else type(error).__name__


@contextmanager
def _as_protection_error(failure: str, verbose: bool) -> Iterator[None]:
    """Report unexpected errors, e.g. the generic ones of the crypt4gh library, as ``failure``.

    Their description is added, see :func:`describe_error`.
    """
    try:
        yield
    except ProtectionError:
        raise
    except Exception as e:
        raise ProtectionError(f"{failure} ({describe_error(e, verbose)}).") from e


class RecryptorClient:
    """Client for the compute-side recryptor service.

    Requests and responses carry headers, which are bearer capabilities: they are never logged.
    """

    def __init__(self, settings: RecryptorSettings):
        self.settings = settings
        # Reuses connections, every file of a job takes a request.
        self.session = Session()
        self._tls_files_checked = False

    def recrypt_header_to_job_key(self, header: str, key_ref: str, job_public_key: str) -> RecryptorResponse:
        return self._post(
            "recrypt_header_to_job_key",
            {
                "crypt4gh_header": header,
                "crypt4gh_compute_keypair_id": key_ref,
                "crypt4gh_job_public_key": job_public_key,
            },
        )

    def recrypt_header_to_user_key(self, header: str, key_ref: str) -> RecryptorResponse:
        return self._post(
            "recrypt_header_to_user_key",
            {"crypt4gh_header": header, "crypt4gh_compute_keypair_id": key_ref},
        )

    def _check_tls_files(self) -> None:
        # requests only reports these as a generic OSError. Checked on the first request, cleaning up
        # protected jobs doesn't need the key service.
        if self._tls_files_checked:
            return
        for setting, path in (
            ("crypt4gh_recryptor_ca_cert", self.settings.ca_cert),
            ("crypt4gh_recryptor_client_cert", self.settings.client_cert),
            ("crypt4gh_recryptor_client_key", self.settings.client_key),
        ):
            if path and not os.path.exists(path):
                location = f" ({path})" if self.settings.verbose_errors else ""
                raise ProtectionError(
                    f"The file configured as {setting} doesn't exist on the compute host{location}. "
                    "Contact your Galaxy administrator."
                )
        self._tls_files_checked = True

    def _post(self, route: str, payload: dict[str, str]) -> RecryptorResponse:
        self._check_tls_files()
        url = f"{self.settings.url.rstrip('/')}/{route}"
        verify: bool | str = self.settings.ca_cert or True
        cert: str | tuple[str, str] | None = self.settings.client_cert
        if self.settings.client_cert and self.settings.client_key:
            cert = (self.settings.client_cert, self.settings.client_key)
        attempts = self.settings.retries + 1
        for attempt in range(attempts):
            last_attempt = attempt == attempts - 1
            try:
                response = self.session.post(url, json=payload, timeout=self.settings.timeout, verify=verify, cert=cert)
            except requests.RequestException as e:
                if last_attempt:
                    # Users can read job errors: don't chain the request error, it shows the service's address.
                    raise ProtectionError(
                        f"Could not reach the key service ({describe_error(e, self.settings.verbose_errors)})."
                    ) from None
                log.warning("Key service request to %s failed (%s), retrying", route, type(e).__name__)
            else:
                if response.status_code == 200:
                    try:
                        return RecryptorResponse.model_validate_json(response.content)
                    except ValidationError:
                        # Errors would show the headers.
                        raise ProtectionError(f"The key service returned an invalid response (from {route}).") from None
                if response.status_code < 500 or last_attempt:
                    message = ERROR_MESSAGES.get(response.status_code, "The key service rejected the request")
                    raise ProtectionError(f"{message} (HTTP {response.status_code} from {route})")
                log.warning("Key service returned HTTP %s for %s, retrying", response.status_code, route)
            time.sleep(RETRY_BACKOFF_SECONDS * 2**attempt)
        raise AssertionError("unreachable")


class _HeaderThenBody(io.RawIOBase):
    """Read a replacement header followed by the body of an existing Crypt4GH file."""

    def __init__(self, header: bytes, body: BinaryIO):
        self._header = io.BytesIO(header)
        self._body = body

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:  # type: ignore[no-untyped-def]
        data = self._header.read(len(buffer)) or self._body.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


def _decrypt_workers() -> int:
    """Threads decrypting inputs: decryption takes the CPU and I/O allocated to the job, as the tool does."""
    try:
        slots = int(os.environ.get("GALAXY_SLOTS", "1"))
    except ValueError:
        slots = 1
    return max(1, min(slots, MAX_DECRYPT_WORKERS))


def _decrypt_staged(protected_file: ProtectedFile, response: RecryptorResponse, job_secret_key: bytes) -> None:
    """Decrypt an input next to the tool, with the header the key service recrypted for the job key."""
    from crypt4gh import lib as crypt4gh_lib

    job_header = base64.b64decode(response.crypt4gh_header)
    os.makedirs(os.path.dirname(protected_file.staged_path), exist_ok=True)
    with (
        _body_with_header(protected_file.source_path, job_header) as stream,
        open(protected_file.staged_path, "wb") as plaintext,
    ):
        crypt4gh_lib.decrypt([(0, job_secret_key, None)], stream, plaintext)


@contextmanager
def _body_with_header(path: str, header: bytes) -> Iterator[BinaryIO]:
    with open(path, "rb") as encrypted:
        read_crypt4gh_header(encrypted)
        yield io.BufferedReader(_HeaderThenBody(header, encrypted))


def _remove_unless_encrypted(path: str) -> None:
    """Remove a copy of decrypted data, unless it was encrypted since, as an output."""
    if os.path.isdir(path):
        if not all(check_crypt4gh(os.path.join(path, relpath)) for relpath in iter_relpaths(path)):
            shutil.rmtree(path)
    elif os.path.exists(path) and not check_crypt4gh(path):
        os.remove(path)


def _encrypt_body(plaintext: io.BufferedReader, encrypted: BinaryIO, session_key: bytes) -> None:
    """Write the Crypt4GH segments of ``plaintext``, as ``crypt4gh.lib.encrypt()`` does."""
    from crypt4gh import (
        CIPHER_SEGMENT_SIZE,
        SEGMENT_SIZE,
        sodium,
    )

    segment = bytearray(SEGMENT_SIZE)
    cipher_segment = bytearray(CIPHER_SEGMENT_SIZE)
    while segment_length := plaintext.readinto(segment):
        cipher_length = sodium.chacha20poly1305_encrypt(cipher_segment, segment[:segment_length], session_key)
        encrypted.write(cipher_segment[:cipher_length])
        if segment_length < SEGMENT_SIZE:
            break


@dataclass
class SessionKey:
    """A session key encrypting the files of one output, and its header for the user and the compute keypair.

    Kept in memory only: anyone holding it decrypts the output.
    """

    key: bytes = field(repr=False)
    user_header: bytes = field(repr=False)
    # Base64.
    compute_header: str = field(repr=False)


class Crypt4GHJobRuntime:
    def __init__(self, plan: ProtectionPlan, client: RecryptorClient | None = None):
        self.plan = plan
        self.client = client or RecryptorClient(plan.recryptor)
        self._output_key: OutputKey | None = None
        self._writer_secret_key = os.urandom(32)

    @property
    def output_key(self) -> OutputKey:
        if self._output_key is None:
            state_path = os.path.join(self.plan.protected_directory, STATE_FILENAME)
            if not os.path.exists(state_path):
                raise ProtectionError("The protected inputs of this job were not staged, outputs can't be protected.")
            with open(state_path) as f:
                self._output_key = OutputKey.model_validate_json(f.read())
        return self._output_key

    @property
    def key_ref(self) -> str:
        return self.output_key.key_ref

    @property
    def key_expiration(self) -> str | None:
        return self.output_key.compute_keypair_expiration_date

    def new_session_key(self) -> SessionKey:
        """A session key for the files of an output, with its header recrypted for the user by the key service."""
        from crypt4gh import header as crypt4gh_header

        compute_public_key = parse_public_key(self.output_key.compute_public_key)
        with _as_protection_error("Failed to encrypt an output of this job", self.plan.recryptor.verbose_errors):
            session_key = os.urandom(32)
            compute_header = crypt4gh_header.serialize(
                crypt4gh_header.encrypt(
                    crypt4gh_header.make_packet_data_enc(0, session_key),
                    [(0, self._writer_secret_key, compute_public_key)],
                )
            )
            encoded_compute_header = base64.b64encode(compute_header).decode()
            response = self.client.recrypt_header_to_user_key(encoded_compute_header, self.key_ref)
            user_header = base64.b64decode(response.crypt4gh_header)
            if read_crypt4gh_header(io.BytesIO(user_header)) != user_header:
                raise ProtectionError("The key service returned an invalid header.")
        return SessionKey(key=session_key, user_header=user_header, compute_header=encoded_compute_header)

    def protect_file(self, path: str, session_key: Callable[[], SessionKey] | None = None) -> ProtectedFileResult:
        """Encrypt ``path`` in place for the job's user.

        The file is encrypted with the session key ``session_key`` gives, a new one by default. Files of
        the same output share one, so the user renews all of them by authorizing the output again: its
        compute header is returned as the grant to use the file in further jobs.

        Copies of inputs passed to the tool encrypted are kept as they are: encrypting them
        again would take two decryptions to use them.
        """
        # Plaintext outputs can't be copies of encrypted inputs, don't compare them.
        if check_crypt4gh(path) and any(
            os.path.exists(source) and filecmp.cmp(path, source, shallow=False) for source in self.plan.encrypted_inputs
        ):
            with open(path, "rb") as f:
                existing_header = read_crypt4gh_header(f)
            return ProtectedFileResult(header_sha256=hashlib.sha256(existing_header).hexdigest(), compute_header=None)
        session = session_key() if session_key else self.new_session_key()
        directory, name = os.path.split(path)
        protected_path = os.path.join(directory, f".{name}.c4gh")
        try:
            with _as_protection_error("Failed to encrypt an output of this job", self.plan.recryptor.verbose_errors):
                # As crypt4gh.lib.encrypt() does, with a header recrypted for the user beforehand, so the
                # body is written once, right behind it.
                with open(path, "rb") as plaintext, open(protected_path, "wb") as protected:
                    protected.write(session.user_header)
                    _encrypt_body(plaintext, protected, session.key)
                # Replacing the file drops the plaintext.
                os.replace(protected_path, path)
        finally:
            if os.path.exists(protected_path):
                os.remove(protected_path)
        return ProtectedFileResult(
            header_sha256=hashlib.sha256(session.user_header).hexdigest(),
            compute_header=session.compute_header,
        )

    def stage_inputs(self, plan_path: str) -> None:
        """Decrypt the inputs, then move the plan at ``plan_path`` out of the tool's reach.

        The tool can read its configs directory. A compute header leaked from the plan there, with the
        encrypted file, would let whoever can reach the compute service decrypt the file until its compute
        keypair expires. The job script's own copy of the configs directory, which isn't mounted into tool
        containers, keeps the plan for reruns.
        """
        from crypt4gh import sodium

        os.umask(0o077)
        os.makedirs(self.plan.inputs_directory, exist_ok=True)
        job_secret_key = os.urandom(32)
        job_public_key = format_public_key(sodium.derive_pk(job_secret_key))
        files = self._files_to_stage()
        try:
            with _as_protection_error("Failed to decrypt a protected input", self.plan.recryptor.verbose_errors):
                # The files of a dataset share their header, recrypt each header once.
                recrypted: dict[tuple[str, str], RecryptorResponse] = {}
                for protected_file, key_ref in files:
                    if (protected_file.compute_header, key_ref) not in recrypted:
                        recrypted[(protected_file.compute_header, key_ref)] = self.client.recrypt_header_to_job_key(
                            protected_file.compute_header, key_ref, job_public_key
                        )
                responses = [recrypted[(protected_file.compute_header, key_ref)] for protected_file, key_ref in files]
                output_key = self._check_responses(files, responses)
                # Large inputs (e.g. paired reads) are decrypted concurrently, within the job's slots. Every file
                # finishes before failing, so the cleanup doesn't race with files still being written.
                with ThreadPoolExecutor(max_workers=_decrypt_workers()) as executor:
                    futures = [
                        executor.submit(_decrypt_staged, protected_file, response, job_secret_key)
                        for (protected_file, _), response in zip(files, responses)
                    ]
                    wait(futures)
                    for future in futures:
                        future.result()
                with _as_protection_error(
                    "Failed to create the metadata files of a protected input", self.plan.recryptor.verbose_errors
                ):
                    self._create_metadata_files()
                with _as_protection_error("Failed to move the protection plan", self.plan.recryptor.verbose_errors):
                    os.replace(plan_path, protected_plan_path(plan_path))
                self._write_state(output_key)
        except ProtectionError:
            self.cleanup_inputs()
            raise

    def _files_to_stage(self) -> list[tuple[ProtectedFile, str]]:
        files: list[tuple[ProtectedFile, str]] = []
        for protected_input in self.plan.inputs:
            files.append((protected_input.primary, protected_input.key_ref))
            files.extend(
                (protected_file, protected_file.key_ref or protected_input.key_ref)
                for protected_file in [*protected_input.extra_files.values(), *protected_input.metadata_files.values()]
            )
            source_extra = protected_input.source_extra_files_path
            if source_extra and os.path.isdir(source_extra):
                if any(relpath not in protected_input.extra_files for relpath in iter_relpaths(source_extra)):
                    # Every file of a protected dataset must be protected, refuse to guess.
                    raise ProtectionError("A protected input has extra files that this job can't decrypt.")
        return files

    def _create_metadata_files(self) -> None:
        """Create the metadata files (e.g. BAM indexes) of decrypted inputs stored without them."""
        to_create = [protected_input for protected_input in self.plan.inputs if protected_input.created_metadata_files]
        if not to_create:
            return
        # Set whenever an input has metadata files to create.
        assert self.plan.datatypes_config
        # Imports the model, which would take every protection command of every job seconds longer.
        from .metadata_files import (
            create_metadata_files,
            load_datatypes_registry,
        )

        registry = load_datatypes_registry(self.plan.datatypes_config)
        for protected_input in to_create:
            datatype = registry.get_datatype_by_extension(protected_input.ext)
            if datatype is None:
                continue
            directory = os.path.join(os.path.dirname(protected_input.primary.staged_path), "created_metadata_files")
            created = create_metadata_files(datatype, protected_input.primary.staged_path, directory)
            for name, path in created.items():
                staged_path = protected_input.created_metadata_files[name]
                os.makedirs(os.path.dirname(staged_path), exist_ok=True)
                os.replace(path, staged_path)
            shutil.rmtree(directory, ignore_errors=True)

    def _check_responses(self, files: list[tuple[ProtectedFile, str]], responses: list[RecryptorResponse]) -> OutputKey:
        """Check the service answered for the requested keypairs, return the keypair outputs get encrypted to."""
        output_key = None
        for (_, key_ref), response in zip(files, responses):
            if response.crypt4gh_compute_keypair_id != key_ref:
                raise ProtectionError("The key service answered with an unexpected compute key.")
            compute_public_key = response.crypt4gh_compute_public_key or ""
            parse_public_key(compute_public_key)
            if key_ref == self.plan.output_key_ref:
                output_key = OutputKey(
                    key_ref=key_ref,
                    compute_public_key=compute_public_key,
                    compute_keypair_expiration_date=response.crypt4gh_compute_keypair_expiration_date,
                )
        if output_key is None:
            raise ProtectionError("No protected input uses the compute key selected for the outputs.")
        if not output_key.compute_keypair_expiration_date:
            # Galaxy couldn't record until when the outputs can be decrypted in further jobs.
            raise ProtectionError("The key service didn't return the expiration date of the compute key.")
        return output_key

    def _write_state(self, output_key: OutputKey) -> None:
        with open(os.path.join(self.plan.protected_directory, STATE_FILENAME), "w") as f:
            f.write(output_key.model_dump_json())

    def cleanup_inputs(self) -> None:
        if os.path.exists(self.plan.inputs_directory):
            self._copy_linked_inputs()
            shutil.rmtree(self.plan.inputs_directory)

    def _copy_linked_inputs(self) -> None:
        """Replace links to decrypted inputs, e.g. outputs the tool linked to an input, by copies.

        Outputs are collected after the decrypted inputs are removed. The copies are recorded, so
        the ones that weren't encrypted as outputs are removed with the rest of the decrypted data.
        """
        inputs_directory = os.path.realpath(self.plan.inputs_directory)
        protected_directory = os.path.realpath(self.plan.protected_directory)
        copies: list[str] = []
        for root, dirnames, filenames in os.walk(self.plan.job_directory):
            if os.path.realpath(root) == protected_directory:
                dirnames.clear()
                continue
            for name in dirnames + filenames:
                path = os.path.join(root, name)
                if not os.path.islink(path):
                    continue
                target = os.path.realpath(path)
                if os.path.commonpath([target, inputs_directory]) != inputs_directory:
                    continue
                os.remove(path)
                if not os.path.exists(target):
                    # E.g. a metadata file of the format that the job didn't create: nothing to keep.
                    continue
                if os.path.isdir(target):
                    shutil.copytree(target, path)
                else:
                    shutil.copy2(target, path)
                copies.append(path)
        if copies:
            with open(os.path.join(self.plan.protected_directory, COPIES_FILENAME), "w") as f:
                json.dump(copies, f)

    def cleanup(self) -> None:
        if not os.path.exists(self.plan.protected_directory):
            return
        copies_path = os.path.join(self.plan.protected_directory, COPIES_FILENAME)
        if os.path.exists(copies_path):
            with open(copies_path) as f:
                for path in json.load(f):
                    _remove_unless_encrypted(path)
        shutil.rmtree(self.plan.protected_directory)
