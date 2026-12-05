from unittest.mock import Mock

import pytest

from galaxy.job_execution.protection import ProtectionError
from galaxy.jobs import JobWrapper
from galaxy.model import Job


def _wrapper(authorize_job):
    wrapper = Mock()
    dataset_protection = wrapper.app.dataset_protection
    dataset_protection.enabled = True
    dataset_protection.has_protected_inputs.return_value = True
    dataset_protection.authorize_job.side_effect = authorize_job
    wrapper.job_destination.id = "remote"
    return wrapper


def _authorize(wrapper):
    # Prepared without its runner describing what it provides, e.g. by the data fetch task.
    return JobWrapper._authorize_protected_job(wrapper, Job(), Mock(), protection_destination=None)


def test_jobs_passing_protected_inputs_through_encrypted_need_no_destination():
    wrapper = _wrapper(lambda job, tool, param_values, get_destination, compute_environment: None)
    assert _authorize(wrapper) is None


def test_jobs_decrypting_inputs_on_an_undescribed_destination_are_refused():
    wrapper = _wrapper(lambda job, tool, param_values, get_destination, compute_environment: get_destination())
    with pytest.raises(ProtectionError, match="destination 'remote' can't run protected jobs"):
        _authorize(wrapper)
