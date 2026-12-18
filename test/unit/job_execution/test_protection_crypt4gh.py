import base64
import hashlib
import io
import json
import logging
import os
import shutil
import uuid
from datetime import timedelta

import pytest

# crypt4gh is not installed on Python 3.15 yet.
pytest.importorskip("crypt4gh")

from crypt4gh import SEGMENT_SIZE

from galaxy.datatypes.data import Data
from galaxy.datatypes.metadata import (
    FileParameter,
    MetadataElement,
)
from galaxy.datatypes.registry import example_datatype_registry_for_sample
from galaxy.job_execution.compute_environment import (
    ComputeEnvironment,
    ProtectedInputsComputeEnvironment,
)
from galaxy.job_execution.protection import (
    PLAN_FILENAME,
    ProtectedFile,
    ProtectedInput,
    ProtectionError,
    ProtectionPlan,
    RecryptorSettings,
    STATE_FILENAME,
    UserTracebackFilter,
)
from galaxy.job_execution.protection.crypt4gh import (
    _decrypt_workers,
    Crypt4GHJobRuntime,
)
from galaxy.job_execution.protection.metadata_files import create_metadata_files
from galaxy.job_execution.protection.outputs import (
    output_persistence_for_job,
    OutputProtector,
    ProtectedOutput,
    SIDECAR_FILE,
)
from galaxy.job_execution.protection.stage import (
    CLEANUP_FAILURE_FILE,
    PROTECTION_SETUP_FAILURE_FILE,
    run,
)
from galaxy.model import (
    Dataset,
    MetadataFile,
    set_datatypes_registry,
)
from galaxy.model.none_like import NoneDataset
from galaxy.model.store.discover import PLAIN_OUTPUT_PERSISTENCE
from galaxy.util import galaxy_directory
from galaxy.util.bunch import Bunch
from galaxy_test.base.crypt4gh import (
    decrypt,
    encrypt,
    generate_keypair,
    MockRecryptorService,
    split_header,
)

PLAINTEXT = b"@read1\nACGT\n+\nIIII\n" * 1000
SORTED_BAM = os.path.join(galaxy_directory(), "test-data", "1.bam")
# Can't be indexed.
UNSORTED_BAM = os.path.join(galaxy_directory(), "test-data", "3unsorted.bam")
BAI_MAGIC = b"BAI\x01"


@pytest.fixture
def service():
    service = MockRecryptorService().start()
    yield service
    service.stop()


@pytest.fixture
def user():
    return generate_keypair()


def _protected_input(tmp_path, service, user, key_ref, dataset_id=1, plaintext=PLAINTEXT, extra_files=None):
    encrypted = encrypt(plaintext, user.public)
    source = tmp_path / f"dataset_{dataset_id}.dat"
    source.write_bytes(encrypted)
    staged = tmp_path / "job" / "_protected" / "inputs" / str(dataset_id) / "plaintext.fastqsanger"
    protected_extra_files = {}
    source_extra = tmp_path / f"dataset_{dataset_id}_files"
    for relpath, content in (extra_files or {}).items():
        encrypted_extra = encrypt(content, user.public)
        (source_extra / relpath).parent.mkdir(parents=True, exist_ok=True)
        (source_extra / relpath).write_bytes(encrypted_extra)
        protected_extra_files[relpath] = ProtectedFile(
            source_path=str(source_extra / relpath),
            staged_path=str(staged.parent / "plaintext_files" / relpath),
            compute_header=service.user_recrypt(encrypted_extra, user, key_ref)["crypt4gh_header"],
        )
    return ProtectedInput(
        dataset_id=dataset_id,
        key_ref=key_ref,
        primary=ProtectedFile(
            source_path=str(source),
            staged_path=str(staged),
            compute_header=service.user_recrypt(encrypted, user, key_ref)["crypt4gh_header"],
        ),
        staged_extra_files_path=str(staged.parent / "plaintext_files"),
        source_extra_files_path=str(source_extra),
        extra_files=protected_extra_files,
        ext="fastqsanger",
    )


def _write_plan(plan: ProtectionPlan) -> str:
    """Write ``plan`` where Galaxy does, in the job's configs directory."""
    configs_directory = os.path.join(plan.job_directory, "configs")
    os.makedirs(configs_directory, exist_ok=True)
    plan_path = os.path.join(configs_directory, PLAN_FILENAME)
    plan.write(plan_path)
    return plan_path


def _stage_inputs(runtime: Crypt4GHJobRuntime) -> None:
    runtime.stage_inputs(_write_plan(runtime.plan))


def _plan(tmp_path, service, key_ref, inputs, **recryptor) -> ProtectionPlan:
    (tmp_path / "job").mkdir(exist_ok=True)
    return ProtectionPlan(
        job_directory=str(tmp_path / "job"),
        output_key_ref=key_ref,
        recryptor=RecryptorSettings(url=service.url, **recryptor),
        inputs=inputs,
    )


def test_stage_inputs_decrypts_with_a_job_key(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    inputs = [
        _protected_input(tmp_path, service, user, key_ref, dataset_id=1),
        _protected_input(tmp_path, service, user, key_ref, dataset_id=2, plaintext=b"second input"),
    ]
    plan = _plan(tmp_path, service, key_ref, inputs)

    _stage_inputs(Crypt4GHJobRuntime(plan))

    assert open(inputs[0].primary.staged_path, "rb").read() == PLAINTEXT
    assert open(inputs[1].primary.staged_path, "rb").read() == b"second input"
    assert os.stat(inputs[0].primary.staged_path).st_mode & 0o077 == 0
    assert service.routes_called() == ["recrypt_header_to_job_key"] * 2
    # Only headers, never encrypted bodies, are sent to the service.
    for _, payload in service.requests:
        assert len(base64.b64decode(payload["crypt4gh_header"])) < 1024
    state = json.load(open(os.path.join(plan.protected_directory, STATE_FILENAME)))
    assert state["key_ref"] == key_ref
    assert "PUBLIC KEY" in state["compute_public_key"]


def test_stage_inputs_decrypts_extra_files(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(
        tmp_path, service, user, key_ref, extra_files={"index.html": b"<html/>", "sub/part.txt": b"part"}
    )
    _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input])))
    staged_extra = protected_input.staged_extra_files_path
    assert open(os.path.join(staged_extra, "index.html"), "rb").read() == b"<html/>"
    assert open(os.path.join(staged_extra, "sub", "part.txt"), "rb").read() == b"part"


def _staged_metadata_file(protected_input, name):
    return os.path.join(os.path.dirname(protected_input.primary.staged_path), "metadata_files", name)


def test_stage_inputs_decrypts_stored_metadata_files(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    encrypted_index = encrypt(b"index", user.public)
    (tmp_path / "metadata_1.dat").write_bytes(encrypted_index)
    protected_input.metadata_files = {
        "bam_index": ProtectedFile(
            source_path=str(tmp_path / "metadata_1.dat"),
            staged_path=_staged_metadata_file(protected_input, "bam_index"),
            compute_header=service.user_recrypt(encrypted_index, user, key_ref)["crypt4gh_header"],
        )
    }

    _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input])))

    assert open(protected_input.staged_metadata_file("bam_index"), "rb").read() == b"index"


def test_stage_inputs_creates_the_metadata_files_of_inputs_stored_without(tmp_path, service, user, registry):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref, plaintext=open(SORTED_BAM, "rb").read())
    protected_input.ext = "bam"
    names = ("bam_index", "bam_csi_index")
    protected_input.created_metadata_files = {name: _staged_metadata_file(protected_input, name) for name in names}
    plan = _plan(tmp_path, service, key_ref, [protected_input])
    plan.datatypes_config = str(tmp_path / "datatypes.xml")
    registry.to_xml_file(path=plan.datatypes_config)

    _stage_inputs(Crypt4GHJobRuntime(plan))

    staged_metadata_files = os.path.dirname(_staged_metadata_file(protected_input, "bam_index"))
    # BAMs store any index, CSI included, as bam_index.
    assert os.listdir(staged_metadata_files) == ["bam_index"]
    assert open(protected_input.staged_metadata_file("bam_index"), "rb").read(len(BAI_MAGIC)) == BAI_MAGIC


class _BaseComputeEnvironment:
    def input_metadata_rewrite(self, dataset, metadata_name, metadata_file):
        return "rewritten by the runner"

    def input_extra_files_path(self, dataset):
        return "found by the runner"


def test_protected_inputs_environment_defines_every_compute_environment_method():
    # A method with a default body it didn't define would silently skip the base environment (e.g. Pulsar's).
    methods = {name for name in dir(ComputeEnvironment) if not name.startswith("_")}
    assert methods - set(vars(ProtectedInputsComputeEnvironment)) == set()


def test_tools_read_the_decrypted_metadata_files_of_protected_inputs(tmp_path, service, user, registry):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    protected_input.created_metadata_files = {"bam_index": _staged_metadata_file(protected_input, "bam_index")}
    environment = ProtectedInputsComputeEnvironment(
        _BaseComputeEnvironment(),  # type: ignore[arg-type]
        _plan(tmp_path, service, key_ref, [protected_input]),
    )
    bam = registry.get_datatype_by_extension("bam.c4gh")
    decrypted_input = Bunch(dataset=Bunch(id=1), metadata=Bunch(spec=bam.metadata_spec))
    unset_optional_input = NoneDataset(datatypes_registry=registry, ext="bam")

    stored_file = MetadataFile()

    rewrite = environment.input_metadata_rewrite
    assert rewrite(decrypted_input, "bam_index", stored_file) == _staged_metadata_file(protected_input, "bam_index")
    # The stored file is encrypted, never pass it to the tool.
    assert rewrite(decrypted_input, "bam_csi_index", stored_file) == "None"
    assert rewrite(unset_optional_input, "bam_index", stored_file) == "rewritten by the runner"


def test_tools_find_the_decrypted_extra_files_of_protected_inputs(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    with_extra_files = _protected_input(tmp_path, service, user, key_ref, dataset_id=1, extra_files={"part.txt": b"a"})
    without_extra_files = _protected_input(tmp_path, service, user, key_ref, dataset_id=2)
    environment = ProtectedInputsComputeEnvironment(
        _BaseComputeEnvironment(),  # type: ignore[arg-type]
        _plan(tmp_path, service, key_ref, [with_extra_files, without_extra_files]),
    )

    extra_files_path = environment.input_extra_files_path
    assert extra_files_path(Bunch(dataset=Bunch(id=1))) == with_extra_files.staged_extra_files_path
    assert extra_files_path(Bunch(dataset=Bunch(id=2))) is None
    assert extra_files_path(Bunch(dataset=Bunch(id=3))) == "found by the runner"


def test_stage_inputs_recrypts_a_header_shared_by_several_files_once(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    # As the extra files a job encrypted with the output's session key.
    shutil.copy(protected_input.primary.source_path, tmp_path / "shared_body.dat")
    protected_input.extra_files["part.txt"] = ProtectedFile(
        source_path=str(tmp_path / "shared_body.dat"),
        staged_path=os.path.join(protected_input.staged_extra_files_path, "part.txt"),
        compute_header=protected_input.primary.compute_header,
    )

    _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input])))

    assert open(os.path.join(protected_input.staged_extra_files_path, "part.txt"), "rb").read() == PLAINTEXT
    assert service.routes_called() == ["recrypt_header_to_job_key"]


def test_extra_files_can_use_another_compute_key(tmp_path, service, user):
    # A renewed grant: the primary file was authorized again, extra files keep the key of the job that wrote them.
    job_key_ref = service.get_compute_key_info(user.public, expires_in=timedelta(days=3))
    protected_input = _protected_input(tmp_path, service, user, job_key_ref, extra_files={"part.txt": b"part"})
    renewed_key_ref = service.get_compute_key_info(user.public)
    encrypted = open(protected_input.primary.source_path, "rb").read()
    protected_input.primary.compute_header = service.user_recrypt(encrypted, user, renewed_key_ref)["crypt4gh_header"]
    protected_input.key_ref = renewed_key_ref
    protected_input.extra_files["part.txt"].key_ref = job_key_ref

    _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, renewed_key_ref, [protected_input])))

    assert open(protected_input.primary.staged_path, "rb").read() == PLAINTEXT
    assert open(os.path.join(protected_input.staged_extra_files_path, "part.txt"), "rb").read() == b"part"
    used_keys = sorted(payload["crypt4gh_compute_keypair_id"] for _, payload in service.requests)
    assert used_keys == sorted([renewed_key_ref, job_key_ref])


def test_missing_tls_files_are_reported_by_setting(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(
        tmp_path,
        service,
        key_ref,
        [_protected_input(tmp_path, service, user, key_ref)],
        ca_cert=str(tmp_path / "missing-ca.pem"),
    )
    with pytest.raises(ProtectionError, match="crypt4gh_recryptor_ca_cert doesn't exist on the compute host"):
        _stage_inputs(Crypt4GHJobRuntime(plan))
    assert service.requests == []


def test_stage_command_errors_dont_reveal_the_service_address(tmp_path, service, user, capsys):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)], retries=0)
    # Nothing listens there.
    plan.recryptor.url = "https://127.0.0.1:9"
    plan_path = _write_plan(plan)

    assert run("stage-in", plan_path) == 1

    stderr = capsys.readouterr().err
    assert "Could not reach the key service" in stderr
    assert "127.0.0.1" not in stderr
    assert "Traceback" not in stderr


def test_unexpected_stage_errors_dont_reveal_their_message(tmp_path, service, user, capsys, monkeypatch):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    plan_path = _write_plan(plan)

    # Not in the source line the traceback shows.
    data = "decrypted content"

    def fail(self, plan_path):
        raise OSError(data)

    monkeypatch.setattr(Crypt4GHJobRuntime, "stage_inputs", fail)

    assert run("stage-in", plan_path) == 1

    # The traceback locates the bug, without the message.
    stderr = capsys.readouterr().err
    assert "Unexpected error (OSError)" in stderr
    assert ", in fail" in stderr
    assert data not in stderr


def test_verbose_errors_show_the_cause(tmp_path, service, user, capsys):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(
        tmp_path,
        service,
        key_ref,
        [_protected_input(tmp_path, service, user, key_ref)],
        retries=0,
        verbose_errors=True,
    )
    plan.recryptor.url = "https://127.0.0.1:9"
    plan_path = _write_plan(plan)

    assert run("stage-in", plan_path) == 1

    # For administrators setting up a destination: the cause, including the service's address.
    stderr = capsys.readouterr().err
    assert "Could not reach the key service (ConnectionError: " in stderr
    assert "127.0.0.1" in stderr


DECRYPTED_DATA = "decrypted content"


def _logged_protection_failure(verbose_errors: bool) -> str:
    """What a log handler of a protected job's metadata step shows of an error caused by decrypted data."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(UserTracebackFilter(verbose_errors))
    logger = logging.getLogger("test_protected_job_logs")
    logger.addHandler(handler)
    try:
        try:
            raise ProtectionError("Failed to encrypt an output of this job") from OSError(DECRYPTED_DATA)
        except ProtectionError:
            logger.exception("Could not protect %s", "output1")
    finally:
        logger.removeHandler(handler)
    return stream.getvalue()


def test_logged_errors_of_protected_jobs_dont_reveal_their_cause():
    logged = _logged_protection_failure(verbose_errors=False)

    lines = logged.splitlines()
    assert (lines[0], lines[-1]) == ("Could not protect output1", "Failed to encrypt an output of this job")
    # The traceback locates the error, without the message of what caused it.
    assert ", in _logged_protection_failure" in logged
    assert DECRYPTED_DATA not in logged


def test_verbose_errors_log_the_cause():
    assert f"OSError: {DECRYPTED_DATA}" in _logged_protection_failure(verbose_errors=True)


def test_unlisted_extra_files_are_refused(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref, extra_files={"listed": b"a"})
    with open(os.path.join(protected_input.source_extra_files_path or "", "unlisted"), "wb") as f:
        f.write(b"cannot be decrypted")
    runtime = Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input]))
    with pytest.raises(ProtectionError, match="extra files"):
        _stage_inputs(runtime)
    assert service.requests == []


@pytest.mark.parametrize(
    "setup,message",
    [
        ("unknown_key", "does not know the compute key"),
        ("expired_key", "has expired"),
        ("other_users_header", "could not open the header"),
        ("server_error", "HTTP 500"),
        ("no_expiration", "expiration date"),
        ("no_header", "invalid response"),
    ],
)
def test_stage_inputs_failures_leave_no_plaintext(tmp_path, service, user, setup, message):
    key_ref = service.get_compute_key_info(user.public)
    good_input = _protected_input(tmp_path, service, user, key_ref, dataset_id=1)
    bad_input = _protected_input(tmp_path, service, user, key_ref, dataset_id=2)
    plan_key_ref = key_ref
    if setup == "unknown_key":
        bad_input.key_ref = "cnk:unknown"
    elif setup == "expired_key":
        service.keypairs[key_ref].expires_at -= timedelta(days=6, hours=12)
    elif setup == "other_users_header":
        # A header sealed to another compute key can't be opened with this one.
        other_key_ref = service.get_compute_key_info(generate_keypair().public)
        other = _protected_input(tmp_path, service, user, other_key_ref, dataset_id=3)
        bad_input.primary.compute_header = other.primary.compute_header
    elif setup == "no_expiration":
        service.omitted_fields.add("crypt4gh_compute_keypair_expiration_date")
    elif setup == "no_header":
        service.omitted_fields.add("crypt4gh_header")
    else:
        service.failures["recrypt_header_to_job_key"] = [500] * 10
    plan = _plan(tmp_path, service, plan_key_ref, [good_input, bad_input], retries=1)

    with pytest.raises(ProtectionError, match=message):
        _stage_inputs(Crypt4GHJobRuntime(plan))
    assert not os.path.exists(os.path.join(plan.protected_directory, "inputs"))


def test_inputs_can_use_different_compute_keys(tmp_path, service, user):
    # Compute keypairs rotate, datasets authorized a week apart use different ones.
    old_key_ref = service.get_compute_key_info(user.public, expires_in=timedelta(days=2))
    new_key_ref = service.get_compute_key_info(user.public)
    inputs = [
        _protected_input(tmp_path, service, user, old_key_ref, dataset_id=1),
        _protected_input(tmp_path, service, user, new_key_ref, dataset_id=2, plaintext=b"newer"),
    ]
    plan = _plan(tmp_path, service, new_key_ref, inputs)
    _stage_inputs(Crypt4GHJobRuntime(plan))
    assert open(inputs[1].primary.staged_path, "rb").read() == b"newer"
    state = json.load(open(os.path.join(plan.protected_directory, STATE_FILENAME)))
    assert state["key_ref"] == new_key_ref
    assert state["compute_public_key"] == service.keypairs[new_key_ref].keypair.public_pem


def test_transient_errors_are_retried(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    service.failures["recrypt_header_to_job_key"] = [503, 502]
    _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input], retries=2)))
    assert open(protected_input.primary.staged_path, "rb").read() == PLAINTEXT
    assert len(service.requests) == 3


def test_key_material_is_never_logged(tmp_path, service, user, caplog):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    with caplog.at_level(logging.DEBUG):
        logging.getLogger().setLevel(logging.DEBUG)
        _stage_inputs(Crypt4GHJobRuntime(_plan(tmp_path, service, key_ref, [protected_input])))
    assert not [record for record in caplog.records if record.name.startswith("crypt4gh")]
    assert protected_input.primary.compute_header not in caplog.text


def test_stage_command_reports_failures(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    protected_input.key_ref = "cnk:unknown"
    plan = _plan(tmp_path, service, key_ref, [protected_input])
    plan_path = _write_plan(plan)
    assert os.stat(plan_path).st_mode & 0o777 == 0o600

    assert run("stage-in", plan_path) == 1
    with open(os.path.join(plan.job_directory, PROTECTION_SETUP_FAILURE_FILE)) as f:
        assert f.read().startswith("Could not decrypt the protected inputs of this job")


def test_stage_command_reports_missing_plan(tmp_path):
    job_directory = tmp_path / "job"
    (job_directory / "configs").mkdir(parents=True)

    assert run("stage-in", str(job_directory / "configs" / "protection_plan.json")) == 1

    with open(job_directory / PROTECTION_SETUP_FAILURE_FILE) as f:
        assert f.read().startswith("Could not decrypt the protected inputs of this job")
    # Setup failures of protected jobs are only reported to finish(), not as remote_tool_eval.py failures.
    assert not (job_directory / "metadata" / "outputs_populated" / "traceback.txt").exists()


def test_stage_in_moves_the_plan_out_of_reach_of_the_tool(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    plan_path = _write_plan(plan)

    assert run("stage-in", plan_path) == 0

    # The tool can read the configs directory, not the protected one.
    assert not os.path.exists(plan_path)
    staged_path = os.path.join(plan.protected_directory, PLAN_FILENAME)
    assert ProtectionPlan.read(staged_path) == plan
    assert os.stat(staged_path).st_mode & 0o777 == 0o600


def test_stage_in_keeps_the_plan_in_place_when_it_fails(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    protected_input = _protected_input(tmp_path, service, user, key_ref)
    protected_input.key_ref = "cnk:unknown"
    plan = _plan(tmp_path, service, key_ref, [protected_input])
    plan_path = _write_plan(plan)

    assert run("stage-in", plan_path) == 1

    assert ProtectionPlan.read(plan_path) == plan
    # The tool doesn't run, the cleanup still finds the plan.
    assert run("cleanup", plan_path) == 0
    assert not os.path.exists(plan.protected_directory)


def test_cleanup_removes_plaintext(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    plan_path = _write_plan(plan)

    assert run("stage-in", plan_path) == 0
    assert run("cleanup-inputs", plan_path) == 0
    assert not os.path.exists(os.path.join(plan.protected_directory, "inputs"))
    assert os.path.exists(os.path.join(plan.protected_directory, STATE_FILENAME))
    assert run("cleanup", plan_path) == 0
    assert not os.path.exists(plan.protected_directory)
    assert not os.path.exists(os.path.join(plan.job_directory, CLEANUP_FAILURE_FILE))


def test_cleanup_keeps_outputs_linked_to_inputs(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    plan_path = _write_plan(plan)
    assert run("stage-in", plan_path) == 0
    staged_path = plan.inputs[0].primary.staged_path
    outputs = tmp_path / "job" / "outputs"
    outputs.mkdir()
    (outputs / "linked.dat").symlink_to(staged_path)
    (outputs / "linked_files").symlink_to(os.path.dirname(staged_path))
    (outputs / "unrelated.dat").symlink_to(plan_path)

    assert run("cleanup-inputs", plan_path) == 0

    assert not os.path.exists(os.path.join(plan.protected_directory, "inputs"))
    assert not (outputs / "linked.dat").is_symlink()
    assert (outputs / "linked.dat").read_bytes() == PLAINTEXT
    assert not (outputs / "linked_files").is_symlink()
    assert (outputs / "linked_files" / os.path.basename(staged_path)).exists()
    assert (outputs / "unrelated.dat").is_symlink()

    # The copy collected as an output is encrypted by then, the other one isn't.
    (outputs / "linked.dat").write_bytes(encrypt(PLAINTEXT, user.public))
    assert run("cleanup", plan_path) == 0
    assert decrypt((outputs / "linked.dat").read_bytes(), user.secret) == PLAINTEXT
    assert not (outputs / "linked_files").exists()
    assert (outputs / "unrelated.dat").is_symlink()


def test_cleanup_removes_links_to_metadata_files_the_job_did_not_create(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    plan_path = _write_plan(plan)
    assert run("stage-in", plan_path) == 0
    working = tmp_path / "job" / "working"
    working.mkdir()
    # Tools get a path for every metadata file of the format, the datatype may not create all of them.
    (working / "input.bam.csi").symlink_to(os.path.join(os.path.dirname(plan.inputs[0].primary.staged_path), "missing"))

    assert run("cleanup-inputs", plan_path) == 0

    assert not os.path.lexists(working / "input.bam.csi")
    assert not os.path.exists(os.path.join(plan.job_directory, CLEANUP_FAILURE_FILE))


def _staged_runtime(tmp_path, service, user):
    key_ref = service.get_compute_key_info(user.public)
    plan = _plan(tmp_path, service, key_ref, [_protected_input(tmp_path, service, user, key_ref)])
    runtime = Crypt4GHJobRuntime(plan)
    _stage_inputs(runtime)
    service.requests.clear()
    return runtime, key_ref


def test_protect_file_keeps_copies_of_encrypted_inputs(tmp_path, service, user):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    passed_input = tmp_path / "passed_input.dat"
    encrypted = encrypt(b"passed through", user.public)
    passed_input.write_bytes(encrypted)
    runtime.plan.encrypted_inputs = [str(passed_input)]
    output = tmp_path / "job" / "outputs" / "dataset.dat"
    output.parent.mkdir()
    output.write_bytes(encrypted)

    result = runtime.protect_file(str(output))

    assert output.read_bytes() == encrypted
    header, _ = split_header(encrypted)
    assert result.header_sha256 == hashlib.sha256(header).hexdigest()
    assert result.compute_header is None
    assert service.requests == []


def test_protect_file_encrypts_other_files_looking_encrypted(tmp_path, service, user):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    passed_input = tmp_path / "passed_input.dat"
    encrypted = encrypt(b"passed through", user.public)
    passed_input.write_bytes(encrypted)
    runtime.plan.encrypted_inputs = [str(passed_input)]
    output = tmp_path / "job" / "outputs" / "dataset.dat"
    output.parent.mkdir()
    # An encrypted input with plaintext appended by the tool.
    output.write_bytes(encrypted + b"plaintext")

    result = runtime.protect_file(str(output))

    assert decrypt(output.read_bytes(), user.secret) == encrypted + b"plaintext"
    assert result.compute_header


def test_protect_file_encrypts_for_the_user(tmp_path, service, user):
    runtime, key_ref = _staged_runtime(tmp_path, service, user)
    output = tmp_path / "job" / "outputs" / "dataset.dat"
    output.parent.mkdir()
    output.write_bytes(b"result computed from decrypted data")

    result = runtime.protect_file(str(output))

    encrypted = output.read_bytes()
    assert decrypt(encrypted, user.secret) == b"result computed from decrypted data"
    header, _ = split_header(encrypted)
    assert hashlib.sha256(header).hexdigest() == result.header_sha256
    assert service.routes_called() == ["recrypt_header_to_user_key"]
    # The compute header lets the user's further jobs decrypt the output again.
    compute_header = base64.b64decode(result.compute_header)
    compute = service.keypairs[key_ref].keypair
    assert decrypt(compute_header + encrypted[len(header) :], compute.secret) == b"result computed from decrypted data"
    assert sorted(os.listdir(output.parent)) == ["dataset.dat"]


@pytest.mark.parametrize("size", [0, SEGMENT_SIZE, 2 * SEGMENT_SIZE + 5])
def test_protect_file_encrypts_across_segments(tmp_path, service, user, size):
    runtime, key_ref = _staged_runtime(tmp_path, service, user)
    output = tmp_path / "job" / "outputs" / "dataset.dat"
    output.parent.mkdir()
    plaintext = os.urandom(size)
    output.write_bytes(plaintext)

    result = runtime.protect_file(str(output))

    encrypted = output.read_bytes()
    assert decrypt(encrypted, user.secret) == plaintext
    header, _ = split_header(encrypted)
    compute = service.keypairs[key_ref].keypair
    assert decrypt(base64.b64decode(result.compute_header) + encrypted[len(header) :], compute.secret) == plaintext


def test_protect_file_failure_raises(tmp_path, service, user):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    service.failures["recrypt_header_to_user_key"] = [422]
    output = tmp_path / "out.dat"
    output.write_bytes(b"plaintext")
    with pytest.raises(ProtectionError, match="could not open the header"):
        runtime.protect_file(str(output))
    assert not {".out.dat.c4gh", ".out.dat.c4gh-body"} & set(os.listdir(tmp_path))


class _FakeDatasetInstance:
    def __init__(self, extension):
        self.extension = extension
        self.name = "output"
        self.dataset = Bunch(uuid=uuid.uuid4(), purged=False)


@pytest.fixture(scope="module")
def sample_registry():
    return example_datatype_registry_for_sample(crypt4gh_enabled=True)


@pytest.fixture
def registry(sample_registry):
    # Datatypes create their metadata files on dataset instances, which find their datatype there. Stage-in
    # loads another registry.
    set_datatypes_registry(sample_registry)
    return sample_registry


def test_jobs_without_protection_plan_persist_outputs_as_written(tmp_path, registry):
    assert output_persistence_for_job({}, registry) is PLAIN_OUTPUT_PERSISTENCE
    # A protected job whose plan went missing must not store its outputs as written.
    with pytest.raises(ProtectionError, match="protection plan of this job is missing"):
        output_persistence_for_job({"protection_plan": str(tmp_path / "missing.json")}, registry)


@pytest.mark.parametrize(
    "extension,content,expected",
    [
        ("txt", b"text\n", "txt.c4gh"),
        ("fastqsanger.c4gh", b"@r\nA\n+\nI\n", "fastqsanger.c4gh"),
        ("auto", b"@r\nACGT\n+\nIIII\n", "fastqsanger.c4gh"),
        ("not_a_datatype", b"x", "c4gh"),
    ],
)
def test_output_protector_wraps_extensions(tmp_path, service, user, registry, extension, content, expected):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    path.write_bytes(content)
    dataset_instance = _FakeDatasetInstance(extension)
    protector.protect(dataset_instance, str(path))  # type: ignore[arg-type]
    assert dataset_instance.extension == expected
    assert protector.protected_ext(dataset_instance) == expected  # type: ignore[arg-type]


def test_output_protector_protects_extra_files_and_reports_gaps(tmp_path, service, user, registry):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    path.write_bytes(b"<html/>")
    extra_files = tmp_path / "out_files"
    (extra_files / "sub").mkdir(parents=True)
    (extra_files / "sub" / "part.txt").write_bytes(b"part")
    protected = _FakeDatasetInstance("html")
    protector.protect(protected, str(path), str(extra_files))  # type: ignore[arg-type]
    assert decrypt((extra_files / "sub" / "part.txt").read_bytes(), user.secret) == b"part"

    bypassed = _FakeDatasetInstance("txt")
    assert not protector.finish([protected, bypassed], str(tmp_path))  # type: ignore[list-item]
    sidecar = json.load(open(tmp_path / SIDECAR_FILE))
    assert sidecar["datasets"][str(protected.dataset.uuid)]["extra_files"] == ["sub/part.txt"]
    assert sidecar["datasets"][str(bypassed.dataset.uuid)] == {"outcome": "failed"}
    assert sidecar["errors"] == ["Output 'output' was not protected."]
    assert os.stat(tmp_path / SIDECAR_FILE).st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "bam,metadata_files",
    [(SORTED_BAM, {"bam_index": BAI_MAGIC}), (UNSORTED_BAM, {})],
    ids=["indexable", "not_indexable"],
)
def test_output_protector_encrypts_the_metadata_files_of_outputs(
    tmp_path, service, user, registry, bam, metadata_files
):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    shutil.copy(bam, path)
    output = _FakeDatasetInstance("bam")

    protector.protect(output, str(path))  # type: ignore[arg-type]

    assert output.extension == "bam.c4gh"
    output_uuid = str(output.dataset.uuid)
    assert protector.records[output_uuid].metadata_files == list(metadata_files)  # type: ignore[union-attr]
    decrypted_prefixes = {
        name: decrypt(open(metadata_file, "rb").read(), user.secret)[: len(BAI_MAGIC)]
        for name, metadata_file in protector.metadata_file_paths[output_uuid].items()
    }
    assert decrypted_prefixes == metadata_files


def _decrypt_body_with(compute_header: str, encrypted: bytes, compute_secret: bytes) -> bytes:
    header, _ = split_header(encrypted)
    return decrypt(base64.b64decode(compute_header) + encrypted[len(header) :], compute_secret)


def test_output_protector_encrypts_the_files_of_an_output_with_one_session_key(tmp_path, service, user, registry):
    runtime, key_ref = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    shutil.copy(SORTED_BAM, path)
    extra_files = tmp_path / "out_files"
    extra_files.mkdir()
    (extra_files / "part.txt").write_bytes(b"part")
    output = _FakeDatasetInstance("bam")

    protector.protect(output, str(path), str(extra_files))  # type: ignore[arg-type]

    record = protector.records[str(output.dataset.uuid)]
    assert isinstance(record, ProtectedOutput)
    index = protector.metadata_file_paths[str(output.dataset.uuid)]["bam_index"]
    files = [path, extra_files / "part.txt", index]
    # One header, so authorizing the output again renews all of its files.
    assert {split_header(open(f, "rb").read())[0] for f in files} == {split_header(path.read_bytes())[0]}
    assert record.files_header_sha256 == record.header_sha256
    assert record.files_compute_header == record.compute_header
    assert record.compute_header
    compute_secret = service.keypairs[key_ref].keypair.secret
    assert _decrypt_body_with(record.compute_header, (extra_files / "part.txt").read_bytes(), compute_secret) == b"part"
    assert service.routes_called() == ["recrypt_header_to_user_key"]


def test_output_protector_encrypts_extra_files_protected_later_with_the_session_key_of_their_output(
    tmp_path, service, user, registry
):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    path.write_bytes(b"<html/>")
    output = _FakeDatasetInstance("html")
    # Discovered outputs are protected before their extra files are located.
    protector.protect(output, str(path))  # type: ignore[arg-type]
    extra_files = tmp_path / "out_files"
    extra_files.mkdir()
    (extra_files / "part.txt").write_bytes(b"part")

    protector.protect_extra_files(output, str(extra_files))  # type: ignore[arg-type]

    assert split_header((extra_files / "part.txt").read_bytes())[0] == split_header(path.read_bytes())[0]
    assert protector.records[str(output.dataset.uuid)].extra_files == ["part.txt"]  # type: ignore[union-attr]
    assert service.routes_called() == ["recrypt_header_to_user_key"]


def test_output_protector_gives_new_extra_files_of_an_output_copying_an_encrypted_input_their_own_header(
    tmp_path, service, user, registry
):
    runtime, key_ref = _staged_runtime(tmp_path, service, user)
    passed_input = tmp_path / "passed_input.dat"
    encrypted = encrypt(b"passed through", user.public)
    passed_input.write_bytes(encrypted)
    runtime.plan.encrypted_inputs = [str(passed_input)]
    protector = OutputProtector(runtime, registry)
    path = tmp_path / "out.dat"
    path.write_bytes(encrypted)
    extra_files = tmp_path / "out_files"
    extra_files.mkdir()
    (extra_files / "copy.dat").write_bytes(encrypted)
    (extra_files / "part.txt").write_bytes(b"part")
    output = _FakeDatasetInstance("txt.c4gh")

    protector.protect(output, str(path), str(extra_files))  # type: ignore[arg-type]

    record = protector.records[str(output.dataset.uuid)]
    assert isinstance(record, ProtectedOutput)
    assert record.compute_header is None
    assert record.extra_files == ["part.txt"]
    assert record.copied_extra_files == ["copy.dat"]
    part = (extra_files / "part.txt").read_bytes()
    assert record.files_header_sha256 == hashlib.sha256(split_header(part)[0]).hexdigest()
    assert record.files_compute_header
    compute_secret = service.keypairs[key_ref].keypair.secret
    assert _decrypt_body_with(record.files_compute_header, part, compute_secret) == b"part"


def test_creating_metadata_files_keeps_files_derived_from_the_plaintext_in_their_directory(tmp_path, registry):
    data_directory = tmp_path / "outputs"
    data_directory.mkdir()
    # Not compressed: pysam writes a compressed copy next to the data it indexes.
    plaintext = data_directory / "out.dat"
    plaintext.write_text(
        "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\nchr1\t1\t.\tA\tC\t.\t.\t.\n"
    )
    metadata_directory = tmp_path / "metadata_files"

    files = create_metadata_files(
        registry.get_datatype_by_extension("vcf_bgzip"), str(plaintext), str(metadata_directory)
    )

    assert list(files) == ["tabix_index"]
    assert os.listdir(data_directory) == ["out.dat"]
    assert os.listdir(metadata_directory) == [os.path.basename(files["tabix_index"])]


class _LegacyIndexed(Data):
    """Like Tool Shed datatypes not passing ``metadata_tmp_files_dir`` on: creates its index where ``new_file`` says."""

    file_ext = "legacy_indexed"
    MetadataElement(name="legacy_index", param=FileParameter, readonly=True, visible=False, optional=True)

    def set_meta(self, dataset, overwrite=True, **kwd):
        index_file = dataset.metadata.spec["legacy_index"].param.new_file(dataset=dataset)
        with open(index_file.get_file_name(), "w") as f:
            f.write("index derived from the plaintext")
        dataset.metadata.legacy_index = index_file


class _UnusableObjectStore:
    def __getattr__(self, name):
        raise AssertionError(f"Plaintext metadata files must not reach the object store ({name}).")


def test_creating_metadata_files_keeps_datatypes_ignoring_the_temp_directory_out_of_the_object_store(
    tmp_path, registry, monkeypatch
):
    datatype = _LegacyIndexed()
    monkeypatch.setitem(registry.datatypes_by_extension, datatype.file_ext, datatype)
    # As in the metadata step of jobs with extended metadata.
    monkeypatch.setattr(Dataset, "object_store", _UnusableObjectStore())
    plaintext = tmp_path / "out.dat"
    plaintext.write_text("plaintext")
    metadata_directory = tmp_path / "metadata_files"

    files = create_metadata_files(datatype, str(plaintext), str(metadata_directory))

    assert list(files) == ["legacy_index"]
    assert os.listdir(metadata_directory) == [os.path.basename(files["legacy_index"])]


class _Chatty(_LegacyIndexed):
    """Prints what it reads, as C libraries indexing data may do, bypassing Python's streams."""

    file_ext = "chatty"

    def set_meta(self, dataset, overwrite=True, **kwd):
        with open(dataset.get_file_name(), "rb") as f:
            plaintext = f.read()
        os.write(1, plaintext)
        os.write(2, plaintext)
        super().set_meta(dataset, overwrite=overwrite, **kwd)


def test_creating_metadata_files_keeps_what_datatypes_print_out_of_the_job_output(
    tmp_path, registry, monkeypatch, capfd
):
    datatype = _Chatty()
    monkeypatch.setitem(registry.datatypes_by_extension, datatype.file_ext, datatype)
    plaintext = tmp_path / "out.dat"
    plaintext.write_text("decrypted read")

    files = create_metadata_files(datatype, str(plaintext), str(tmp_path / "metadata_files"))

    assert list(files) == ["legacy_index"]
    assert capfd.readouterr() == ("", "")


def test_output_protector_discards_plaintext_on_failure(tmp_path, service, user, registry):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    service.failures["recrypt_header_to_user_key"] = [422]
    path = tmp_path / "out.dat"
    path.write_bytes(b"plaintext")
    with pytest.raises(ProtectionError):
        protector.protect(_FakeDatasetInstance("txt"), str(path))  # type: ignore[arg-type]
    assert not path.exists()
    assert protector.errors


def test_output_protector_protects_several_outputs(tmp_path, service, user, registry):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    outputs = []
    for i in range(20):
        path = tmp_path / f"out{i}.dat"
        path.write_bytes(b"plaintext %d" % i)
        outputs.append((_FakeDatasetInstance("txt"), str(path), None, False))

    protector.protect_all(outputs)  # type: ignore[arg-type]

    for i, (dataset_instance, path, _, _) in enumerate(outputs):
        assert dataset_instance.extension == "txt.c4gh"
        with open(path, "rb") as f:
            assert decrypt(f.read(), user.secret) == b"plaintext %d" % i
    assert len(protector.records) == 20


def test_output_protector_discards_the_outputs_left_after_a_failure(tmp_path, service, user, registry):
    runtime, _ = _staged_runtime(tmp_path, service, user)
    protector = OutputProtector(runtime, registry)
    service.failures["recrypt_header_to_user_key"] = [422] * 20
    outputs = []
    for i in range(20):
        path = tmp_path / f"out{i}.dat"
        path.write_bytes(b"plaintext")
        outputs.append((_FakeDatasetInstance("txt"), str(path), None, False))

    with pytest.raises(ProtectionError):
        protector.protect_all(outputs)  # type: ignore[arg-type]

    assert protector.errors
    for dataset_instance, path, _, _ in outputs:
        record = protector.records.get(str(dataset_instance.dataset.uuid))
        # Failed outputs are removed, and so are outputs not attempted after the failure: they have no record,
        # Galaxy purges them.
        assert record is None or record.outcome == "failed"
        assert not os.path.exists(path)


@pytest.mark.parametrize("slots,workers", [(None, 1), ("4", 4), ("64", 8), ("not a number", 1)])
def test_inputs_are_decrypted_within_the_job_slots(monkeypatch, slots, workers):
    if slots is None:
        monkeypatch.delenv("GALAXY_SLOTS", raising=False)
    else:
        monkeypatch.setenv("GALAXY_SLOTS", slots)
    assert _decrypt_workers() == workers
