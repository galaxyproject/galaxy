"""Run the rounds of a workflow loop step.

A loop step has one subworkflow invocation, its body, however many rounds it runs. Every sample of a
mapped-over loop loops on its own: its rounds advance as soon as what the loop reads from them, for
the next test and the next inputs, can be read. A loop that isn't mapped over has one sample.

Nothing else waits. A round is scheduled while jobs of earlier rounds still run, as its jobs wait
for their inputs, and the outputs of the loop's last round are created before it is known which
round that is, so that the steps after the loop are scheduled too (see ``_LastRoundOutputs``).

Every job that is created commits, after which each record has to be read from the database again. A
scheduling pass therefore first tests all samples, on records that a few queries read, and then
schedules the rounds.
"""

import logging
import re
from collections import defaultdict
from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)
from dataclasses import (
    dataclass,
    field,
)
from typing import (
    Any,
    TYPE_CHECKING,
)
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from galaxy import model
from galaxy.model import (
    WorkflowInvocationLoopRound,
    WorkflowInvocationOutputValue,
    WorkflowInvocationStep,
)
from galaxy.model.dataset_collections.readiness import dataset_readiness
from galaxy.schema.invocation import (
    CancelReason,
    InvocationCancellationUserRequest,
    LoopOutcome,
)
from galaxy.tools.parameters.workflow_utils import (
    NO_REPLACEMENT,
    NoReplacement,
)
from galaxy.util import chunk_iterable
from galaxy.workflow import modules
from galaxy.workflow.loop import (
    check_feedback,
    collect_rounds,
    loop_failure,
    LoopOutputMethod,
    mapped_collection,
    next_iteration_inputs,
    output_not_found,
    output_shown,
    parse_loop,
    read_inputs,
)
from galaxy.workflow.scheduling_dependencies import (
    DependencyType,
    SchedulingDependency,
)

if TYPE_CHECKING:
    from galaxy.model import (
        WorkflowInvocation,
        WorkflowStep,
    )
    from galaxy.model.dataset_collections.matching import MatchingCollections
    from galaxy.work.context import WorkRequestContext
    from galaxy.workflow.modules import InputDescription
    from galaxy.workflow.run import WorkflowProgress

log = logging.getLogger(__name__)

STEP_OUTPUT_DELAYED = modules.STEP_OUTPUT_DELAYED
RoundState = WorkflowInvocationLoopRound.states
# Outcomes after which a sample runs no further round.
LAST_OUTCOMES = (LoopOutcome.STOP, LoopOutcome.SKIPPED, LoopOutcome.FAILED, LoopOutcome.LIMIT)
FAILED_OUTCOMES = (LoopOutcome.FAILED, LoopOutcome.LIMIT)
# A sample that failed has no outputs.
FAILED_SAMPLE = object()
SELF_REFERENCE = re.compile(r"\bself\b")


@dataclass
class LoopScope:
    """The round that the steps of a loop body are scheduled for."""

    loop_round: WorkflowInvocationLoopRound
    # Set in a mapped-over loop: tools see datasets of the sample as elements with this identifier.
    element_identifier: str | None
    # The same for the datasets of the invocation's input steps: none for an input that is the same for all samples.
    input_identifiers: dict[int, str | None]
    # Which invocation a workflow's steps have their state for, and the steps, to set them up once for many rounds.
    prepared: dict[int, tuple[int, list["WorkflowStep"]]]


@dataclass
class LoopSample:
    index: int
    identifiers: list[str]
    # Inputs that differ between samples.
    elements: dict[str, model.DatasetCollectionElement]
    when_value: bool | None
    rounds: list[WorkflowInvocationLoopRound] = field(default_factory=list)
    inputs_by_round: dict[int, dict[str, Any]] = field(default_factory=dict)
    # Whether nothing is left to do. Not read from the rounds each time, see the top of this module.
    finished: bool = False

    @property
    def outcome(self) -> str | None:
        return self.rounds[-1].loop_outcome if self.rounds else None

    @property
    def decided(self) -> bool:
        """Whether the last round of this sample is known."""
        return self.outcome in LAST_OUTCOMES

    @property
    def failed(self) -> bool:
        return self.outcome in FAILED_OUTCOMES

    def check_finished(self) -> None:
        self.finished = bool(self.rounds) and all(
            loop_round.state == (RoundState.FINISHED if loop_round is self.rounds[-1] else RoundState.SCHEDULED)
            for loop_round in self.rounds
        )


class LoopRun:
    """One scheduling pass over a loop step."""

    def __init__(
        self,
        trans: "WorkRequestContext",
        progress: "WorkflowProgress",
        invocation_step: WorkflowInvocationStep,
        collection_info: "MatchingCollections | None",
        body_inputs: Iterable["InputDescription"],
        use_cached_job: bool = False,
    ) -> None:
        self.trans = trans
        self.sa_session = trans.sa_session
        self.progress = progress
        self.invocation_step = invocation_step
        self.step: WorkflowStep = invocation_step.workflow_step
        assert self.step.subworkflow
        self.body = self.step.subworkflow
        self.loop = parse_loop(self.step.loop)
        self.collection_info = collection_info
        loop_invocation: WorkflowInvocation = progress.workflow_invocation
        self.history = loop_invocation.history
        self.use_cached_job = use_cached_job
        self.invocation: WorkflowInvocation = progress._subworkflow_invocation(self.step)
        # Subworkflow inputs by the name the loop step connects them by.
        self.input_steps: dict[str, WorkflowStep] = {
            str(body_input["name"]): self.body.step_by_index(body_input["input_subworkflow_step_id"])
            for body_input in body_inputs
        }
        self.output_labels = {
            modules.subworkflow_output_label(workflow_output): workflow_output
            for workflow_output in self.body.workflow_outputs
        }
        self.parent_round = progress.loop_scope.loop_round if progress.loop_scope else None
        self.prepared = progress.loop_scope.prepared if progress.loop_scope else {}
        # The progress of rounds scheduled in this pass, by round id.
        self.round_progress: dict[int, WorkflowProgress] = {}
        # What the steps of a round put out, by workflow step and output name, read back once per pass.
        self.step_outputs_by_round: dict[int, dict[tuple[int, str], Any]] = {}

    @property
    def mapped(self) -> bool:
        return self.collection_info is not None

    def run(self) -> None:
        self._start_invocation()
        samples = self._load_samples()
        self._advance([sample for sample in samples if not sample.finished])
        outputs = _LastRoundOutputs(self, samples).outputs() if self._last_round_only else self._all_outputs(samples)
        self.progress.outputs[self.step.id] = outputs
        if not all(sample.finished for sample in samples) or STEP_OUTPUT_DELAYED in outputs.values():
            raise modules.DelayedWorkflowEvaluation(
                why=f"loop step [{self.step.id}] still runs rounds", inherited=True, step_outputs=outputs
            )
        if self.parent_round is None:
            self._end_invocation(outputs)

    @property
    def _last_round_only(self) -> bool:
        return self.loop.output_method == LoopOutputMethod.last_iteration

    # ---- The invocation of the loop's body ---------------------------------

    def _start_invocation(self) -> None:
        invocation = self.invocation
        states = model.WorkflowInvocation.states
        if invocation.state in (states.CANCELLING, states.CANCELLED):
            raise modules.CancelWorkflowEvaluation(
                why=InvocationCancellationUserRequest(reason=CancelReason.user_request)
            )
        # The handler checks it for completion. Without a scheduler the monitor doesn't schedule it: only
        # this step knows its rounds.
        invocation.handler = self.progress.workflow_invocation.handler
        if invocation.state == states.NEW:
            invocation.set_state(states.READY)

    def _record_invocation_inputs(self) -> None:
        for connection in self.step.input_connections:
            input_step = self.input_steps.get(connection.input_name)
            if input_step is None or self.invocation.has_input_for_step(input_step.id):
                continue
            value = self.progress.replacement_for_connection(connection)
            if value is not NO_REPLACEMENT:
                self.invocation.add_input(value, input_step.id)

    def _end_invocation(self, outputs: dict[str, Any]) -> None:
        for label, value in outputs.items():
            workflow_output = self.output_labels[label]
            if isinstance(value, NoReplacement):
                value = {"__class__": "NoReplacement"}
            self.invocation.add_output(workflow_output, workflow_output.workflow_step, value)
        pending = [self.invocation]
        while pending:
            invocation = pending.pop()
            # One that no round has reached has no handler yet.
            invocation.handler = self.progress.workflow_invocation.handler
            invocation.set_state(model.WorkflowInvocation.states.SCHEDULED)
            pending.extend(association.subworkflow_invocation for association in invocation.subworkflow_invocations)

    # ---- Samples and rounds ------------------------------------------------

    def _load_samples(self) -> list[LoopSample]:
        samples = list(self._samples())
        by_index = {sample.index: sample for sample in samples}
        for loop_round in self._read_rounds():
            by_index[loop_round.element_index].rounds.append(loop_round)
        for sample in samples:
            sample.check_finished()
        # The rounds whose outputs tell what comes next: the newest, what it was fed from, and the first.
        self._read_step_outputs(
            loop_round
            for sample in samples
            if sample.rounds and not sample.finished
            for loop_round in (sample.rounds[0], *sample.rounds[-2:])
        )
        if self.parent_round is None and not any(sample.rounds for sample in samples):
            self._record_invocation_inputs()
        return samples

    def _read_rounds(self) -> list[WorkflowInvocationLoopRound]:
        # Rounds and step records of this pass are read back by the queries on them.
        self.sa_session.flush()
        statement = (
            select(WorkflowInvocationLoopRound)
            .where(
                WorkflowInvocationLoopRound.workflow_invocation_id == self.invocation.id,
                WorkflowInvocationLoopRound.parent_round_id == (self.parent_round.id if self.parent_round else None),
            )
            .order_by(WorkflowInvocationLoopRound.iteration)
        )
        return list(self.sa_session.scalars(statement))

    def _samples(self) -> Iterator[LoopSample]:
        if self.collection_info is None:
            when_values = self.progress.when_values
            yield LoopSample(0, [], {}, when_values[0] if when_values else None)
            return
        # Inside a mapped-over subworkflow that gives this step no collection, the slices are those of
        # the subworkflow step's inputs.
        inherited = self.collection_info is self.progress.subworkflow_collection_info
        slices = self.collection_info.slice_collections()
        paths = _leaf_paths(self.collection_info.structure)
        for index, ((elements, when_value), path) in enumerate(zip(slices, paths, strict=True)):
            yield LoopSample(index, path, {} if inherited else elements, when_value)

    def _new_round(self, sample: LoopSample, inputs: dict[str, Any] | None) -> WorkflowInvocationLoopRound:
        # begin_nested() flushes pending state first; flush it here so that its errors are not
        # taken for an existing round.
        self.sa_session.flush()
        loop_round = WorkflowInvocationLoopRound(
            uuid=uuid4(),
            workflow_invocation_id=self.invocation.id,
            parent_round_id=self.parent_round.id if self.parent_round else None,
            element_index=sample.index,
            element_identifiers=sample.identifiers or None,
            iteration=len(sample.rounds),
            # The test before any later round is the one that created it.
            state=RoundState.READY if sample.rounds else RoundState.NEW,
            inputs=inputs,
        )
        try:
            with self.sa_session.begin_nested():
                self.sa_session.add(loop_round)
        except IntegrityError:
            # Another scheduling pass created this round; the next pass picks it up.
            raise modules.DelayedWorkflowEvaluation(why=f"Loop round {loop_round.iteration} already exists.")
        sample.rounds.append(loop_round)
        return loop_round

    def _may_schedule_jobs(self) -> bool:
        remaining = self.progress.maximum_jobs_to_schedule_or_none
        if remaining is not None and remaining <= 0:
            self.progress.more_work = True
            return False
        return True

    def _advance(self, samples: list[LoopSample]) -> None:
        """Schedule what can be scheduled of the samples' rounds, and start their next ones."""
        # A sample's rounds that aren't scheduled yet are, before it is tested: the test may read what they
        # put out, which for a subworkflow that is scheduled in part is known only in this pass.
        to_test = [sample for sample in samples if all(each.state != RoundState.READY for each in sample.rounds)]
        tried: set[int] = set()
        while True:
            for sample in to_test:
                self._advance_sample(sample, self._test)
            ready = [
                (sample, loop_round)
                for sample in samples
                if not sample.failed
                for loop_round in sample.rounds
                if loop_round.state == RoundState.READY and loop_round.id not in tried
            ]
            # Scheduling them creates jobs.
            by_index: dict[int, LoopSample] = {}
            waiting: set[int] = set()
            for sample, loop_round in ready:
                if not self._may_schedule_jobs():
                    waiting.add(sample.index)
                    break
                if sample.failed:
                    continue
                tried.add(loop_round.id)
                by_index[sample.index] = sample
                if not self._advance_sample(sample, self._schedule_round, loop_round):
                    waiting.add(sample.index)
            to_test = [sample for index, sample in by_index.items() if index not in waiting]
            if tried:
                self._read_rounds()
            if not to_test:
                break
        # For the outputs of the loop.
        self._read_step_outputs(sample.rounds[-1] for sample in samples if sample.decided)

    def _advance_sample(self, sample: LoopSample, advance: Callable[..., None], *args: Any) -> bool:
        try:
            advance(sample, *args)
            return True
        except modules.DelayedWorkflowEvaluation as delay:
            self.progress.record_delay(delay)
        except modules.FailWorkflowEvaluation as failure:
            self._fail_sample(sample, failure)
        return False

    def _test(self, sample: LoopSample) -> None:
        """Evaluate whether a sample's next round runs, and what on. Commits nothing."""
        if sample.failed:
            raise loop_failure(self.step, "The loop failed.")
        if sample.decided:
            return
        if not sample.rounds:
            self._new_round(sample, None)
        loop_round = sample.rounds[-1]
        if loop_round.state == RoundState.NEW:
            run_first = sample.when_value is not False and self._evaluate_when(self._round_inputs(sample, 0))
            if not run_first:
                loop_round.loop_outcome = LoopOutcome.SKIPPED
            loop_round.state = RoundState.READY
            # Collections of a sample get their own history item only now that the round runs.
            sample.inputs_by_round.clear()
            return
        inputs = self._round_inputs(sample, loop_round.iteration)
        outputs = self._round_outputs(loop_round)
        next_inputs = next_iteration_inputs(self.step, self.loop, inputs, outputs, self._evaluate_value_from)
        if not self._evaluate_when(next_inputs):
            loop_round.loop_outcome = LoopOutcome.STOP
            return
        if self.progress.invocation_stopping(self.trans):
            raise modules.DelayedWorkflowEvaluation(why="Invocation is stopping, no new loop round started.")
        if not self._may_schedule_jobs():
            raise modules.DelayedWorkflowEvaluation(why="Not all rounds started.", inherited=True)
        maximum = self.trans.app.config.workflow_loop_max_iterations
        if loop_round.iteration + 1 >= maximum:
            loop_round.loop_outcome = LoopOutcome.LIMIT
            raise loop_failure(self.step, f"Loop reached the limit of {maximum} iterations set by the server.")
        check_feedback(self.step, self.loop, self._round_inputs(sample, 0), next_inputs)
        loop_round.loop_outcome = LoopOutcome.CONTINUE
        references = {name: _reference(next_inputs[name], outputs, inputs) for name in self.loop.inputs}
        sample.inputs_by_round[self._new_round(sample, references).iteration] = next_inputs

    def _loop_scope(self, sample: LoopSample, loop_round: WorkflowInvocationLoopRound) -> LoopScope:
        # In a loop that isn't mapped over, that of the loop around it.
        inherited = self.progress.loop_scope.element_identifier if self.progress.loop_scope else None
        element_identifier = sample.identifiers[-1] if sample.identifiers else inherited
        sources = {connection.input_name: connection.output_step_id for connection in self.step.input_connections}
        input_identifiers: dict[int, str | None] = {}
        for name, input_step in self.input_steps.items():
            if name in sample.elements or name in self.loop.inputs:
                input_identifiers[input_step.id] = element_identifier
            else:
                input_identifiers[input_step.id] = (
                    self.progress.element_identifier(sources[name]) if name in sources else None
                )
        return LoopScope(
            loop_round=loop_round,
            element_identifier=element_identifier,
            input_identifiers=input_identifiers,
            prepared=self.prepared,
        )

    def _schedule_round(self, sample: LoopSample, loop_round: WorkflowInvocationLoopRound) -> None:
        if loop_round.iteration > 0 and self.progress.invocation_stopping(self.trans):
            raise modules.DelayedWorkflowEvaluation(why="Invocation is stopping, no loop round scheduled.")
        inputs = self._round_inputs(sample, loop_round.iteration)
        invoker = self.progress.loop_round_invoker(
            self.trans,
            self.step,
            self.invocation,
            self._loop_scope(sample, loop_round),
            input_overrides={self.input_steps[name].id: inputs[name] for name in self.input_steps if name in inputs},
            when_values=[False] if loop_round.loop_outcome == LoopOutcome.SKIPPED else None,
            use_cached_job=self.use_cached_job,
        )
        try:
            invoker.invoke()
        finally:
            self.progress.record_executed_job_count(invoker.progress.jobs_scheduled_this_iteration)
            self.progress.record_subworkflow_delays(invoker.progress)
        self.round_progress[loop_round.id] = invoker.progress
        if invoker.progress.fully_scheduled:
            loop_round.state = RoundState.SCHEDULED

    def _fail_sample(self, sample: LoopSample, failure: modules.FailWorkflowEvaluation) -> None:
        """End the loop of one sample. The other samples of a mapped-over loop go on, as its jobs would."""
        loop_round = sample.rounds[-1]
        if not sample.failed:
            loop_round.loop_outcome = LoopOutcome.FAILED
            if self.mapped:
                self.progress.workflow_invocation.add_message(failure.why)
        if not self.mapped:
            raise failure
        for earlier_round in sample.rounds[:-1]:
            earlier_round.state = RoundState.SCHEDULED
        self._abandon_inner_loops(sample)

    def _abandon_inner_loops(self, sample: LoopSample) -> None:
        """End the loops inside the rounds of a sample that failed, as these rounds are not scheduled any further."""
        self.sa_session.flush()
        round_ids = [loop_round.id for loop_round in sample.rounds]
        while round_ids:
            subworkflow_steps = select(WorkflowInvocationStep).where(
                WorkflowInvocationStep.loop_round_id.in_(round_ids),
                WorkflowInvocationStep.workflow_step.has(type="subworkflow"),
            )
            for record in self.sa_session.scalars(subworkflow_steps):
                # Jobs that wait for these are paused, as for a failed job.
                record.abandon_loop_outputs(model.Dataset.states.ERROR, "The loop around this one failed.")
            inner_rounds = self.sa_session.scalars(
                select(WorkflowInvocationLoopRound).where(WorkflowInvocationLoopRound.parent_round_id.in_(round_ids))
            ).all()
            for inner_round in inner_rounds:
                inner_round.loop_outcome = inner_round.loop_outcome or LoopOutcome.FAILED
            round_ids = [inner_round.id for inner_round in inner_rounds]

    # ---- Inputs ------------------------------------------------------------

    def _round_inputs(self, sample: LoopSample, iteration: int) -> dict[str, Any]:
        """Return the input object of a round: the first round's, with each looped input replaced."""
        if iteration not in sample.inputs_by_round:
            if iteration == 0:
                inputs = self._first_inputs(sample)
            else:
                inputs = dict(self._round_inputs(sample, 0))
                for name, reference in (sample.rounds[iteration].inputs or {}).items():
                    inputs[name] = self._dereference(sample, iteration, reference)
            sample.inputs_by_round[iteration] = inputs
        return sample.inputs_by_round[iteration]

    def _dereference(self, sample: LoopSample, iteration: int, reference: dict[str, Any]) -> Any:
        match reference["src"]:
            case "output":
                value = self._round_outputs(sample.rounds[iteration - 1])[reference["name"]]
                if value is STEP_OUTPUT_DELAYED:
                    raise modules.DelayedWorkflowEvaluation(why="loop output not created yet", inherited=True)
                return value
            case "input":
                return self._round_inputs(sample, iteration - 1)[reference["name"]]
            case "hda":
                return self.sa_session.get_one(model.HistoryDatasetAssociation, reference["id"])
            case "hdca":
                return self.sa_session.get_one(model.HistoryDatasetCollectionAssociation, reference["id"])
            case "none":
                return NO_REPLACEMENT
            case _:
                return reference["value"]

    def _first_inputs(self, sample: LoopSample) -> dict[str, Any]:
        """Return the input object of a sample's first round.

        As a CWL v1.3 step: connections, then the step's input defaults, then its input
        ``value_from`` expressions, evaluated once for the first round.
        """
        inputs: dict[str, Any] = {}
        for connection in self.step.input_connections:
            name = connection.input_name
            if name in sample.elements:
                inputs[name] = self._element_value(sample, name)
            else:
                # As data: a parameter is read by what needs its value, not here.
                inputs[name] = self.progress.replacement_for_connection(connection)
        step_inputs = {step_input.name: step_input for step_input in self.step.inputs if step_input.name}
        for name in step_inputs.keys() - inputs.keys():
            if name in self.input_steps:
                default = modules.subworkflow_input_default(self.step, self.input_steps[name])
            else:
                # An input only the step's when reads; read raw, as for a step without a loop.
                default = self.progress.replacement_for_step_input_default(self.trans, self.step, name, is_data=False)
            if default is not NO_REPLACEMENT:
                inputs[name] = default
        # Validation refuses a value_from on an input that is not an input of the subworkflow.
        expressions = {name: each.value_from for name, each in step_inputs.items() if each.value_from is not None}
        if not expressions:
            return inputs
        first_round = sample.rounds[0]
        if first_round.inputs is None:
            # The value_from expressions see every input of the step, null when it has no value.
            all_inputs: dict[str, Any] = {**dict.fromkeys(step_inputs, NO_REPLACEMENT), **inputs}
            read: dict[str | None, Any] = {}
            for name, expression in expressions.items():
                source = str(expression)
                read.update(read_inputs(source, all_inputs).items())
                read[name] = all_inputs[name] if SELF_REFERENCE.search(source) else read.get(name)
            replacements, _ = modules.evaluate_step_expressions(self.progress, self.step, read, evaluate_when=False)
            first_round.inputs = {name: _reference(replacements[name], {}, {}) for name in expressions}
        return {
            **inputs,
            **{name: self._dereference(sample, 0, reference) for name, reference in first_round.inputs.items()},
        }

    def _element_value(self, sample: LoopSample, name: str) -> Any:
        element = sample.elements[name]
        if element.element_object is None:
            raise loop_failure(
                self.step, f"Collection element '{element.element_identifier}' provided for input '{name}' is empty."
            )
        if element.child_collection is None:
            return element.element_object
        first_round = sample.rounds[0]
        if first_round.state == RoundState.NEW:
            return element
        # What runs a round takes collections as history items. The first round's input step recorded it.
        recorded = self._recorded_step_outputs(first_round).get((self.input_steps[name].id, "output"))
        if recorded is None:
            recorded = self.history.add_dataset_collection(
                model.HistoryDatasetCollectionAssociation(
                    collection=element.child_collection, name=element.element_identifier, visible=False
                )
            )
            self.sa_session.flush()
            # Kept for the rest of this pass.
            self.step_outputs_by_round.setdefault(first_round.id, {})[(self.input_steps[name].id, "output")] = recorded
        return recorded

    def _evaluate_value_from(self, expression: str, inputs: dict[str, Any], value: Any) -> Any:
        if not SELF_REFERENCE.search(expression):
            value = None
        read = read_inputs(expression, inputs)
        self._wait_for_lists([*read.values(), value])
        return modules.evaluate_loop_value_from(self.progress, self.step, expression, read, value)

    def _evaluate_when(self, inputs: dict[str, Any]) -> bool:
        # The step's value_from was applied once, to the first round's inputs; never on fed-back values.
        step_state: dict[str | None, Any] = dict(read_inputs(str(self.step.when_expression), inputs).items())
        self._wait_for_lists(step_state.values())
        _, when_value = modules.evaluate_step_expressions(
            self.progress, self.step, step_state, evaluate_value_from=False
        )
        return bool(when_value)

    def _wait_for_lists(self, values: Iterable[Any]) -> None:
        """Wait until the elements of lists that an expression reads are known."""
        for value in values:
            if isinstance(value, model.HistoryDatasetCollectionAssociation):
                modules.wait_for_elements(value, self.step.id, self.step.id)

    # ---- Outputs -----------------------------------------------------------

    def _round_outputs(self, loop_round: WorkflowInvocationLoopRound) -> dict[str, Any]:
        """Return the outputs of a round by label, ``STEP_OUTPUT_DELAYED`` for one that isn't created yet."""
        outputs: dict[str, Any] = {}
        if progress := self.round_progress.get(loop_round.id):
            for label, workflow_output in self.output_labels.items():
                step_outputs = progress.outputs.get(workflow_output.workflow_step_id, STEP_OUTPUT_DELAYED)
                if step_outputs is STEP_OUTPUT_DELAYED:
                    outputs[label] = STEP_OUTPUT_DELAYED
                elif workflow_output.output_name in step_outputs:
                    outputs[label] = step_outputs[workflow_output.output_name]
            return outputs
        step_outputs = self._recorded_step_outputs(loop_round)
        for label, workflow_output in self.output_labels.items():
            key = (workflow_output.workflow_step_id, workflow_output.output_name)
            if key in step_outputs:
                outputs[label] = step_outputs[key]
            elif loop_round.state in (RoundState.NEW, RoundState.READY):
                outputs[label] = STEP_OUTPUT_DELAYED
        return outputs

    def _recorded_step_outputs(self, loop_round: WorkflowInvocationLoopRound) -> dict[tuple[int, str], Any]:
        if loop_round.id not in self.step_outputs_by_round:
            self._read_step_outputs([loop_round])
        return self.step_outputs_by_round[loop_round.id]

    def _read_step_outputs(self, rounds: Iterable[WorkflowInvocationLoopRound]) -> None:
        """Read back what the steps of rounds put out, in as many queries for many rounds as for one."""
        # A database takes a limited number of values in a query.
        for batch in chunk_iterable({loop_round.id for loop_round in rounds}):
            self._read_step_outputs_of(batch)

    def _read_step_outputs_of(self, round_ids: tuple[int, ...]) -> None:
        by_round: dict[int, dict[tuple[int, str], Any]] = {round_id: {} for round_id in round_ids}
        records = self.sa_session.scalars(
            select(WorkflowInvocationStep)
            .where(
                WorkflowInvocationStep.workflow_invocation_id == self.invocation.id,
                WorkflowInvocationStep.loop_round_id.in_(by_round),
            )
            .options(
                selectinload(WorkflowInvocationStep.output_datasets).selectinload(
                    model.WorkflowInvocationStepOutputDatasetAssociation.dataset
                ),
                selectinload(WorkflowInvocationStep.output_dataset_collections).selectinload(
                    model.WorkflowInvocationStepOutputDatasetCollectionAssociation.dataset_collection
                ),
            )
        )
        for record in records:
            assert record.loop_round_id
            outputs = by_round[record.loop_round_id]
            for dataset_output in record.output_datasets:
                outputs[(record.workflow_step_id, dataset_output.output_name)] = dataset_output.dataset
            for collection_output in record.output_dataset_collections:
                outputs[(record.workflow_step_id, collection_output.output_name)] = collection_output.dataset_collection
        for output_value in self.sa_session.scalars(
            select(WorkflowInvocationOutputValue).where(
                WorkflowInvocationOutputValue.workflow_invocation_id == self.invocation.id,
                WorkflowInvocationOutputValue.loop_round_id.in_(by_round),
            )
        ):
            value = output_value.value
            if isinstance(value, dict) and value.get("__class__") == "NoReplacement":
                value = NO_REPLACEMENT
            by_round[output_value.loop_round_id][
                (output_value.workflow_step_id, output_value.workflow_output.output_name)
            ] = value
        self.step_outputs_by_round.update(by_round)

    def _all_outputs(self, samples: list[LoopSample]) -> dict[str, Any]:
        """Return, for each output, the list of all rounds, once the number of rounds is known."""
        outputs: dict[str, Any] = dict.fromkeys(self.output_labels, STEP_OUTPUT_DELAYED)
        if not all(sample.decided for sample in samples):
            return outputs
        recorded = self._recorded_loop_outputs()
        if outputs and outputs.keys() <= recorded.keys():
            for sample in samples:
                self._finish(sample)
            return recorded
        self._read_step_outputs(
            loop_round
            for sample in samples
            for loop_round in sample.rounds
            if loop_round.id not in self.step_outputs_by_round
        )
        for sample in samples:
            if sample.failed:
                raise loop_failure(self.step, f"The loop of sample '{':'.join(sample.identifiers)}' failed.")
            # A skipped sample ran no rounds, but its outputs tell what kind they would have been.
            if any(STEP_OUTPUT_DELAYED in self._round_outputs(each).values() for each in sample.rounds):
                return outputs
        rounds_by_sample = [
            [] if sample.outcome == LoopOutcome.SKIPPED else [self._round_outputs(each) for each in sample.rounds]
            for sample in samples
        ]
        skipped = next((self._round_outputs(s.rounds[0]) for s in samples if s.outcome == LoopOutcome.SKIPPED), {})
        collections = collect_rounds(self.step, rounds_by_sample, skipped)
        for label, (collection_type, per_sample) in collections.items():
            collection = (
                mapped_collection(self.collection_info.structure, iter(per_sample), collection_type)
                if self.collection_info
                else per_sample[0]
            )
            outputs[label] = self.history.add_dataset_collection(
                model.HistoryDatasetCollectionAssociation(
                    collection=collection, name=f"{label} (all iterations)", visible=output_shown(self.step, label)
                )
            )
        # Steps after the loop may map over the new lists in this same pass.
        self.sa_session.flush()
        self.progress.add_step_outputs(self.invocation_step, outputs)
        for sample in samples:
            self._finish(sample)
        return outputs

    def _recorded_loop_outputs(self) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        for dataset_output in self.invocation_step.output_datasets:
            outputs[dataset_output.output_name] = dataset_output.dataset
        for collection_output in self.invocation_step.output_dataset_collections:
            outputs[collection_output.output_name] = collection_output.dataset_collection
        return outputs

    def _finish(self, sample: LoopSample) -> None:
        # A round that isn't fully scheduled yet keeps the loop going after its outputs are known.
        if sample.rounds[-1].state in (RoundState.SCHEDULED, RoundState.FINISHED) or sample.failed:
            sample.rounds[-1].state = RoundState.FINISHED
            sample.check_finished()


class _LastRoundOutputs:
    """The outputs of a loop that gives the outputs of its last round.

    A dataset output is created once any round shows that it is a dataset, as an empty dataset that
    the steps after the loop can already use: their jobs wait for it, as they wait for any dataset.
    Once the last round of its sample is known and has run, the empty dataset becomes a copy of that
    round's. An output that is a collection or a parameter value has no such stand-in, as
    what comes after the loop reads its shape or its value.
    """

    def __init__(self, run: LoopRun, samples: list[LoopSample]) -> None:
        self.run = run
        self.samples = samples
        self.recorded = run._recorded_loop_outputs()

    def outputs(self) -> dict[str, Any]:
        outputs = {}
        unfilled: dict[int, bool] = defaultdict(bool)
        for label in self.run.output_labels:
            values = [self._sample_value(sample, label) for sample in self.samples]
            outputs[label], waiting = self._output(label, values)
            for sample, sample_waits in zip(self.samples, waiting, strict=True):
                unfilled[sample.index] = unfilled[sample.index] or sample_waits
        for sample in self.samples:
            if sample.decided and not sample.finished and not unfilled[sample.index]:
                self.run._finish(sample)
        return outputs

    def _sample_value(self, sample: LoopSample, label: str) -> Any:
        """Return a sample's output of its last round, ``STEP_OUTPUT_DELAYED`` as long as it isn't known."""
        if sample.failed:
            return FAILED_SAMPLE
        if not sample.decided:
            return STEP_OUTPUT_DELAYED
        if sample.finished and label in self.recorded:
            return None  # not read: what was recorded for the sample is final
        outputs = self.run._round_outputs(sample.rounds[-1])
        if label not in outputs:
            raise output_not_found(self.run.step, label)
        return outputs[label]

    def _output(self, label: str, values: list[Any]) -> tuple[Any, list[bool]]:
        """Return an output of the loop, and for each sample whether it still waits to be filled in."""
        recorded = self.recorded.get(label)
        if recorded is None:
            example = self._example(label, values)
            if isinstance(example, model.HistoryDatasetAssociation):
                return self._record_datasets(label, values, example)
            return self._record_others(label, values)
        hdas = self._one_dataset_per_sample(recorded)
        if hdas is None:
            # A collection is recorded once all samples have theirs.
            return recorded, [False] * len(values)
        waiting = []
        for sample, hda, value in zip(self.samples, hdas, values, strict=True):
            waiting.append(not sample.finished and not self._fill(label, hda, value))
        return recorded, waiting

    def _one_dataset_per_sample(self, recorded: Any) -> list[model.HistoryDatasetAssociation] | None:
        """Return the datasets that ``_record_datasets`` recorded, ``None`` for what ``_record_others`` did."""
        if isinstance(recorded, model.HistoryDatasetAssociation):
            return [recorded]
        if not self.run.collection_info:
            return None
        mapped_over_type = self.run.collection_info.structure.collection_type_description.collection_type
        if recorded.collection.collection_type != mapped_over_type:
            return None
        return list(recorded.collection.dataset_instances)

    def _example(self, label: str, values: list[Any]) -> Any:
        """A value of the output in any round, to tell what kind of output it is."""
        fallback = None
        for value in values:
            if isinstance(value, model.HistoryDatasetAssociation) and value.blurb != "skipped":
                return value
            if value not in (STEP_OUTPUT_DELAYED, FAILED_SAMPLE, None):
                fallback = value
        for sample in self.samples:
            for loop_round in sample.rounds[:1]:
                value = self.run._round_outputs(loop_round).get(label, STEP_OUTPUT_DELAYED)
                if isinstance(value, model.HistoryDatasetAssociation) and value.blurb != "skipped":
                    return value
                if value is not STEP_OUTPUT_DELAYED and fallback is None:
                    fallback = value
        return fallback

    def _record_datasets(
        self, label: str, values: list[Any], example: model.HistoryDatasetAssociation
    ) -> tuple[Any, list[bool]]:
        hdas = []
        waiting = []
        for value in values:
            # A sample that has ended needs no stand-in.
            known = isinstance(value, model.HistoryDatasetAssociation)
            hda = value if known else self._stand_in(example)
            hdas.append(hda)
            waiting.append(not known and not self._fill(label, hda, value))
        self.run.history.add_pending_items()
        output: Any
        if self.run.collection_info:
            output = self._collection(label, hdas)
        else:
            output = hdas[0]
        self.run.sa_session.flush()
        self.run.progress.add_step_outputs(self.run.invocation_step, {label: output})
        return output, waiting

    def _stand_in(self, example: model.HistoryDatasetAssociation) -> model.HistoryDatasetAssociation:
        extension = "data" if example.blurb == "skipped" else example.extension
        hda = model.HistoryDatasetAssociation(
            name=example.name,
            extension=extension,
            history=self.run.history,
            create_dataset=True,
            sa_session=self.run.sa_session,
            flush=False,
        )
        hda.visible = not self.run.mapped and self.run.parent_round is None
        self.run.history.stage_addition(hda)
        self.run.sa_session.add(hda)
        return hda

    def _record_others(self, label: str, values: list[Any]) -> tuple[Any, list[bool]]:
        if any(value is STEP_OUTPUT_DELAYED for value in values):
            return STEP_OUTPUT_DELAYED, [True] * len(values)
        run = self.run
        output: Any
        if not run.collection_info:
            output = values[0]
        elif not values:
            output = self._collection(label, [])
        else:
            for sample, value in zip(self.samples, values, strict=True):
                if not isinstance(value, model.HistoryDatasetCollectionAssociation):
                    reason = "failed" if value is FAILED_SAMPLE else "has no dataset or collection for it"
                    raise loop_failure(
                        run.step, f"Output '{label}': the loop of '{':'.join(sample.identifiers)}' {reason}."
                    )
            types = {value.collection.collection_type for value in values}
            if len(types) > 1:
                raise loop_failure(run.step, f"Output '{label}' is a different kind of collection between samples.")
            output = self._collection(label, [value.collection for value in values], types.pop())
        run.sa_session.flush()
        run.progress.add_step_outputs(run.invocation_step, {label: output})
        return output, [False] * len(values)

    def _collection(
        self, label: str, elements: list[Any], element_type: str | None = None
    ) -> model.HistoryDatasetCollectionAssociation:
        assert self.run.collection_info
        hdca = model.HistoryDatasetCollectionAssociation(
            collection=mapped_collection(self.run.collection_info.structure, iter(elements), element_type),
            name=label,
            visible=output_shown(self.run.step, label),
        )
        self.run.history.add_dataset_collection(hdca)
        return hdca

    def _fill(self, label: str, hda: model.HistoryDatasetAssociation, value: Any) -> bool:
        """Give a dataset that was created up front the content of its sample's last round, if that exists."""
        if value is STEP_OUTPUT_DELAYED:
            return False
        if value is FAILED_SAMPLE:
            # Jobs that wait for it are paused, as for a failed job of a mapped-over step.
            hda.abandon_unfilled_loop_output(model.Dataset.states.ERROR, "The loop failed before its last round.")
            return True
        if value is hda:
            return True
        if not isinstance(value, model.HistoryDatasetAssociation):
            raise loop_failure(self.run.step, f"Output '{label}' is a dataset in some rounds only.")
        if value.dataset_id == hda.dataset_id:
            return True
        if value.is_pending:
            # Not before its job ends: what the job and its actions set when they end stays with the copy.
            self.run.progress.record_delay(
                modules.DelayedWorkflowEvaluation(
                    dependencies=[SchedulingDependency(DependencyType.HDA, value.id, dataset_readiness(value))]
                )
            )
            return False
        visible, deleted = hda.visible, hda.deleted
        hda.copy_from(value, include_metadata=True)
        hda.name = value.name
        hda.visible, hda.deleted = visible and value.blurb != "skipped", deleted
        if _made_in_a_round(value):
            # The loop's output is shown in its place.
            value.visible = False
        self.run.sa_session.flush()
        return True


def _reference(value: Any, outputs: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    """Describe the value of a looped input so that a later scheduling pass can find it again."""
    if value is NO_REPLACEMENT:
        return {"src": "none"}
    if not isinstance(value, (model.HistoryDatasetAssociation, model.HistoryDatasetCollectionAssociation)):
        return {"src": "value", "value": value}
    for source, values in (("output", outputs), ("input", inputs)):
        for name, candidate in values.items():
            if candidate is value:
                return {"src": source, "name": name}
    # A dataset that a valueFrom (value_from) made.
    return {"src": "hda" if isinstance(value, model.HistoryDatasetAssociation) else "hdca", "id": value.id}


def _made_in_a_round(hda: model.HistoryDatasetAssociation) -> bool:
    """Whether a job of a loop made this dataset, as opposed to an input that the body passes on."""
    return any(
        (step := association.job.workflow_invocation_step) is not None and step.loop_round_id is not None
        for association in hda.creating_job_associations
    )


def _leaf_paths(structure: Any) -> Iterator[list[str]]:
    """Yield the element identifiers leading to each element, in the order ``slice_collections`` has."""
    for identifier, child in structure.children:
        if child.is_leaf:
            yield [identifier]
        else:
            for path in _leaf_paths(child):
                yield [identifier, *path]
