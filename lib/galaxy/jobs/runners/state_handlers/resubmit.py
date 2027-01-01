import logging
from typing import TYPE_CHECKING

from galaxy import model
from galaxy.jobs.job_destination import PERSISTED_RESUBMIT_KEY
from galaxy.jobs.runners import JobState
from galaxy.jobs.runners.runner_state_definitions import RUNNER_STATE_DEFINITIONS
from galaxy.util import now
from ._safe_eval import safe_eval

if TYPE_CHECKING:
    from galaxy.app import GalaxyManagerApplication
    from galaxy.jobs import ResubmitConfigDict
    from galaxy.jobs.runners import BaseJobRunner

__all__ = ("failure",)

log = logging.getLogger(__name__)


def failure(app: "GalaxyManagerApplication", job_runner: "BaseJobRunner", job_state: JobState) -> None:
    # Leave handler quickly if no resubmit conditions specified or if the runner state doesn't allow resubmission.
    resubmit_definitions = job_state.job_destination.resubmit
    if not resubmit_definitions:
        return

    runner_state = getattr(job_state, "runner_state", None) or JobState.runner_states.UNKNOWN_ERROR
    definition = RUNNER_STATE_DEFINITIONS.get(runner_state)
    if definition is not None and definition.resubmit_description is None:
        # a runner state that must not lead to resubmission
        return

    _handle_resubmit_definitions(resubmit_definitions, app, job_runner, job_state)


def _resubmit_description(runner_state: str) -> str:
    definition = RUNNER_STATE_DEFINITIONS.get(runner_state)
    if definition is None or definition.resubmit_description is None:
        return f"its runner reported {runner_state}"
    return definition.resubmit_description


def _handle_resubmit_definitions(
    resubmit_definitions: list["ResubmitConfigDict"],
    app: "GalaxyManagerApplication",
    job_runner: "BaseJobRunner",
    job_state: JobState,
) -> None:
    runner_state = getattr(job_state, "runner_state", None) or JobState.runner_states.UNKNOWN_ERROR

    # Setup environment for evaluating resubmission conditions and related expression.
    expression_context = _ExpressionContext(job_state)

    # Intercept jobs that hit the walltime and have a walltime or
    # nonspecific resubmit destination configured
    for resubmit in resubmit_definitions:
        condition = resubmit.get("condition", None)
        if condition and not expression_context.safe_eval(condition):
            # There is a resubmit defined for the destination but
            # its condition is not for the encountered state
            continue

        if (external_id := getattr(job_state, "job_id", None)) is not None:
            job_log_prefix = f"({job_state.job_wrapper.job_id}/{external_id})"
        else:
            job_log_prefix = f"({job_state.job_wrapper.job_id})"

        # Is destination needed here, might these be serialized to the database?
        if destination := resubmit.get("environment") or resubmit.get("destination"):
            new_destination = app.job_config.get_destination(destination)
        else:
            new_destination = job_state.job_destination
            if new_destination.runner is None:
                # JobDestination(from_job=...) does not restore the runner, e.g. on a Pulsar message queue update.
                new_destination.runner = job_state.job_wrapper.get_job().job_runner_name
        log.info(
            "%s Job will be resubmitted to '%s' because %s at the '%s' destination",
            job_log_prefix,
            new_destination.id,
            _resubmit_description(runner_state),
            job_state.job_wrapper.job_destination.id,
        )

        # Defer evaluation: do NOT call set_cached_job_destination here. The
        # resubmit destination is persisted via set_job_destination below;
        # __recover_job_wrapper(resubmit=True) will walk the chain afresh when
        # the job is picked up from the queue (refs #7118, #15208).
        prior_destination_params = (job_state.job_wrapper.get_job().destination_params or {}).copy()
        # The new destination's own resubmit rules are persisted with it, not the prior ones.
        prior_destination_params.pop(PERSISTED_RESUBMIT_KEY, None)
        new_destination.params = {**prior_destination_params, **new_destination.params}
        # Handle delaying before resubmission if needed — must happen BEFORE
        # set_job_destination so the delay param is persisted along with the
        # destination.
        raw_delay = resubmit.get("delay")
        if raw_delay:
            delay = str(expression_context.safe_eval(str(raw_delay)))
            try:
                # ensure result acts like a number when persisted.
                float(delay)
                new_destination.params["__resubmit_delay_seconds"] = str(delay)
            except ValueError:
                log.warning(f"Cannot delay job with delay [{delay}], does not appear to be a number.")
        # Persist the new destination before clearing the working directory.
        # This is what makes a resubmitted job resolve its new JWD correctly.
        job_state.job_wrapper.set_job_destination(new_destination)
        job_state.job_wrapper.clear_working_directory()
        job = job_state.job_wrapper.get_job()
        if handler := resubmit.get("handler"):
            log.debug("%s Job reassigned to handler %s", job_log_prefix, handler)
            job.set_handler(handler)
            job_runner.sa_session.add(job)
            # Is this safe to do here?
            job_runner.sa_session.commit()
        # Clear external ID (state change below flushes the change)
        job.job_runner_external_id = None
        # Allow the UI to query for resubmitted state
        job_state.runner_state_handled = True
        info = f"This job was resubmitted to the queue because {_resubmit_description(runner_state)} on its compute resource."
        job_runner.mark_as_resubmitted(job_state, info=info)
        return


class _ExpressionContext:
    def __init__(self, job_state):
        self._job_state = job_state
        self._lazy_context = None

    def safe_eval(self, condition):
        if condition.isdigit():
            return int(condition)

        if self._lazy_context is None:
            runner_state = getattr(self._job_state, "runner_state", None) or JobState.runner_states.UNKNOWN_ERROR
            job = self._job_state.job_wrapper.get_job()
            attempt = job.resubmission_count + 1
            current_time = now()
            last_running_state = None
            last_queued_state = None
            for state in job.state_history:
                if state.state == model.Job.states.RUNNING:
                    last_running_state = state
                elif state.state == model.Job.states.QUEUED:
                    last_queued_state = state

            seconds_running = 0
            seconds_since_queued = 0
            if last_running_state:
                seconds_running = (current_time - last_running_state.create_time).total_seconds()
            if last_queued_state:
                seconds_since_queued = (current_time - last_queued_state.create_time).total_seconds()

            self._lazy_context = {
                definition.condition: runner_state == definition.value
                for definition in RUNNER_STATE_DEFINITIONS.values()
                if definition.condition
            }
            # A reason this Galaxy has no definition for, e.g. from a newer Pulsar server.
            if runner_state not in RUNNER_STATE_DEFINITIONS:
                self._lazy_context["unknown_error"] = True
            self._lazy_context.update(
                {
                    "runner_state": runner_state,
                    "any_failure": True,
                    "any_potential_job_failure": True,  # Add a hook here - later on allow tools to describe things that are definitely input problems.
                    "attempt": attempt,
                    "seconds_running": seconds_running,
                    "seconds_since_queued": seconds_since_queued,
                }
            )

        # Small optimization to eliminate the need to parse AST and eval for simple variables.
        if condition in self._lazy_context:
            return self._lazy_context[condition]
        else:
            return safe_eval(condition, self._lazy_context)
