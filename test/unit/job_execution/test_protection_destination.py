from dataclasses import replace

import pytest

from galaxy.job_execution.protection import (
    ProtectionDestination,
    ProtectionError,
    RecryptorSettings,
)

PULSAR_PARAMS = {
    "remote_metadata": True,
    "rewrite_parameters": True,
    "crypt4gh_recryptor_url": "https://recryptor:61358",
}


def _destination(params, runs_job_script_in_container=False, metadata_in_job=True):
    # As PulsarJobRunner describes itself.
    return replace(
        ProtectionDestination.from_params(
            params,
            metadata_strategy="extended",
            metadata_in_job=metadata_in_job,
            runs_job_script_in_container=runs_job_script_in_container,
        ),
        is_pulsar=True,
    )


def test_destination_params_are_read_as_job_configurations_write_them():
    destination = _destination(
        {
            "remote_metadata": "true",
            "rewrite_parameters": "True",
            "live_tool_output_reporting": "false",
            "crypt4gh_recryptor_url": "https://recryptor:61358",
            "crypt4gh_recryptor_timeout": "10",
            "crypt4gh_recryptor_ca_cert": "/etc/ca.pem",
            "crypt4gh_recryptor_verbose_errors": "true",
        }
    )
    assert destination.rewrite_parameters
    assert not destination.live_tool_output_reporting
    assert destination.recryptor == RecryptorSettings(
        url="https://recryptor:61358", timeout=10, ca_cert="/etc/ca.pem", verbose_errors=True
    )
    destination.check(outputs_in_job_directory=True)


def test_destinations_without_compute_service_are_refused():
    destination = _destination({"remote_metadata": True, "rewrite_parameters": True})
    assert destination.recryptor is None
    with pytest.raises(ProtectionError, match="crypt4gh_recryptor_url"):
        destination.check(outputs_in_job_directory=True)


def test_destinations_running_the_job_script_in_the_tool_container_are_refused():
    destination = _destination(PULSAR_PARAMS, runs_job_script_in_container=True)
    with pytest.raises(ProtectionError, match="runs the whole job script in the tool's container"):
        destination.check(outputs_in_job_directory=True)


def test_runners_collecting_metadata_after_the_job_are_refused():
    # E.g. embed_metadata_in_job: false, Pulsar without remote_metadata, or Kubernetes: outputs would be
    # encrypted after the job.
    destination = _destination(PULSAR_PARAMS, metadata_in_job=False)
    with pytest.raises(ProtectionError, match="embed_metadata_in_job"):
        destination.check(outputs_in_job_directory=True)


def test_pulsar_destinations_with_remote_tool_evaluation_are_refused():
    destination = replace(_destination(PULSAR_PARAMS), runs_tool_right_after_remote_evaluation=True)
    with pytest.raises(ProtectionError, match="remote tool evaluation"):
        destination.check(outputs_in_job_directory=True)
