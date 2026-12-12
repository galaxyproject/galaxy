import pytest
from sqlalchemy import select
from sqlalchemy.orm import aliased

from galaxy.managers.jobs import _value_matches
from galaxy.model import (
    Job,
    JobParameter,
)
from galaxy.model.mapping import init


@pytest.fixture(scope="module")
def session():
    return init("/tmp", "sqlite:///:memory:", create_tables=True).session


def _matches(session, galaxy_version, saved, value_dump) -> bool:
    job = Job()
    job.galaxy_version = galaxy_version
    job.add_parameter("p", saved)
    session.add(job)
    session.flush()
    a = aliased(JobParameter)
    stmt = (
        select(Job.id).join(a, a.job_id == Job.id).where(Job.id == job.id, a.name == "p", _value_matches(a, value_dump))
    )
    return session.scalar(stmt) is not None


@pytest.mark.parametrize("galaxy_version", [None, "19.09", "26.1", "26.2"])
@pytest.mark.parametrize(
    "saved, value_dump",
    [
        ('{"__current_case__": 1, "mode": "b", "text": "x"}', '{"mode": "b", "text": "x"}'),
        ('{"A": 1, "__current_case__": 0, "mode": "a"}', '{"A": 1, "mode": "a"}'),
        ('[{"__index__": 0, "cond": {"A": 1, "__current_case__": -1}}]', '[{"__index__": 0, "cond": {"A": 1}}]'),
        (
            '{"__current_case__": 0, "input": {"values": [{"id": 5, "src": "hda"}]}, "mode": "a"}',
            '{"input": {"values": [{"id": "__id_wildcard__", "src": "hda"}]}, "mode": "a"}',
        ),
        ('{"__current_case__": 0, "mode": "a\\\\b_%"}', '{"mode": "a\\\\b_%"}'),
        ('"plain"', '"plain"'),
    ],
)
def test_matches_values_saved_with_current_case(session, galaxy_version, saved, value_dump):
    assert _matches(session, galaxy_version, saved, value_dump)


@pytest.mark.parametrize(
    "galaxy_version, saved, value_dump",
    [
        ("27.0", '{"__current_case__": 1, "mode": "b"}', '{"mode": "b"}'),
        ("26.1", '{"__current_case__": 1, "mode": "b"}', '{"mode": "c"}'),
        ("26.1", '{"text": "\\"__current_case__\\": 1, "}', '{"text": ""}'),
    ],
)
def test_does_not_match_other_values(session, galaxy_version, saved, value_dump):
    assert not _matches(session, galaxy_version, saved, value_dump)
