"""Test which tools count as used by a workflow invocation."""

from collections.abc import Iterator
from uuid import uuid4

import pytest

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.managers.jobs import get_tool_jobs_for_invocation
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.schema.states import JobState


@pytest.fixture
def session() -> Iterator[galaxy_scoped_session]:
    app = MockApp()
    yield app[galaxy_scoped_session]
    app.model.context.remove()


class InvocationBuilder:
    def __init__(self, session: galaxy_scoped_session, history: model.History):
        self.session = session
        self.invocation = model.WorkflowInvocation()
        self.invocation.history = history
        self.invocation.workflow = model.Workflow()
        session.add(self.invocation)

    def _add_step(self, step_type: str) -> model.WorkflowInvocationStep:
        step = model.WorkflowStep()
        step.type = step_type
        step.order_index = len(self.invocation.workflow.steps)
        self.invocation.workflow.steps.append(step)
        invocation_step = model.WorkflowInvocationStep()
        invocation_step.workflow_step = step
        self.invocation.steps.append(invocation_step)
        return invocation_step

    def _create_job(self, tool_id: str, state: JobState, version: str = "1.0") -> model.Job:
        job = model.Job()
        job.tool_id = tool_id
        job.tool_version = version
        job.state = state
        self.session.add(job)
        # Galaxy creates the jobs of an invocation in step order
        self.session.flush()
        return job

    def add_tool(self, tool_id: str, state: JobState = JobState.OK, version: str = "1.0") -> model.Job:
        job = self._create_job(tool_id, state, version)
        self._add_step("tool").job = job
        self.session.commit()
        return job

    def add_mapped_tool(self, tool_id: str, states: list[JobState]) -> None:
        implicit_collection_jobs = model.ImplicitCollectionJobs(populated_state="ok")
        self.session.add(implicit_collection_jobs)
        for index, state in enumerate(states):
            association = model.ImplicitCollectionJobsJobAssociation()
            association.job = self._create_job(tool_id, state)
            association.order_index = index
            implicit_collection_jobs.jobs.append(association)
        self._add_step("tool").implicit_collection_jobs = implicit_collection_jobs
        self.session.commit()

    def add_subworkflow(self) -> "InvocationBuilder":
        subworkflow = InvocationBuilder(self.session, self.invocation.history)
        step = self._add_step("subworkflow").workflow_step
        step.subworkflow = subworkflow.invocation.workflow
        self.invocation.attach_subworkflow_invocation_for_step(step, subworkflow.invocation)
        self.session.commit()
        return subworkflow

    @property
    def tool_jobs(self) -> list[model.Job]:
        return get_tool_jobs_for_invocation(self.session, self.invocation.id)

    @property
    def tool_ids(self) -> list[str | None]:
        return [job.tool_id for job in self.tool_jobs]


@pytest.fixture
def builder(session: galaxy_scoped_session) -> InvocationBuilder:
    history = model.History(user=model.User(email="user@example.org", password="password", username="user"))
    session.add(history)
    builder = InvocationBuilder(session, history)
    session.commit()
    return builder


def test_no_jobs(builder: InvocationBuilder):
    assert builder.tool_ids == []


def test_each_tool_once_in_order_of_use(builder: InvocationBuilder):
    builder.add_tool("trim")
    builder.add_mapped_tool("align", [JobState.OK, JobState.ERROR])
    builder.add_tool("count")
    builder.add_tool("trim")
    assert builder.tool_ids == ["trim", "align", "count"]


def test_each_version_of_a_tool(builder: InvocationBuilder):
    for version in ("2.0", "1.0", "2.0"):
        builder.add_tool("align", version=version)
    assert [job.tool_version for job in builder.tool_jobs] == ["2.0", "1.0"]


def test_user_defined_tool_with_the_id_of_another_tool(builder: InvocationBuilder):
    builder.add_tool("align")
    user_defined_tool = model.DynamicTool(tool_id="align", uuid=uuid4())
    builder.add_tool("align").dynamic_tool = user_defined_tool
    builder.session.commit()
    assert [job.dynamic_tool for job in builder.tool_jobs] == [None, user_defined_tool]


def test_includes_nested_subworkflows(builder: InvocationBuilder):
    builder.add_tool("trim")
    subworkflow = builder.add_subworkflow()
    subworkflow.add_tool("align")
    subworkflow.add_subworkflow().add_mapped_tool("sort", [JobState.OK])
    builder.add_tool("count")
    assert builder.tool_ids == ["trim", "align", "sort", "count"]


def test_includes_cached_results(builder: InvocationBuilder):
    cached_job = InvocationBuilder(builder.session, builder.invocation.history).add_tool("align")
    builder.add_tool("align").set_copied_from_job_id(cached_job.id)
    builder.session.commit()
    assert builder.tool_ids == ["align"]


def test_excludes_tools_that_were_only_skipped(builder: InvocationBuilder):
    builder.add_tool("trim", JobState.SKIPPED)
    builder.add_mapped_tool("align", [JobState.SKIPPED, JobState.SKIPPED])
    builder.add_mapped_tool("count", [JobState.SKIPPED, JobState.OK])
    assert builder.tool_ids == ["count"]


def test_excludes_other_invocations_of_the_history(builder: InvocationBuilder):
    InvocationBuilder(builder.session, builder.invocation.history).add_tool("align")
    builder.add_tool("count")
    assert builder.tool_ids == ["count"]
