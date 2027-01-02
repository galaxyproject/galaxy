"""Rewrite a notebook page's internal-id markdown into an extracted workflow's label-based report."""

import logging
import re
from collections.abc import (
    Callable,
    Iterable,
)
from datetime import datetime
from functools import partial

from galaxy.managers.context import ProvidesHistoryContext
from galaxy.managers.markdown_parse import (
    is_quotable_argument_value,
    remap_galaxy_markdown_cells,
    VALID_ARGUMENTS,
)
from galaxy.managers.markdown_util import (
    check_galaxy_markdown,
    ENCODED_ID_PATTERN,
    GalaxyInternalMarkdownDirectiveHandler,
    OBJECT_ID_ARGUMENTS,
    referenced_content_ids,
    remap_galaxy_markdown_calls,
    remap_galaxy_markdown_embedded_containers,
)
from galaxy.managers.workflow_extraction_naming import (
    MAX_LABEL_LENGTH,
    normalize_generated_label,
    suggested_output_name,
)
from galaxy.model import (
    History,
    HistoryDatasetAssociation,
    HistoryDatasetCollectionAssociation,
    HistoryItem,
    Job,
    Page,
    StoredWorkflow,
    WorkflowInvocation,
    WorkflowStep,
)
from galaxy.workflow.extract import (
    DirectiveLabel,
    ExtractionLabelIndex,
    resolve_content,
)

log = logging.getLogger(__name__)

# A directive handler's result: the rewritten line and whether the line was dropped.
DirectiveResult = tuple[str, bool]

# Argument names that point at a specific Galaxy object; hid= names an item of the notebook's history.
_INSTANCE_ARGUMENT = re.compile(rf"\b({'|'.join(OBJECT_ID_ARGUMENTS)}|hid)\s*=")
_QUOTED_VALUE = re.compile(r"\"[^\"]*\"|'[^']*'")
_DATASET_CELL_TYPES = ("visualization", "vitessce")
_CELL_INSTANCE_REFERENCE = re.compile(r'"(?:dataset_id|dataset_url|__gx_dataset_id)"\s*:|"invocation_id"\s*:\s*"[^"]+"')


def reconcile_and_build_report(
    trans: ProvidesHistoryContext, page: Page, index: ExtractionLabelIndex
) -> tuple[str, list[str]]:
    """Report markdown and warnings for ``page``; labels/exposes referenced steps and outputs as a side effect."""
    revision = page.latest_revision
    content = revision.content if revision is not None else None
    if not content:
        return "", []
    referenced = referenced_content_ids(trans, content)
    contents = [c for c in (resolve_content(trans, ref) for ref in referenced.refs) if c is not None]
    exposure_warnings = reconcile_report_labels(
        index,
        contents,
        referenced.job_refs,
        referenced.icj_refs,
        partial(_suggested, trans),
        partial(_tool_display_name, trans),
    )
    markdown, warnings = _rewrite_page_markdown(trans, content, index, page.history_id)
    return markdown, referenced.warnings + exposure_warnings + warnings


def _rewrite_page_markdown(
    trans: ProvidesHistoryContext, internal_markdown: str, index: ExtractionLabelIndex, page_history_id: int | None
) -> tuple[str, list[str]]:
    """Label-based markdown and drop warnings; raises MalformedContents if the result does not validate."""
    rewriter = _ReportLabelRewriter(index, page_history_id)
    markdown = rewriter.walk_directives(trans, internal_markdown)
    check_galaxy_markdown(markdown)
    # Only removes whole directives/embeds/cells, so the result stays valid.
    markdown, sweep_warnings = _drop_instance_references(markdown)
    return markdown, rewriter.warnings + sweep_warnings


def _instance_argument(directive: str) -> str | None:
    """Name of the first argument of ``directive`` that points at a specific Galaxy object."""
    match = _INSTANCE_ARGUMENT.search(_QUOTED_VALUE.sub('""', directive))
    return match.group(1) if match else None


def _drop_instance_references(markdown: str) -> tuple[str, list[str]]:
    """Drop, with a warning, any directive, inline embed or visualization cell still naming a Galaxy object.

    Invocation reports render label-form inline embeds only for images, and label-form visualization cells not at
    all, so these are dropped, not rewritten.
    """
    warnings: list[str] = []

    def _directive(container: str, line: str) -> DirectiveResult:
        argument = _instance_argument(line)
        if argument is None:
            return (line, False)
        warnings.append(
            f"Dropped a [{container}] directive from the report: it names a specific Galaxy object "
            f"({argument}), which has no workflow-relative form."
        )
        return ("", True)

    def _embed(match: re.Match[str]) -> str:
        container = match.group("container")
        # Embeds that take arguments reference a dataset, invocation or workflow.
        if not VALID_ARGUMENTS[container]:
            return match.group()
        warnings.append(
            f"Dropped an inline [{container}] reference from the report: inline object references do not "
            "resolve in workflow reports."
        )
        return ""

    def _cell(cell_type: str, cell: str) -> str:
        if cell_type == "galaxy":
            # Left only where the client parses a cell that remap_galaxy_markdown_calls's
            # column-0 fence regex does not, e.g. an indented fence.
            argument = _instance_argument(cell)
            if argument is None:
                return cell
            warnings.append(
                f"Dropped a [galaxy] cell from the report: it names a specific Galaxy object ({argument}), "
                "which has no workflow-relative form."
            )
            return ""
        if cell_type not in _DATASET_CELL_TYPES or not _CELL_INSTANCE_REFERENCE.search(cell):
            return cell
        warnings.append(
            f"Dropped a [{cell_type}] cell from the report: it names a specific dataset or invocation, "
            "which has no workflow-relative form."
        )
        return ""

    markdown = remap_galaxy_markdown_calls(_directive, markdown)
    markdown = remap_galaxy_markdown_embedded_containers(_embed, markdown)
    markdown = remap_galaxy_markdown_cells(_cell, markdown)
    return markdown, warnings


class _ReportLabelRewriter(GalaxyInternalMarkdownDirectiveHandler):
    """Rewrite content/job directives to ``input=``/``output=``/``step=`` labels.

    The inverse of :func:`resolve_invocation_markdown`. Never emits an instance id: a directive with no
    workflow-relative form is dropped with a warning.
    """

    def __init__(self, label_index: ExtractionLabelIndex, page_history_id: int | None) -> None:
        self.index = label_index
        self.page_history_id = page_history_id
        self.warnings: list[str] = []

    def _rewrite(self, line: str, target: DirectiveLabel | None, description: str) -> DirectiveResult:
        if target is None:
            self.warnings.append(f"Dropped a {description} from the report: it has no workflow-relative label.")
            return ("", True)
        argument, label = target
        if not is_quotable_argument_value(label):
            self.warnings.append(
                f"Dropped a {description} from the report: its label {label!r} contains a double quote or "
                "line break, which report directives cannot express."
            )
            return ("", True)
        arg = f'{argument}="{label}"'
        return (ENCODED_ID_PATTERN.sub(lambda _match: arg, line, count=1), False)

    def _drop_unportable(self, line: str, description: str) -> DirectiveResult:
        self.warnings.append(f"Dropped a {description} from the report: it cannot be expressed relative to a workflow.")
        return ("", True)

    def _content(self, line: str, content: HistoryItem) -> DirectiveResult:
        return self._rewrite(line, self.index.content_label(content), "dataset reference")

    def handle_dataset_display(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_as_image(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_as_table(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_peek(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_embedded(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_info(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_name(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_type(self, line: str, hda: HistoryDatasetAssociation) -> DirectiveResult:
        return self._content(line, hda)

    def handle_dataset_collection_display(
        self, line: str, hdca: HistoryDatasetCollectionAssociation
    ) -> DirectiveResult:
        return self._content(line, hdca)

    def _job(self, line: str, job: Job) -> DirectiveResult:
        return self._rewrite(line, self.index.job_label(job), "job reference")

    def handle_tool_stdout(self, line: str, job: Job) -> DirectiveResult:
        return self._job(line, job)

    def handle_tool_stderr(self, line: str, job: Job) -> DirectiveResult:
        return self._job(line, job)

    def handle_job_metrics(self, line: str, job: Job) -> DirectiveResult:
        return self._job(line, job)

    def handle_job_parameters(self, line: str, job: Job) -> DirectiveResult:
        return self._job(line, job)

    def handle_history_link(self, line: str, history: History) -> DirectiveResult:
        if history.id == self.page_history_id:
            return ("history_link()\n", False)
        return self._drop_unportable(line, "history link")

    # Id-bearing directives pointing at other objects -> dropped with a warning. Their
    # argument-less forms resolve against the invocation, which would silently retarget them.
    def handle_workflow_display(
        self, line: str, stored_workflow: StoredWorkflow, workflow_version: int | None
    ) -> DirectiveResult:
        return self._drop_unportable(line, "workflow display")

    def handle_workflow_image(
        self, line: str, stored_workflow: StoredWorkflow, workflow_version: int | None
    ) -> DirectiveResult:
        return self._drop_unportable(line, "workflow image")

    def handle_workflow_license(self, line: str, stored_workflow: StoredWorkflow) -> DirectiveResult:
        return self._drop_unportable(line, "workflow license")

    def handle_invocation_time(self, line: str, invocation: WorkflowInvocation) -> DirectiveResult:
        return self._drop_unportable(line, "invocation time")

    def handle_invocation_inputs(self, line: str, invocation: WorkflowInvocation) -> DirectiveResult:
        return self._drop_unportable(line, "invocation inputs")

    def handle_invocation_outputs(self, line: str, invocation: WorkflowInvocation) -> DirectiveResult:
        return self._drop_unportable(line, "invocation outputs")

    # Id-less directives pass through unchanged (the line carries no instance id).
    def handle_generate_galaxy_version(self, line: str, galaxy_version: str) -> DirectiveResult:
        return (line, False)

    def handle_generate_time(self, line: str, date: datetime) -> DirectiveResult:
        return (line, False)

    def handle_instance_access_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_resources_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_help_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_support_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_citation_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_citation_bibtex(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_terms_link(self, line: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_instance_organization_link(self, line: str, title: str, url: str) -> DirectiveResult:
        return (line, False)

    def handle_visualization(self, line: str) -> DirectiveResult:
        return (line, False)

    def handle_error(self, container: str, line: str, error: str) -> DirectiveResult:
        self.warnings.append(f"Dropped a [{container}] directive from the report: {error}")
        return ("", True)


def reconcile_report_labels(
    index: ExtractionLabelIndex,
    contents: Iterable[HistoryItem],
    job_refs: Iterable[int],
    icj_refs: Iterable[int],
    suggest: Callable[[HistoryItem], str | None],
    step_name: Callable[[WorkflowStep], str],
) -> list[str]:
    """Label each referenced input/step and expose each referenced tool output, if extracted and unlabeled.

    ``suggest`` names a referenced content item, ``step_name`` a referenced step. Returns a warning for each output exposed here
    that the request had not exposed.
    """
    used = _used_labels(index)
    warnings: list[str] = []

    for content in contents:
        pair = index.step_for_content(content)
        if pair is None:
            continue
        step, output_name = pair
        if step.type in ("data_input", "data_collection_input"):
            if not step.label:
                step.label = _generate_label(suggest(content), used)
        else:
            workflow_output = step.workflow_output_for(output_name)
            if workflow_output is None or not workflow_output.label:
                label = _generate_label(suggest(content) or output_name, used)
                step.create_or_update_workflow_output(output_name=output_name, label=label, uuid=None)
                if workflow_output is None:
                    warnings.append(
                        f"Made history item {content.hid} a workflow output ({label!r}) "
                        "because the notebook report uses it."
                    )

    for job_id in job_refs:
        _label_step(index.job_to_step.get(job_id), used, step_name)
    for icj_id in icj_refs:
        _label_step(index.icj_to_step.get(icj_id), used, step_name)
    return warnings


def _label_step(step: WorkflowStep | None, used: set[str], step_name: Callable[[WorkflowStep], str]) -> None:
    if step is None or step.label:
        return
    step.label = _generate_label(step_name(step), used)


def _tool_display_name(trans: ProvidesHistoryContext, step: WorkflowStep) -> str:
    """The tool's display name (``Filter``, not ``Filter1``), falling back to its short id
    when the tool is not installed here."""
    tool = trans.app.toolbox.get_tool(step.tool_id, tool_version=step.tool_version) if step.tool_id else None
    return (tool.name if tool is not None else None) or _tool_base_name(step)


def _used_labels(index: ExtractionLabelIndex) -> set[str]:
    steps: set[WorkflowStep] = {step for step, _ in index.content_to_step.values()}
    steps.update(index.job_to_step.values())
    steps.update(index.icj_to_step.values())
    used: set[str] = set()
    for step in steps:
        if step.label:
            used.add(step.label)
        for workflow_output in step.workflow_outputs:
            if workflow_output.label:
                used.add(workflow_output.label)
    return used


def _suggested(trans: ProvidesHistoryContext, content: HistoryItem) -> str | None:
    suggested = suggested_output_name(trans, content)
    return suggested.name if suggested else None


def _generate_label(base: str | None, used: set[str]) -> str:
    label = normalize_generated_label(base) or "label"
    candidate = label
    suffix = 2
    while candidate in used:
        suffix_str = f"_{suffix}"
        candidate = label[: MAX_LABEL_LENGTH - len(suffix_str)] + suffix_str
        suffix += 1
    used.add(candidate)
    return candidate


def _tool_base_name(step: WorkflowStep) -> str:
    tool_id = step.tool_id or "step"
    segments = tool_id.split("/")
    return segments[-2] if len(segments) >= 2 else tool_id
