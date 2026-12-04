import pytest

from galaxy.managers.interactivetool import (
    _proxy_state_for,
    InteractiveToolManager,
)
from galaxy.model import (
    InteractiveToolEntryPoint,
    Job,
)
from galaxy.security.idencoding import (
    IdAsLowercaseAlphanumEncodingHelper,
    IdEncodingHelper,
)

ENTRY_POINT_ID = 7
STOPPING_STATES = (Job.states.STOPPING, Job.states.DELETING)


def entry_point_for(job_state: str, configured: bool = True, deleted: bool = False) -> InteractiveToolEntryPoint:
    job = Job()
    job.state = job_state
    entry_point = InteractiveToolEntryPoint(job=job, configured=configured, deleted=deleted)
    entry_point.id = ENTRY_POINT_ID
    return entry_point


@pytest.mark.parametrize("job_state", list(Job.states))
def test_proxy_state_for_job_states(job_state):
    entry_point = entry_point_for(job_state)
    state = _proxy_state_for(entry_point, entry_point.job)
    if job_state in Job.settled_states:
        assert state == "ended"
    elif job_state in STOPPING_STATES:
        assert state == "stopping"
    elif job_state == Job.states.RUNNING:
        assert state == "running"
    else:
        assert state == "starting"


@pytest.mark.parametrize("job_state", list(Job.states))
def test_proxy_state_for_deleted_entry_point(job_state):
    entry_point = entry_point_for(job_state, deleted=True)
    expected = "ended" if job_state in Job.settled_states else "stopping"
    assert _proxy_state_for(entry_point, entry_point.job) == expected


def test_proxy_state_for_unconfigured_running_job():
    entry_point = entry_point_for(Job.states.RUNNING, configured=False)
    assert _proxy_state_for(entry_point, entry_point.job) == "starting"


class FakeSession:
    def __init__(self, *entry_points: InteractiveToolEntryPoint):
        self.entry_points = {ep.id: ep for ep in entry_points}

    def get(self, model_class, id):
        assert model_class is InteractiveToolEntryPoint
        return self.entry_points.get(id)


@pytest.fixture
def encoder():
    return IdAsLowercaseAlphanumEncodingHelper(IdEncodingHelper(id_secret="interactivetool-proxy-state-secret"))


def manager_for(encoder, *entry_points: InteractiveToolEntryPoint) -> InteractiveToolManager:
    manager = object.__new__(InteractiveToolManager)
    manager.encoder = encoder
    manager.sa_session = FakeSession(*entry_points)
    return manager


def test_proxy_state(encoder):
    entry_point = entry_point_for(Job.states.RUNNING)
    manager = manager_for(encoder, entry_point)
    key = encoder.encode_id(ENTRY_POINT_ID)
    assert manager.proxy_state(key, entry_point.token) == {"state": "running", "job_state": "running"}


def test_proxy_state_not_found(encoder):
    entry_point = entry_point_for(Job.states.RUNNING)
    jobless = entry_point_for(Job.states.RUNNING)
    jobless.id = ENTRY_POINT_ID + 1
    jobless.job = None
    manager = manager_for(encoder, entry_point, jobless)
    key = encoder.encode_id(ENTRY_POINT_ID)
    not_found = {"state": "not_found"}
    assert manager.proxy_state(key, "x" * len(entry_point.token)) == not_found
    assert manager.proxy_state(key, entry_point.token[:-1]) == not_found
    assert manager.proxy_state(encoder.encode_id(ENTRY_POINT_ID + 2), entry_point.token) == not_found
    assert manager.proxy_state(encoder.encode_id(jobless.id), jobless.token) == not_found
    assert manager.proxy_state("not-a-key!", entry_point.token) == not_found
