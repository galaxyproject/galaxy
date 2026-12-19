"""A workflow invocation whose subworkflow step runs a loop: one child invocation with a step record per round."""

from decimal import Decimal
from typing import NamedTuple
from uuid import uuid4

from sqlalchemy.orm import Session

from galaxy import model as m
from galaxy.schema.states import InvocationState


class LoopTree(NamedTuple):
    invocation: m.WorkflowInvocation
    loop_step: m.WorkflowStep
    child: m.WorkflowInvocation
    tool_job: m.Job
    rounds: list[m.WorkflowInvocationLoopRound]
    child_jobs: list[m.Job]


def _job(session: Session, state: str, metric_value: int) -> m.Job:
    job = m.Job()
    job.tool_id = "cat1"
    job.state = state
    job.numeric_metrics.append(
        m.JobMetricNumeric(plugin="core", metric_name="runtime_seconds", metric_value=Decimal(metric_value))
    )
    session.add(job)
    return job


def make_tree(
    session: Session,
    rounds: int | None,
    child_state: str = InvocationState.COMPLETED.value,
    identifiers: list[str] | None = None,
) -> LoopTree:
    """Make an invocation with a subworkflow step of ``rounds`` rounds, ``None`` for a step without a loop.

    With ``identifiers``, the loop is mapped over a list of these elements.
    """
    user = m.User(email="loop@example.org", password="password")
    history = m.History(user=user)

    workflow = m.Workflow()
    tool_step = m.WorkflowStep()
    tool_step.order_index = 0
    tool_step.type = "tool"
    loop_step = m.WorkflowStep()
    loop_step.order_index = 1
    loop_step.type = "subworkflow"
    loop_step.subworkflow = m.Workflow()
    body_step = m.WorkflowStep()
    body_step.order_index = 0
    body_step.type = "tool"
    loop_step.subworkflow.steps.append(body_step)
    workflow.steps.extend([tool_step, loop_step])
    if rounds is not None:
        loop_step.loop = {"inputs": {"i1": {"output_source": "o1"}}}

    invocation = m.WorkflowInvocation()
    invocation.workflow = workflow
    invocation.history = history
    invocation.state = InvocationState.SCHEDULED.value

    tool_job = _job(session, "ok", 1)
    tool_invocation_step = m.WorkflowInvocationStep()
    tool_invocation_step.workflow_step = tool_step
    tool_invocation_step.job = tool_job
    loop_invocation_step = m.WorkflowInvocationStep()
    loop_invocation_step.workflow_step = loop_step
    invocation.steps.extend([tool_invocation_step, loop_invocation_step])

    child = m.WorkflowInvocation()
    child.workflow = loop_step.subworkflow
    child.history = history
    child.state = child_state
    invocation.attach_subworkflow_invocation_for_step(loop_step, child)
    loop_rounds: list[m.WorkflowInvocationLoopRound] = []
    child_jobs: list[m.Job] = []
    samples = list(enumerate(identifiers)) if identifiers else [(0, None)]
    numbers = [None] if rounds is None else range(rounds)
    for element_index, identifier in samples:
        for number in numbers:
            child_job = _job(session, "ok", 10 + len(child_jobs))
            child_jobs.append(child_job)
            child_step = m.WorkflowInvocationStep()
            child_step.workflow_step = body_step
            child_step.job = child_job
            child_step.workflow_invocation = child
            if number is not None:
                loop_round = m.WorkflowInvocationLoopRound(
                    uuid=uuid4(),
                    workflow_invocation=child,
                    element_index=element_index,
                    element_identifiers=[identifier] if identifier else None,
                    iteration=number,
                    state="scheduled",
                )
                child_step.loop_round = loop_round
                loop_rounds.append(loop_round)
    session.add(invocation)
    session.commit()
    return LoopTree(invocation, loop_step, child, tool_job, loop_rounds, child_jobs)
