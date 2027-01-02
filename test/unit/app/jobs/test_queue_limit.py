from typing import Optional
from unittest.mock import Mock

import pytest

from galaxy.jobs import (
    JobConfiguration,
    JobConfigurationLimits,
    MinimalJobWrapper,
    ResubmitConfigDict,
)
from galaxy.jobs.job_destination import JobDestination
from galaxy.model import (
    GalaxySession,
    Job,
)
from galaxy.model.unittest_utils import GalaxyDataTestApp
from galaxy.model.unittest_utils.data_app import GalaxyDataTestConfig


class MockJobConfig:
    destination_params_to_persist = JobConfiguration.destination_params_to_persist

    def __init__(self) -> None:
        self.limits = JobConfigurationLimits()
        self.destinations = {"one": [create_mock_destination()]}

    def get_destinations(self, tag):
        return [create_mock_destination()]


class GalaxyJobConfigApp(GalaxyDataTestApp):

    def __init__(self, config: Optional[GalaxyDataTestConfig] = None, **kwd):
        super().__init__(config, **kwd)
        self.job_config = MockJobConfig()


def create_mock_app():
    return GalaxyJobConfigApp()


def create_job_wrapper(app: GalaxyJobConfigApp, user_id=None, session_id=None, state="new", destination_id=None):
    if session_id and app.model.session.get(GalaxySession, session_id) is None:
        session = GalaxySession(id=session_id)
        app.model.session.add(session)
        app.model.session.commit()
    job = create_mock_job(app, user_id, session_id, state=state, destination_id=destination_id)
    job_wrapper = MinimalJobWrapper(job, app)  # type: ignore[arg-type]
    return job_wrapper


def create_mock_job(app: GalaxyJobConfigApp, user_id=None, session_id=None, state="new", destination_id=None):
    """Creates a mock job object."""
    job = Job()
    job.user_id = user_id
    job.session_id = session_id
    job.state = state
    job.destination_id = destination_id
    app.model.session.add(job)
    app.model.session.commit()
    return job


def create_mock_destination():
    """Creates a mock job destination."""
    job_destination_mock = Mock()
    job_destination_mock.id = "one"
    job_destination_mock.params = {}
    job_destination_mock.runner = "test_runner"
    job_destination_mock.tags = ["one", "two"]
    job_destination_mock.resubmit = []
    job_destination_mock.generated = False
    return job_destination_mock


def test_registered_user_limit():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    job_destination_mock = create_mock_destination()

    for _ in range(2):
        create_mock_job(app, user_id=1, state="running")

    # Test below limit
    job_wrapper.app.job_config.limits.registered_user_concurrent_jobs = 3
    result = job_wrapper.queue_with_limit(job, job_destination_mock)
    assert result is True

    # Test at limit
    other_job_wrapper = create_job_wrapper(app, user_id=1)
    result = other_job_wrapper.queue_with_limit(other_job_wrapper.get_job(), job_destination_mock)
    assert result is False


def test_anonymous_user_limit():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, session_id=1)
    job = job_wrapper.get_job()
    job_destination_mock = create_mock_destination()

    create_mock_job(app, session_id=1, state="running")

    # Test below limit
    app.job_config.limits.anonymous_user_concurrent_jobs = 2
    result = job_wrapper.queue_with_limit(job, job_destination_mock)
    assert result is True

    # Test at limit
    other_job_wrapper = create_job_wrapper(app, session_id=1)
    result = other_job_wrapper.queue_with_limit(other_job_wrapper.get_job(), job_destination_mock)
    assert result is False


def test_destination_total_limit():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    job_destination_mock = create_mock_destination()

    # Test below limit
    app.job_config.limits.destination_total_concurrent_jobs["one"] = 1
    result = job_wrapper.queue_with_limit(job, job_destination_mock)
    assert result is True

    # Test at limit
    other_job_wrapper = create_job_wrapper(app, user_id=1)
    result = other_job_wrapper.queue_with_limit(other_job_wrapper.get_job(), job_destination_mock)
    assert result is False


def test_destination_tag_limit():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    job_destination_mock = create_mock_destination()

    # Test below limit
    app.job_config.limits.destination_total_concurrent_jobs["two"] = 1
    result = job_wrapper.queue_with_limit(job, job_destination_mock)
    assert result is True

    # Test at limit
    other_job_wrapper = create_job_wrapper(app, user_id=1)
    result = other_job_wrapper.queue_with_limit(other_job_wrapper.get_job(), job_destination_mock)
    assert result is False


def set_registered_user_limit(limits):
    limits.registered_user_concurrent_jobs = 2


def set_anonymous_user_limit(limits):
    limits.anonymous_user_concurrent_jobs = 2


def set_destination_user_limit(limits):
    limits.destination_user_concurrent_jobs["one"] = 2


def set_destination_total_limit(limits):
    limits.destination_total_concurrent_jobs["one"] = 2


def set_destination_tag_limit(limits):
    limits.destination_total_concurrent_jobs["two"] = 2


@pytest.mark.parametrize(
    "set_limit,owner",
    [
        (set_registered_user_limit, {"user_id": 1}),
        (set_anonymous_user_limit, {"session_id": 1}),
        (set_destination_user_limit, {"user_id": 1}),
        (set_destination_total_limit, {"user_id": 1}),
        (set_destination_tag_limit, {"user_id": 1}),
    ],
)
def test_resubmitted_jobs_at_limit(set_limit, owner):
    app = create_mock_app()
    set_limit(app.job_config.limits)
    job_destination_mock = create_mock_destination()
    job_wrappers = [create_job_wrapper(app, state="resubmitted", destination_id="one", **owner) for _ in range(2)]

    # Resubmitted jobs already count towards the limit, they must not block each other
    for job_wrapper in job_wrappers:
        assert job_wrapper.queue_with_limit(job_wrapper.get_job(), job_destination_mock) is True

    new_job_wrapper = create_job_wrapper(app, **owner)
    assert new_job_wrapper.queue_with_limit(new_job_wrapper.get_job(), job_destination_mock) is False


def test_more_resubmitted_jobs_than_destination_user_limit():
    app = create_mock_app()
    app.job_config.limits.destination_user_concurrent_jobs["one"] = 2
    job_destination_mock = create_mock_destination()
    job_wrappers = [create_job_wrapper(app, user_id=1, state="resubmitted", destination_id="one") for _ in range(3)]

    # Resubmitted jobs are queued in order, up to the limit
    results = [
        job_wrapper.queue_with_limit(job_wrapper.get_job(), job_destination_mock) for job_wrapper in job_wrappers
    ]
    assert results == [True, True, False]

    # Once a slot frees up, the remaining resubmitted job can be queued
    finished_job = job_wrappers[0].get_job()
    finished_job.state = "ok"
    app.model.session.commit()
    last_job = job_wrappers[2].get_job()
    assert job_wrappers[2].queue_with_limit(last_job, job_destination_mock) is True


def test_queued_job_stores_resubmit_rules_of_unconfigured_destination():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    resubmit: list[ResubmitConfigDict] = [{"condition": "memory_limit_reached", "environment": "tpv_dispatcher"}]
    destination = JobDestination(id="generated", runner="condor", params={"request_memory": "8G"}, resubmit=resubmit)

    assert job_wrapper.queue_with_limit(job, destination) is True

    recovered = JobDestination(runner=job.job_runner_name, from_job=job)
    assert recovered.resubmit == resubmit
    assert recovered.params == {"request_memory": "8G"}


def test_queued_job_stores_resubmit_rules_of_generated_destination_sharing_configured_id():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    resubmit: list[ResubmitConfigDict] = [{"condition": "any_failure", "environment": "tpv_dispatcher"}]
    # A dynamic rule can build a destination whose id is also a configured one, e.g. TPV's
    # "one". Its rules are its own, not the configured destination's.
    destination = JobDestination(id="one", runner="condor", resubmit=resubmit, generated=True)

    assert job_wrapper.queue_with_limit(job, destination) is True

    recovered = JobDestination(runner=job.job_runner_name, from_job=job)
    assert recovered.resubmit == resubmit
    assert recovered.generated


def test_queued_job_stores_resubmit_rules_of_generated_destination_without_id():
    app = create_mock_app()
    job_wrapper = create_job_wrapper(app, user_id=1)
    job = job_wrapper.get_job()
    resubmit: list[ResubmitConfigDict] = [{"condition": "memory_limit_reached"}]
    destination = JobDestination(runner="condor", params={"request_memory": "8G"}, resubmit=resubmit, generated=True)

    assert job_wrapper.queue_with_limit(job, destination) is True

    recovered = JobDestination(runner=job.job_runner_name, from_job=job)
    assert recovered.id is None
    assert recovered.resubmit == resubmit
    assert recovered.params == {"request_memory": "8G"}
