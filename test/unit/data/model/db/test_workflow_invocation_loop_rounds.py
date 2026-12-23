"""The rounds of a workflow loop, which all belong to one invocation.

Runs on SQLite by default and on PostgreSQL when GALAXY_TEST_DBURI is set.
"""

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import (
    create_engine,
    select,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from galaxy import model as m
from galaxy.model.database_utils import DbUrl
from galaxy.model.unittest_utils.model_testing_utils import (  # noqa: F401  (url is a fixture we have to import explicitly)
    create_and_drop_database,
    url,
)
from .workflow_loop_trees import (
    LoopTree,
    make_tree,
)

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def db_url(url):  # noqa: F811
    with create_and_drop_database(DbUrl(url)):
        yield url


@pytest.fixture(scope="module")
def engine(db_url):
    engine = create_engine(db_url)
    yield engine
    engine.dispose()


def _loaded_loop_invocation_step(session: Session, tree: LoopTree) -> m.WorkflowInvocationStep:
    session.expire_all()
    stmt = select(m.WorkflowInvocationStep).where(
        m.WorkflowInvocationStep.workflow_invocation_id == tree.invocation.id,
        m.WorkflowInvocationStep.workflow_step_id == tree.loop_step.id,
    )
    return session.scalars(stmt).one()


def test_subworkflow_invocation_id_is_the_one_of_all_rounds(session):
    tree = make_tree(session, 3)
    step = _loaded_loop_invocation_step(session, tree)
    assert step.subworkflow_invocation_id == tree.child.id
    assert [loop_round.id for loop_round in step.loop_step_rounds()] == [loop_round.id for loop_round in tree.rounds]


def test_rounds_of_a_mapped_loop_are_listed_by_sample(session):
    tree = make_tree(session, 2, identifiers=["a", "b"])
    step = _loaded_loop_invocation_step(session, tree)
    assert [
        (iteration["element_index"], iteration["element_identifiers"], iteration["iteration"])
        for iteration in step.to_dict(view="element")["iterations"]
    ] == [(0, ["a"], 0), (0, ["a"], 1), (1, ["b"], 0), (1, ["b"], 1)]


def test_subworkflow_step_without_loop_has_no_rounds(session):
    tree = make_tree(session, None)
    step = _loaded_loop_invocation_step(session, tree)
    assert step.subworkflow_invocation_id == tree.child.id
    assert step.loop_step_rounds() == []


def test_current_steps_are_those_of_the_newest_round(session):
    tree = make_tree(session, 3)
    session.expire_all()
    child = session.get(m.WorkflowInvocation, tree.child.id)
    assert len(child.steps) == 3
    assert [step.job_id for step in child.current_steps] == [tree.child_jobs[-1].id]
    assert len(session.get(m.WorkflowInvocation, tree.invocation.id).current_steps) == 2


def _add_round(session: Session, tree: LoopTree, parent: m.WorkflowInvocationLoopRound | None, iteration: int) -> None:
    session.add(
        m.WorkflowInvocationLoopRound(
            uuid=uuid4(), workflow_invocation=tree.child, parent_round=parent, element_index=0, iteration=iteration
        )
    )
    session.commit()


def test_round_numbers_are_unique_per_sample_and_outer_round(session):
    tree = make_tree(session, 2)
    for parent in tree.rounds:
        _add_round(session, tree, parent, 0)
    parents: list[m.WorkflowInvocationLoopRound | None] = [None, tree.rounds[0]]
    for outer_round in parents:
        with pytest.raises(IntegrityError) as error:
            _add_round(session, tree, outer_round, 0)
        assert "unique" in str(error.value.orig).lower()
        session.rollback()


def test_values_of_a_round_are_not_outputs_of_the_invocation(session):
    tree = make_tree(session, 1)
    assert tree.loop_step.subworkflow
    for loop_round in (None, tree.rounds[0]):
        value = m.WorkflowInvocationOutputValue()
        value.workflow_invocation_id = tree.child.id
        value.workflow_step_id = tree.loop_step.subworkflow.steps[0].id
        content: Any = "of a round" if loop_round else "of the invocation"
        value.value = content
        value.loop_round_id = loop_round.id if loop_round else None
        session.add(value)
    session.commit()
    session.expire_all()
    child = session.get(m.WorkflowInvocation, tree.child.id)
    assert [output_value.value for output_value in child.output_values] == ["of the invocation"]


def test_recursive_job_state_summary_counts_every_round_once(session):
    tree = make_tree(session, 3)
    session.expire_all()
    invocation = session.get(m.WorkflowInvocation, tree.invocation.id)
    assert invocation.compute_recursive_job_state_summary() == {"ok": 4}


def test_recursive_job_state_summary_without_loop(session):
    tree = make_tree(session, None)
    session.expire_all()
    invocation = session.get(m.WorkflowInvocation, tree.invocation.id)
    assert invocation.compute_recursive_job_state_summary() == {"ok": 2}


@pytest.mark.parametrize(
    "end, state, end_state",
    [
        # A loop that ended stays as it is when the workflow fails.
        ("fail", "scheduled", "scheduled"),
        ("fail", "ready", "failed"),
        ("cancel_invocation_steps", "scheduled", "cancelled"),
        ("cancel_invocation_steps", "ready", "cancelled"),
    ],
)
def test_the_end_of_an_invocation_ends_its_loops(session, end, state, end_state):
    tree = make_tree(session, 2, child_state=state)
    tree.child.handler = "main"
    getattr(tree.invocation, end)()
    assert tree.child.state == end_state


@pytest.mark.parametrize("reached", [True, False])
def test_the_end_of_an_invocation_with_a_subworkflow(session, reached):
    """The monitor ends the invocations of subworkflows without loops."""
    tree = make_tree(session, None, child_state="ready" if reached else "new")
    if reached:
        tree.child.handler, tree.child.scheduler = "main", "default"
    state = tree.child.state
    tree.invocation.fail()
    assert (tree.invocation.state, tree.child.state) == ("failed", state)
    tree.invocation.cancel_invocation_steps()
    assert tree.child.state == "cancelling"


@pytest.mark.parametrize("rounds", [None, 3])
@pytest.mark.parametrize("child_state, complete", [("completed", True), ("scheduled", False)])
def test_subworkflow_step_is_complete_when_its_invocation_is(session, rounds, child_state, complete):
    tree = make_tree(session, rounds, child_state)
    assert _loaded_loop_invocation_step(session, tree).is_complete is complete
