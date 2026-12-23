"""Database parts of the workflow loop scheduler.

Runs on SQLite by default and on PostgreSQL when GALAXY_TEST_DBURI is set.
"""

from typing import (
    Any,
    cast,
)
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from galaxy import model as m
from galaxy.model.database_utils import DbUrl
from galaxy.model.unittest_utils.model_testing_utils import (  # noqa: F401  (url is a fixture we have to import explicitly)
    create_and_drop_database,
    url,
)
from galaxy.schema.invocation import FailureReason
from galaxy.schema.states import InvocationState
from galaxy.tools.parameters.workflow_utils import NO_REPLACEMENT
from galaxy.util.bunch import Bunch
from galaxy.workflow import modules
from galaxy.workflow.loop import collect_rounds
from galaxy.workflow.loop_run import LoopRun
from galaxy.workflow.run import (
    ModuleInjector,
    WorkflowProgress,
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


def _loop_invocation(session: Session) -> tuple[m.WorkflowInvocation, m.WorkflowStep]:
    history = m.History(user=m.User(email="loop-scheduling@example.org", password="password"))
    workflow = m.Workflow()
    loop_step = m.WorkflowStep()
    loop_step.order_index = 0
    loop_step.type = "subworkflow"
    loop_step.subworkflow = m.Workflow()
    workflow.steps.append(loop_step)
    invocation = m.WorkflowInvocation()
    invocation.workflow = workflow
    invocation.history = history
    invocation.state = InvocationState.READY.value
    loop_step.loop = {"inputs": {"i1": {"output_source": "o1"}}}
    child = m.WorkflowInvocation()
    child.workflow = loop_step.subworkflow
    child.history = history
    child.state = InvocationState.NEW.value
    invocation.attach_subworkflow_invocation_for_step(loop_step, child)
    for iteration in (0, 1):
        m.WorkflowInvocationLoopRound(uuid=uuid4(), workflow_invocation=child, element_index=0, iteration=iteration)
    invocation_step = m.WorkflowInvocationStep()
    invocation_step.workflow_step = loop_step
    invocation.steps.append(invocation_step)
    session.add(invocation)
    session.commit()
    return invocation, loop_step


def _loop_run(session: Session, invocation: m.WorkflowInvocation, loop_step: m.WorkflowStep) -> LoopRun:
    """One scheduling pass over the loop step."""
    (invocation_step,) = invocation.steps
    progress = WorkflowProgress(invocation, {}, cast(ModuleInjector, None), {})
    return LoopRun(cast(Any, Bunch(sa_session=session)), progress, invocation_step, None, [])


def test_two_passes_creating_the_same_round(session):
    invocation, loop_step = _loop_invocation(session)
    (first_pass_sample,) = _loop_run(session, invocation, loop_step)._load_samples()
    (second_pass_sample,) = (second_pass := _loop_run(session, invocation, loop_step))._load_samples()
    assert len(first_pass_sample.rounds) == len(second_pass_sample.rounds) == 2
    _loop_run(session, invocation, loop_step)._new_round(first_pass_sample, {})
    with pytest.raises(modules.DelayedWorkflowEvaluation):
        second_pass._new_round(second_pass_sample, {})
    # The session stays usable and holds one round of that number.
    (sample,) = _loop_run(session, invocation, loop_step)._load_samples()
    assert [loop_round.iteration for loop_round in sample.rounds] == [0, 1, 2]


def test_cancelled_invocation_of_the_body_cancels_the_loop(session):
    invocation, loop_step = _loop_invocation(session)
    invocation.subworkflow_invocations[0].subworkflow_invocation.state = InvocationState.CANCELLED.value
    with pytest.raises(modules.CancelWorkflowEvaluation):
        _loop_run(session, invocation, loop_step).run()


def _list(identifiers: list[str]) -> m.HistoryDatasetCollectionAssociation:
    collection = m.DatasetCollection(collection_type="list")
    for identifier in identifiers:
        m.DatasetCollectionElement(collection=collection, element=_dataset(), element_identifier=identifier)
    return m.HistoryDatasetCollectionAssociation(collection=collection)


def _dataset() -> m.HistoryDatasetAssociation:
    return m.HistoryDatasetAssociation(create_dataset=True, flush=False)


def _loop_step_with_outputs(session: Session, labels: list[str]) -> m.WorkflowStep:
    history = m.History(user=m.User(email=f"{uuid4()}@example.org", password="password"))
    workflow = m.Workflow()
    loop_step = m.WorkflowStep()
    loop_step.order_index = 0
    loop_step.type = "subworkflow"
    loop_step.subworkflow = m.Workflow()
    workflow.steps.append(loop_step)
    for order_index, label in enumerate(labels):
        body_step = m.WorkflowStep()
        body_step.order_index = order_index
        body_step.type = "tool"
        m.WorkflowOutput(body_step, output_name="sum", label=label)
        loop_step.subworkflow.steps.append(body_step)
    session.add_all([history, workflow])
    # PostgreSQL takes new hids on a separate connection, which only sees committed rows.
    session.commit()
    return loop_step


def _all_iterations(
    session: Session, outputs_per_iteration: list[dict[str, Any]], skipped: dict[str, Any] | None = None
) -> m.DatasetCollection:
    loop_step = _loop_step_with_outputs(session, ["o1"])
    _, (collection,) = collect_rounds(loop_step, [outputs_per_iteration], skipped or {})["o1"]
    session.add(collection)
    return collection


def test_all_iterations_builds_nothing_when_an_output_fails(session):
    loop_step = _loop_step_with_outputs(session, ["o1", "o2"])
    outputs_per_iteration: list[dict[str, Any]] = [
        {"o1": _dataset(), "o2": _dataset()},
        {"o1": _dataset(), "o2": NO_REPLACEMENT},
    ]
    with pytest.raises(modules.FailWorkflowEvaluation):
        collect_rounds(loop_step, [outputs_per_iteration], {})
    assert not any(isinstance(each, m.DatasetCollection) for each in session.new)


def test_all_iterations_needs_datasets_or_collections_of_one_kind(session):
    mixed: list[list[dict[str, Any]]] = [
        [{"o1": _dataset()}, {"o1": _list(["a"])}],
        [{"o1": _dataset()}, {"o1": NO_REPLACEMENT}],
    ]
    for outputs_per_iteration in mixed:
        with pytest.raises(modules.FailWorkflowEvaluation) as exc_info:
            _all_iterations(session, outputs_per_iteration)
        assert exc_info.value.why.reason == FailureReason.loop_failed
    session.rollback()
