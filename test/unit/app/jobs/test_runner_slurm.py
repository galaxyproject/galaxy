"""Unit tests for the Slurm DRMAA runner.

Its post-mortem needs libdrmaa and a Slurm controller, so it is not covered by integration tests.
The integration tests cover what happens to the job after the runner has queued it.
"""

import queue
from types import SimpleNamespace
from typing import cast

from galaxy import model
from galaxy.app_unittest_utils.job_runner_support import MockJobWrapper
from galaxy.jobs import MinimalJobWrapper
from galaxy.jobs.runners import (
    drmaa as drmaa_runner,
    slurm as slurm_runner,
)
from galaxy.jobs.runners.drmaa import DRMAAJobState
from galaxy.jobs.runners.slurm import SlurmJobRunner

# drmaa-python needs libdrmaa to import, and the runner only compares the job state names.
DRMAA_JOB_STATES = SimpleNamespace(DONE="done", FAILED="failed")


def test_interactive_tool_at_walltime_is_finished_as_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(drmaa_runner, "drmaa", SimpleNamespace(JobState=DRMAA_JOB_STATES))
    monkeypatch.setattr(slurm_runner, "slurm_job_state", lambda job_id: "TIMEOUT")
    runner = object.__new__(SlurmJobRunner)
    runner.drmaa_job_states = DRMAA_JOB_STATES
    runner.work_queue = queue.Queue()
    app = SimpleNamespace(config=SimpleNamespace(redact_email_in_job_name=True), datatypes_registry=SimpleNamespace())
    tool = SimpleNamespace(old_id="interactive_tool_jupyter_notebook", produces_entry_points=True)
    job_wrapper = MockJobWrapper(app, str(tmp_path), tool, state=model.Job.states.RUNNING)
    ajs = DRMAAJobState(
        cast(MinimalJobWrapper, job_wrapper), job_wrapper.job_destination, files_dir=str(tmp_path), job_id="12279237"
    )

    runner._complete_terminal_job(ajs, drmaa_state=DRMAA_JOB_STATES.FAILED)

    assert job_wrapper.state == model.Job.states.STOPPED
    assert runner.work_queue.get_nowait() == (runner.finish_job, ajs)
    assert runner.work_queue.empty()
