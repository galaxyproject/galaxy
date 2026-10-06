"""Utilities defining "Galaxy Flavored Markdown".

This is an extension of markdown designed to allow rendering Galaxy object
references.

The core "Galaxy Flavored Markdown" format should just reference objects
by encoded IDs - but preprocessing should allow for instance workflow objects
to be referenced relative to the workflow (inputs, outputs, steps, etc..) and
potential history flavor would allow objects to be referenced by HID. This
second idea is unimplemented, it is just an example of the general concept of
context specific processing.
"""

import abc
import base64
import logging
import os
import re
from dataclasses import (
    dataclass,
    field,
)
from datetime import datetime
from html.parser import HTMLParser
from re import Match
from typing import (
    Any,
    Literal,
)

import markdown
import pebble

try:
    import weasyprint
except Exception:
    weasyprint = None

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    InternalServerError,
    MalformedContents,
    ObjectNotFound,
    ServerNotConfiguredForRequest,
)
from galaxy.managers.context import (
    ProvidesAppContext,
    ProvidesHistoryContext,
    ProvidesUserContext,
)
from galaxy.managers.jobs import (
    JobManager,
    summarize_job_metrics,
    summarize_job_parameters,
)
from galaxy.managers.licenses import LicensesManager
from galaxy.model import (
    ImplicitCollectionJobs,
    IoDicts,
    Job,
)
from galaxy.model.item_attrs import get_item_annotation_str
from galaxy.schema import PdfDocumentType
from galaxy.schema.tasks import GeneratePdfDownload
from galaxy.schema.workflows import ContentRef
from galaxy.short_term_storage import (
    ShortTermStorageMonitor,
    storage_context,
)
from galaxy.util import now
from galaxy.util.markdown import literal_via_fence
from galaxy.util.resources import resource_string
from galaxy.util.sanitize_html import sanitize_html
from .markdown_parse import (
    EMBED_DIRECTIVE_REGEX,
    GALAXY_MARKDOWN_FUNCTION_CALL_LINE,
    validate_galaxy_markdown,
)

log = logging.getLogger(__name__)

# Matches galaxy block attributes
ARG_VAL_CAPTURED_REGEX = r"""(?:([\w_\-\|]+)|\"([^\"]+)\"|\'([^\']+)\')"""
OUTPUT_LABEL_PATTERN = re.compile(rf"output=\s*{ARG_VAL_CAPTURED_REGEX}\s*")
INPUT_LABEL_PATTERN = re.compile(rf"input=\s*{ARG_VAL_CAPTURED_REGEX}\s*")
INVOCATION_ID_PATTERN = re.compile(rf"invocation_id=\s*({ARG_VAL_CAPTURED_REGEX})\s*(?:,\s*)?")
STEP_LABEL_PATTERN = re.compile(rf"step=\s*{ARG_VAL_CAPTURED_REGEX}\s*")
PATH_LABEL_PATTERN = re.compile(rf"path=\s*{ARG_VAL_CAPTURED_REGEX}\s*")

# Matches encoded and unencoded ids in galaxy blocks
OBJECT_ID_ARGUMENTS = (
    "history_id",
    "workflow_id",
    "history_dataset_id",
    "history_dataset_collection_id",
    "job_id",
    "implicit_collection_jobs_id",
    "invocation_id",
)
_OBJECT_ID_ARGUMENT_ALTERNATION = "|".join(OBJECT_ID_ARGUMENTS)
UNENCODED_ID_PATTERN = re.compile(rf"({_OBJECT_ID_ARGUMENT_ALTERNATION})=([\d]+)")
ENCODED_ID_PATTERN = re.compile(rf"({_OBJECT_ID_ARGUMENT_ALTERNATION})=([a-z0-9]+)")

# Matches blocks of various types
GALAXY_FENCED_BLOCK = re.compile(r"^```\s*galaxy\s*(.*?)^```", re.MULTILINE | re.DOTALL)
VISUALIZATION_FENCED_BLOCK = re.compile(r"^```\s*visualization+\n\s*(.*?)^```", re.MULTILINE | re.DOTALL)

# Match invocation ids in json blocks
INVOCATION_ID_JSON_PATTERN = re.compile(r'("invocation_id"\s*:\s*)"([^"]*)"')


def process_invocation_ids(f, workflow_markdown: str) -> str:
    """Finds all invocation ids in JSONs inside visualization blocks and applies f to them."""

    def replace_invocation_id(match):
        """Replaces only the invocation_id value while preserving the JSON structure."""
        original_id = match.group(2)
        new_id = f(original_id)
        return f'{match.group(1)}"{new_id}"'

    def process_block(block_match):
        """Processes a matched block and replaces invocation_id inside it."""
        block_content = block_match.group(0)
        return re.sub(INVOCATION_ID_JSON_PATTERN, replace_invocation_id, block_content)

    return re.sub(VISUALIZATION_FENCED_BLOCK, process_block, workflow_markdown)


def ready_galaxy_markdown_for_import(trans: ProvidesAppContext, external_galaxy_markdown):
    """Convert from encoded IDs to decoded numeric IDs for storing in the DB."""

    check_galaxy_markdown(external_galaxy_markdown, internal=False)

    def _remap(container, line):
        object_id = None
        if id_match := re.search(ENCODED_ID_PATTERN, line):
            object_id = id_match.group(2)
            decoded_id = trans.security.decode_id(object_id)
            line = line.replace(id_match.group(), f"{id_match.group(1)}={decoded_id}")
        return (line, False)

    def _remap_embed_container(match):
        object_id: str | None = None

        whole_match = match.group()
        if id_match := re.search(ENCODED_ID_PATTERN, whole_match):
            object_id = id_match.group(2)
            decoded_id = trans.security.decode_id(object_id)
            whole_match = whole_match.replace(id_match.group(), f"{id_match.group(1)}={decoded_id}")

        return whole_match

    internal_markdown = remap_galaxy_markdown_calls(_remap, external_galaxy_markdown)
    internal_markdown = remap_galaxy_markdown_embedded_containers(_remap_embed_container, internal_markdown)
    internal_markdown = process_invocation_ids(trans.security.decode_id, internal_markdown)
    return internal_markdown


class GalaxyInternalMarkdownDirectiveHandler(metaclass=abc.ABCMeta):
    def walk(self, trans: ProvidesHistoryContext, internal_galaxy_markdown):
        export_markdown_raw_embed = self.walk_directives(trans, internal_galaxy_markdown)

        hda_manager = trans.app.hda_manager
        workflow_manager = trans.app.workflow_manager

        def _remap_embed_container(match):
            container = match.group("container")
            object_id: int | None = None
            encoded_id: str | None = None

            for id_match in re.finditer(UNENCODED_ID_PATTERN, match.group()):
                # invocation_id is the context for output/input labels, not the object being embedded
                if id_match.group(1) == "invocation_id" and container != "invocation_time":
                    continue
                object_id = int(id_match.group(2))
                encoded_id = trans.security.encode_id(object_id)
                break

            # If no object_id but has output/input labels, return original match
            # for frontend resolution using the page's invocation context
            if object_id is None:
                if re.search(OUTPUT_LABEL_PATTERN, match.group()) or re.search(INPUT_LABEL_PATTERN, match.group()):
                    return match.group()

            if container == "history_dataset_type":
                _check_object(object_id, match.group(0))
                assert object_id is not None
                hda = hda_manager.get_accessible(object_id, trans.user)
                return hda.extension or "data"
            elif container == "history_dataset_name":
                _check_object(object_id, match.group(0))
                assert object_id is not None
                hda = hda_manager.get_accessible(object_id, trans.user)
                return hda.name or ""
            elif container == "workflow_license":
                _check_object(object_id, match.group(0))
                stored_workflow = workflow_manager.get_stored_accessible_workflow(trans, encoded_id)
                return _workflow_license_as_simple_markdown(stored_workflow)
            elif container == "invocation_time":
                _check_object(object_id, match.group(0))
                assert object_id is not None
                invocation = workflow_manager.get_invocation(trans, object_id)
                return _database_time_to_str(invocation.create_time)
            elif container == "generate_time":
                return now().isoformat()
            elif container == "generate_galaxy_version":
                version = trans.app.config.version_major
                return version
            elif container == "instance_access_link":
                url = trans.app.config.instance_access_url
                return _link_to_markdown(url)
            elif container == "instance_resources_link":
                url = trans.app.config.instance_resource_url
                return _link_to_markdown(url)
            elif container == "instance_help_link":
                url = trans.app.config.helpsite_url
                return _link_to_markdown(url)
            elif container == "instance_support_link":
                url = trans.app.config.support_url
                return _link_to_markdown(url)
            elif container == "instance_citation_link":
                url = trans.app.config.citation_url
                return _link_to_markdown(url)
            elif container == "instance_terms_link":
                url = trans.app.config.terms_url
                return _link_to_markdown(url)
            elif container == "instance_organization_link":
                title = trans.app.config.organization_name
                url = trans.app.config.organization_url
                return _link_to_markdown(url, title)
            elif container == "history_dataset_as_image":
                _check_object(object_id, match.group(0))
                assert object_id is not None
                hda = hda_manager.get_accessible(object_id, trans.user)
                return f"![{hda.name}](gxdatasetasimage://{encoded_id})"
            else:
                raise MalformedContents(f"Unknown embedded Galaxy Markdown directive encountered [{container}].")

        def _remap_embed_container_ids(match):
            object_id: str | None = None

            whole_match = match.group()
            if id_match := re.search(UNENCODED_ID_PATTERN, whole_match):
                object_id = id_match.group(2)
                encoded_id = trans.security.encode_id(object_id)
                whole_match = whole_match.replace(id_match.group(), f"{id_match.group(1)}={encoded_id}")

            return whole_match

        export_markdown = remap_galaxy_markdown_embedded_containers(
            _remap_embed_container_ids, export_markdown_raw_embed
        )
        export_markdown_embed_expanded = remap_galaxy_markdown_embedded_containers(
            _remap_embed_container, export_markdown_raw_embed
        )
        return export_markdown, export_markdown_embed_expanded

    def walk_directives(self, trans: ProvidesHistoryContext, internal_galaxy_markdown: str) -> str:
        """Pass each fenced directive, access-checked, to its handler; return the remapped markdown."""
        hda_manager = trans.app.hda_manager
        history_manager = trans.app.history_manager
        workflow_manager = trans.app.workflow_manager
        # not trans.app.job_manager, which is the job queue manager of the same name
        job_manager = trans.app[JobManager]
        collection_manager = trans.app.dataset_collection_manager

        def _job_for_job_directive(object_type, object_id):
            """Resolve the job a job directive (stdout/stderr/metrics/parameters)
            refers to, by either a job id or an implicit collection jobs id.

            For a map-over (ICJ) the representative job stands in for the step.
            There is no ICJ-level access accessor, so access is enforced by
            running the representative job through ``get_accessible_job``.
            """
            if object_id is None:
                return None
            if object_type == "job_id":
                return job_manager.get_accessible_job(trans, object_id)
            if object_type == "implicit_collection_jobs_id":
                icj = trans.sa_session.get(ImplicitCollectionJobs, object_id)
                if icj is None:
                    raise ObjectNotFound(f"ImplicitCollectionJobs [{object_id}] not found")
                return job_manager.get_accessible_job(trans, icj.representative_job.id)
            return None

        def _remap(container, line):
            line, object_type, object_id, encoded_id = self._encode_line(trans, line)
            rval = None
            if container == "history_link":
                if object_id is not None and object_type == "history_id":
                    history = history_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_history_link(line, history)
            elif container == "history_dataset_display":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_display(line, hda)
            elif container == "history_dataset_link":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_display(line, hda)
            elif container == "history_dataset_index":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_display(line, hda)
            elif container == "history_dataset_embedded":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_embedded(line, hda)
            elif container == "history_dataset_as_image":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_as_image(line, hda)
            elif container == "history_dataset_as_table":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_as_table(line, hda)
            elif container == "history_dataset_peek":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_peek(line, hda)
            elif container == "history_dataset_info":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_info(line, hda)
            elif container == "history_dataset_type":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_type(line, hda)
            elif container == "history_dataset_name":
                if object_id is not None and object_type == "history_dataset_id":
                    hda = hda_manager.get_accessible(object_id, trans.user)
                    rval = self.handle_dataset_name(line, hda)
            elif container == "workflow_display":
                if encoded_id is not None and object_type == "workflow_id":
                    stored_workflow = workflow_manager.get_stored_accessible_workflow(trans, encoded_id)
                    workflow_version_str = _parse_directive_argument_value("workflow_checkpoint", line)
                    workflow_version = None if not workflow_version_str else int(workflow_version_str)
                    rval = self.handle_workflow_display(line, stored_workflow, workflow_version)
            elif container == "workflow_image":
                if encoded_id is not None and object_type == "workflow_id":
                    stored_workflow = workflow_manager.get_stored_accessible_workflow(trans, encoded_id)
                    workflow_version_str = _parse_directive_argument_value("workflow_checkpoint", line)
                    workflow_version = None if not workflow_version_str else int(workflow_version_str)
                    rval = self.handle_workflow_image(line, stored_workflow, workflow_version)
            elif container == "workflow_license":
                if encoded_id is not None and object_type == "workflow_id":
                    stored_workflow = workflow_manager.get_stored_accessible_workflow(trans, encoded_id)
                    rval = self.handle_workflow_license(line, stored_workflow)
            elif container == "history_dataset_collection_display":
                if encoded_id is not None and object_type == "history_dataset_collection_id":
                    hdca = collection_manager.get_dataset_collection_instance(trans, "history", encoded_id)
                    rval = self.handle_dataset_collection_display(line, hdca)
            elif container == "tool_stdout":
                job = _job_for_job_directive(object_type, object_id)
                if job is not None:
                    rval = self.handle_tool_stdout(line, job)
            elif container == "tool_stderr":
                job = _job_for_job_directive(object_type, object_id)
                if job is not None:
                    rval = self.handle_tool_stderr(line, job)
            elif container == "job_parameters":
                job = _job_for_job_directive(object_type, object_id)
                if job is not None:
                    rval = self.handle_job_parameters(line, job)
            elif container == "job_metrics":
                job = _job_for_job_directive(object_type, object_id)
                if job is not None:
                    rval = self.handle_job_metrics(line, job)
            elif container == "generate_galaxy_version":
                version = trans.app.config.version_major
                rval = self.handle_generate_galaxy_version(line, version)
            elif container == "generate_time":
                rval = self.handle_generate_time(line, now())
            elif container == "instance_access_link":
                url = trans.app.config.instance_access_url
                rval = self.handle_instance_access_link(line, url)
            elif container == "instance_resources_link":
                url = trans.app.config.instance_resource_url
                rval = self.handle_instance_resources_link(line, url)
            elif container == "instance_help_link":
                url = trans.app.config.helpsite_url
                rval = self.handle_instance_help_link(line, url)
            elif container == "instance_support_link":
                url = trans.app.config.support_url
                rval = self.handle_instance_support_link(line, url)
            elif container == "instance_citation_link":
                url = trans.app.config.citation_url
                rval = self.handle_instance_citation_link(line, url)
            elif container == "instance_terms_link":
                url = trans.app.config.terms_url
                rval = self.handle_instance_terms_link(line, url)
            elif container == "instance_organization_link":
                title = trans.app.config.organization_name
                url = trans.app.config.organization_url
                rval = self.handle_instance_organization_link(line, title, url)
            elif container == "invocation_inputs":
                if object_id is not None and object_type == "invocation_id":
                    invocation = workflow_manager.get_invocation(
                        trans, object_id, check_ownership=False, check_accessible=True
                    )
                    rval = self.handle_invocation_inputs(line, invocation)
            elif container == "invocation_outputs":
                if object_id is not None and object_type == "invocation_id":
                    invocation = workflow_manager.get_invocation(
                        trans, object_id, check_ownership=False, check_accessible=True
                    )
                    rval = self.handle_invocation_outputs(line, invocation)
            elif container == "invocation_time":
                if object_id is not None and object_type == "invocation_id":
                    invocation = workflow_manager.get_invocation(
                        trans, object_id, check_ownership=False, check_accessible=True
                    )
                    rval = self.handle_invocation_time(line, invocation)
            elif container == "visualization":
                rval = self.handle_visualization(line)
            else:
                raise MalformedContents(f"Unknown Galaxy Markdown directive encountered [{container}].")
            if rval is not None:
                return rval
            else:
                return (line, False)

        def _remap_container(container, line):
            try:
                return _remap(container, line)
            except Exception as e:
                line, *_ = self._encode_line(trans, line)
                return self.handle_error(container, line, str(e))

        return remap_galaxy_markdown_calls(_remap_container, internal_galaxy_markdown)

    def _encode_line(self, trans: ProvidesAppContext, line):
        object_type = None
        object_id = None
        encoded_id = None
        if id_match := re.search(UNENCODED_ID_PATTERN, line):
            object_type = id_match.group(1)
            object_id = int(id_match.group(2))
            encoded_id = trans.security.encode_id(object_id)
            line = line.replace(id_match.group(), f"{object_type}={encoded_id}")
        return line, object_type, object_id, encoded_id

    @abc.abstractmethod
    def handle_history_link(self, line, history):
        pass

    @abc.abstractmethod
    def handle_dataset_display(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_as_image(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_as_table(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_peek(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_embedded(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_info(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_name(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_dataset_type(self, line, hda):
        pass

    @abc.abstractmethod
    def handle_workflow_display(self, line, stored_workflow, workflow_version: int | None):
        pass

    @abc.abstractmethod
    def handle_workflow_image(self, line, stored_workflow, workflow_version: int | None):
        pass

    @abc.abstractmethod
    def handle_workflow_license(self, line, stored_workflow):
        pass

    @abc.abstractmethod
    def handle_dataset_collection_display(self, line, hdca):
        pass

    @abc.abstractmethod
    def handle_tool_stdout(self, line, job):
        pass

    @abc.abstractmethod
    def handle_tool_stderr(self, line, job):
        pass

    @abc.abstractmethod
    def handle_job_metrics(self, line, job):
        pass

    @abc.abstractmethod
    def handle_job_parameters(self, line, job):
        pass

    @abc.abstractmethod
    def handle_generate_galaxy_version(self, line, galaxy_version):
        pass

    @abc.abstractmethod
    def handle_generate_time(self, line, date):
        pass

    @abc.abstractmethod
    def handle_instance_access_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_resources_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_help_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_support_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_citation_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_terms_link(self, line, url):
        pass

    @abc.abstractmethod
    def handle_instance_organization_link(self, line, title, url):
        pass

    @abc.abstractmethod
    def handle_invocation_time(self, line, invocation):
        pass

    @abc.abstractmethod
    def handle_invocation_inputs(self, line, invocation):
        pass

    @abc.abstractmethod
    def handle_invocation_outputs(self, line, invocation):
        pass

    @abc.abstractmethod
    def handle_visualization(self, line):
        pass

    @abc.abstractmethod
    def handle_error(self, container, line, error):
        pass


class ReadyForExportMarkdownDirectiveHandler(GalaxyInternalMarkdownDirectiveHandler):
    def __init__(self, trans: ProvidesHistoryContext, extra_rendering_data=None):
        extra_rendering_data = extra_rendering_data if extra_rendering_data is not None else {}
        self.trans = trans
        self.extra_rendering_data = extra_rendering_data

    # Object directives are no-ops: the client resolves objects live and PDF/HTML export
    # renders inline via ToBasicMarkdownDirectiveHandler, so nothing is baked into
    # extra_rendering_data. Spelled out (not defaulted) so each new directive is considered here.
    def handle_dataset_display(self, line, hda):
        pass

    def handle_dataset_embedded(self, line, hda):
        pass

    def handle_dataset_peek(self, line, hda):
        pass

    def handle_dataset_info(self, line, hda):
        pass

    def handle_workflow_display(self, line, stored_workflow, workflow_version: int | None):
        pass

    def handle_workflow_image(self, line, stored_workflow, workflow_version: int | None):
        pass

    def handle_workflow_license(self, line, stored_workflow):
        pass

    def handle_dataset_collection_display(self, line, hdca):
        pass

    def handle_tool_stdout(self, line, job):
        pass

    def handle_tool_stderr(self, line, job):
        pass

    def handle_history_link(self, line, history):
        pass

    def handle_dataset_as_image(self, line, hda):
        pass

    def handle_dataset_as_table(self, line, hda):
        pass

    def handle_job_metrics(self, line, job):
        pass

    def handle_job_parameters(self, line, job):
        pass

    def handle_generate_galaxy_version(self, line, generate_version):
        pass

    def handle_generate_time(self, line, generate_time):
        pass

    def handle_instance_access_link(self, line, url):
        pass

    def handle_instance_resources_link(self, line, url):
        pass

    def handle_instance_help_link(self, line, url):
        pass

    def handle_instance_support_link(self, line, url):
        pass

    def handle_instance_citation_link(self, line, url):
        pass

    def handle_instance_terms_link(self, line, url):
        pass

    def handle_instance_organization_link(self, line, title, url):
        pass

    def handle_invocation_time(self, line, invocation):
        pass

    def handle_invocation_inputs(self, line, invocation):
        pass

    def handle_invocation_outputs(self, line, invocation):
        pass

    def handle_visualization(self, line):
        pass

    def handle_dataset_type(self, line, hda):
        pass

    def handle_dataset_name(self, line, hda):
        pass

    def handle_error(self, container, line, error):
        if "errors" not in self.extra_rendering_data:
            self.extra_rendering_data["errors"] = []
        self.extra_rendering_data["errors"].append(
            {
                "error": error,
                "line": line,
                "container": container,
            }
        )
        return (line, False)


def ready_galaxy_markdown_for_export(trans: ProvidesHistoryContext, internal_galaxy_markdown):
    """Fill in details needed to render Galaxy flavored markdown.

    Take it from a minimal internal version to an externally render-able version
    with more details populated and actual IDs replaced with encoded IDs to render
    external links. Return expanded markdown and extra data useful for rendering
    custom container tags.
    """
    extra_rendering_data = {
        "generate_time": now().isoformat(),
        "generate_version": trans.app.config.version_major,
    }

    # Walk Galaxy directives inside the Galaxy Markdown and collect dict-ified data
    # needed to render this efficiently.
    directive_handler = ReadyForExportMarkdownDirectiveHandler(trans, extra_rendering_data)
    export_markdown, export_markdown_embed_expanded = directive_handler.walk(trans, internal_galaxy_markdown)
    export_markdown = process_invocation_ids(lambda value: trans.security.encode_id(int(value)), export_markdown)
    return export_markdown, export_markdown_embed_expanded, extra_rendering_data


@dataclass
class ReferencedContent:
    """Datasets/collections a piece of Galaxy markdown points at, in document order.

    Refs are deduped and already access-checked (the walk resolves each via the
    hda/collection manager). Stale or inaccessible references are skipped and noted
    in ``warnings`` rather than raising.
    """

    refs: list[ContentRef] = field(default_factory=list)
    job_refs: list[int] = field(default_factory=list)
    icj_refs: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def _record(self, ref: ContentRef) -> None:
        if ref not in self.refs:
            self.refs.append(ref)

    def _record_job(self, job_id: int) -> None:
        if job_id not in self.job_refs:
            self.job_refs.append(job_id)

    def _record_icj(self, icj_id: int) -> None:
        if icj_id not in self.icj_refs:
            self.icj_refs.append(icj_id)


class _ReferencedContentCollector(GalaxyInternalMarkdownDirectiveHandler):
    """Collect the HDA/HDCA ids referenced by Galaxy markdown directives.

    Reuses the directive-walk taxonomy and per-item access checks of
    ``GalaxyInternalMarkdownDirectiveHandler`` instead of regex. Only the dataset
    directives and ``handle_error`` carry behavior; everything else is a no-op.
    """

    def __init__(self):
        self.content = ReferencedContent()

    def _record_hda(self, hda) -> None:
        self.content._record(("hda", hda.id))

    def handle_dataset_display(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_as_image(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_as_table(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_peek(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_embedded(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_info(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_name(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_type(self, line, hda):
        self._record_hda(hda)

    def handle_dataset_collection_display(self, line, hdca):
        self.content._record(("hdca", hdca.id))

    def handle_error(self, container, line, error):
        self.content.warnings.append(f"Skipped a [{container}] reference while scanning the page: {error}")
        return (line, False)

    # The remaining handlers no-op: they reference no dataset content. Spelled out (not defaulted)
    # so a new content-bearing directive must decide whether to seed it rather than be dropped.
    def handle_history_link(self, line, history):
        pass

    def handle_workflow_display(self, line, stored_workflow, workflow_version: int | None):
        pass

    def handle_workflow_image(self, line, stored_workflow, workflow_version: int | None):
        pass

    def handle_workflow_license(self, line, stored_workflow):
        pass

    def _record_job(self, job) -> None:
        """Seed the job a directive references, folding an element job to its ICJ.

        The collector holds the resolved (representative) job, so it decides
        job-vs-ICJ here at the directive boundary: a job in an implicit collection
        is recorded as its ICJ id (a map-over step), a plain job as its job id.
        """
        if (icj_assoc := job.implicit_collection_jobs_association) is not None:
            self.content._record_icj(icj_assoc.implicit_collection_jobs_id)
        else:
            self.content._record_job(job.id)

    def handle_tool_stdout(self, line, job):
        self._record_job(job)

    def handle_tool_stderr(self, line, job):
        self._record_job(job)

    def handle_job_metrics(self, line, job):
        self._record_job(job)

    def handle_job_parameters(self, line, job):
        self._record_job(job)

    def handle_generate_galaxy_version(self, line, galaxy_version):
        pass

    def handle_generate_time(self, line, date):
        pass

    def handle_instance_access_link(self, line, url):
        pass

    def handle_instance_resources_link(self, line, url):
        pass

    def handle_instance_help_link(self, line, url):
        pass

    def handle_instance_support_link(self, line, url):
        pass

    def handle_instance_citation_link(self, line, url):
        pass

    def handle_instance_citation_bibtex(self, line, url):
        pass

    def handle_instance_terms_link(self, line, url):
        pass

    def handle_instance_organization_link(self, line, title, url):
        pass

    def handle_invocation_time(self, line, invocation):
        pass

    def handle_invocation_inputs(self, line, invocation):
        pass

    def handle_invocation_outputs(self, line, invocation):
        pass

    def handle_visualization(self, line):
        pass


def referenced_content_ids(trans: ProvidesHistoryContext, internal_galaxy_markdown: str) -> ReferencedContent:
    """Return the datasets/collections referenced by internal Galaxy markdown.

    Runs only the directive-dispatch pass (skips the export embed passes); the ids
    are recorded as a side effect of the access-checked directive walk.
    """
    collector = _ReferencedContentCollector()
    collector.walk_directives(trans, internal_galaxy_markdown)
    return collector.content


class ToBasicMarkdownDirectiveHandler(GalaxyInternalMarkdownDirectiveHandler):
    def __init__(self, trans: ProvidesHistoryContext):
        self.trans = trans

    def _format_printable_time(self, time):
        return time.strftime("%Y-%m-%d, %H:%M:%S UTC")

    def handle_dataset_display(self, line, hda):
        name = hda.name or ""
        markdown = "---\n"
        markdown += f"**Dataset:** {name}\n\n"
        markdown += self._display_dataset_content(hda)
        markdown += "\n---\n"
        return (markdown, True)

    def handle_dataset_embedded(self, line, hda):
        datatype = hda.datatype
        markdown = ""
        # subtly different than below since no Contents: prefix and new lines and such.
        if datatype is None:
            markdown += "*cannot display - cannot format unknown datatype*\n\n"
        else:
            markdown += datatype.display_as_markdown(hda)
        return (markdown, True)

    def _display_dataset_content(self, hda, header="Contents"):
        datatype = hda.datatype
        markdown = ""
        if datatype is None:
            markdown += f"**{header}:** *cannot display - cannot format unknown datatype*\n\n"
        else:
            markdown += f"**{header}:**\n"
            markdown += datatype.display_as_markdown(hda)
        return markdown

    def handle_dataset_as_image(self, line, hda):
        dataset = hda.dataset
        name = hda.name or ""

        if path_match := re.search(PATH_LABEL_PATTERN, line):
            filepath = path_match.group(2)
            file = os.path.join(hda.extra_files_path, filepath)
        else:
            file = dataset.get_file_name()

        with open(file, "rb") as f:
            image_data = f.read()
        rval = (self._embed_image(name, "png", image_data), True)
        return rval

    def _embed_image(self, name: str, image_type: str, image_data: bytes):
        base64_image_data = base64.b64encode(image_data).decode("utf-8")
        return f"![{name}](data:image/{image_type};base64,{base64_image_data})"

    def handle_dataset_as_table(self, line, hda):
        # TODO: this form of the rendering doesn't do anything special with advanced
        # options yet but could easily be modified in the future. show_column_headers,
        # compact, title, and footer should be handled in here to bring the PDF and the
        # web rendering closer.
        rval = self.handle_dataset_embedded(line, hda)
        return rval

    def handle_history_link(self, line, history):
        if history:
            content = literal_via_fence(history.name)
        else:
            content = "*No History available*"
        return (content, True)

    def handle_dataset_peek(self, line, hda):
        if hda.peek:
            content = literal_via_fence(hda.peek)
        else:
            content = "*No Dataset Peek Available*"
        return (content, True)

    def handle_dataset_info(self, line, hda):
        if hda.info:
            content = literal_via_fence(hda.info)
        else:
            content = "*No Dataset Info Available*"
        return (content, True)

    def handle_workflow_display(self, line, stored_workflow, workflow_version: int | None):
        # simple markdown
        markdown = "---\n"
        markdown += f"**Workflow:** {stored_workflow.name}\n\n"
        markdown += "**Steps:**\n\n"
        markdown += "|Step|Annotation|\n"
        markdown += "|----|----------|\n"
        # Pass two should add tool information, labels, etc.. but
        # it requires module_injector and such.
        workflow = stored_workflow.get_internal_version(workflow_version)
        for order_index, step in enumerate(workflow.steps):
            annotation = get_item_annotation_str(self.trans.sa_session, self.trans.user, step) or ""
            markdown += "|{}|{}|\n".format(step.label or f"Step {order_index + 1}", annotation)
        markdown += "\n---\n"
        return (markdown, True)

    def handle_workflow_license(self, line, stored_workflow):
        markdown = _workflow_license_as_simple_markdown(stored_workflow)
        return (f"\n\n{markdown}\n\n", True)

    def handle_workflow_image(self, line, stored_workflow, workflow_version: int | None):
        workflow_manager = self.trans.app.workflow_manager
        workflow = stored_workflow.get_internal_version(workflow_version)
        image_data = workflow_manager.get_workflow_svg(self.trans, workflow, for_embed=True)
        rval = (self._embed_image("Workflow", "svg+xml", image_data), True)
        return rval

    def handle_dataset_collection_display(self, line, hdca):
        name = hdca.name or ""
        # put it in a list to hack around no nonlocal on Python 2.
        markdown_wrapper = [f"**Dataset Collection:** {name}\n\n"]

        def walk_elements(collection, element_prefix=""):
            if ":" in collection.collection_type:
                for element in collection.elements:
                    walk_elements(element.child_collection, f"{element_prefix + element.element_identifier}:")
            else:
                for element in collection.elements:
                    markdown_wrapper[0] += f"**Element:** {element_prefix}{element.element_identifier}\n\n"
                    markdown_wrapper[0] += self._display_dataset_content(element.hda, header="Element Contents")

        walk_elements(hdca.collection)
        markdown = f"---\n{markdown_wrapper[0]}\n---\n"
        return (markdown, True)

    def _mapped_job_note(self, job):
        """When ``job`` stands in for a map-over (ICJ) step, a note that the
        rendered data is one representative element, not the whole map."""
        icj_assoc = job.implicit_collection_jobs_association
        if icj_assoc is None:
            return ""
        count = len(icj_assoc.implicit_collection_jobs.job_list)
        return f"*Representative job of {count} mapped jobs.*\n\n"

    def handle_tool_stdout(self, line, job):
        stdout = job.tool_stdout or "*No Standard Output Available*"
        return (f"{self._mapped_job_note(job)}**Standard Output:** {stdout}", True)

    def handle_tool_stderr(self, line, job):
        stderr = job.tool_stderr or "*No Standard Error Available*"
        return (f"{self._mapped_job_note(job)}**Standard Error:** {stderr}", True)

    def handle_job_metrics(self, line, job):
        job_metrics = summarize_job_metrics(self.trans, job)
        metrics_by_plugin: dict[str, dict[str, Any]] = {}
        for job_metric in job_metrics:
            plugin = job_metric["plugin"]
            if plugin not in metrics_by_plugin:
                metrics_by_plugin[plugin] = {}
            metrics_by_plugin[plugin][job_metric["title"]] = job_metric["value"]
        markdown = self._mapped_job_note(job)
        for metric_plugin, metrics_for_plugin in metrics_by_plugin.items():
            markdown += f"**{metric_plugin}**\n\n"
            markdown += "|   |   |\n|---|--|\n"
            for title, value in metrics_for_plugin.items():
                markdown += f"| {title} | {value} |\n"
        return (markdown, True)

    def handle_job_parameters(self, line, job: Job):
        markdown = self._mapped_job_note(job)
        markdown += """
| Input Parameter | Value |
|-----------------|-------|
"""
        parameters = summarize_job_parameters(self.trans, job)["parameters"]
        for parameter in parameters:
            markdown += "| "
            depth = parameter["depth"]
            if depth > 1:
                markdown += f"{'>' * (parameter['depth'] - 1)} "
            markdown += parameter["text"]
            markdown += " | "
            value = parameter["value"]
            if isinstance(value, list):
                markdown += ", ".join(f"{p['hid']}: {p['name']}" for p in value)
            else:
                markdown += value
            markdown += " |\n"

        return (markdown, True)

    def handle_generate_galaxy_version(self, line, generate_version):
        if generate_version:
            content = literal_via_fence(generate_version)
        else:
            content = "*No Galaxy Version Available*"
        return (content, True)

    def handle_generate_time(self, line, generate_time):
        content = literal_via_fence(self._format_printable_time(generate_time))
        return (content, True)

    def handle_instance_access_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_resources_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_help_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_support_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_citation_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_terms_link(self, line, url):
        return self._handle_link(url)

    def handle_instance_organization_link(self, line, title, url):
        return self._handle_link(url, title)

    def _handle_link(self, url, title=None):
        content = _link_to_markdown(url, title)
        return (content, True)

    def handle_invocation_time(self, line, invocation):
        content = literal_via_fence(self._format_printable_time(invocation.create_time))
        return (content, True)

    def handle_invocation_inputs(self, line, invocation):
        return ("*Invocation inputs not implemented*", True)

    def handle_invocation_outputs(self, line, invocation):
        return ("*Invocation outputs not implemented*", True)

    def handle_visualization(self, line):
        return ("*Visualization inputs not implemented*", True)

    def handle_dataset_name(self, line, hda):
        if hda.name:
            content = literal_via_fence(hda.name)
        else:
            content = "*No Dataset Name Available*"
        return (content, True)

    def handle_dataset_type(self, line, hda):
        if hda.ext:
            content = literal_via_fence(hda.ext)
        else:
            content = "*No Dataset Type Available*"
        return (content, True)

    def handle_error(self, container, line, error):
        return (line, False)


def to_basic_markdown(trans: ProvidesHistoryContext, internal_galaxy_markdown: str) -> str:
    """Replace Galaxy Markdown extensions with plain Markdown for PDF/HTML export."""
    directive_handler = ToBasicMarkdownDirectiveHandler(trans)
    resolved_invocations_markdown = resolve_invocation_markdown(trans, internal_galaxy_markdown)
    _, plain_markdown = directive_handler.walk(trans, resolved_invocations_markdown)
    return plain_markdown


def to_html(basic_markdown: str) -> str:
    # Allow data: urls so we can embed images.
    html = sanitize_html(markdown.markdown(basic_markdown, extensions=["tables"]), allow_data_urls=True)
    return html


class _HtmlToPlainText(HTMLParser):
    """Turn the HTML that ``to_html`` produces into readable plain text.

    Links become ``text (URL)``, list items ``- item`` (or ``1. item``), table
    cells are joined with ``|`` and emphasis and code markers are dropped.
    """

    _BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "table", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out = ""
        # One entry per open list: None for <ul>, the next item number for <ol>.
        self._lists: list[int | None] = []
        # href and start offset in self._out of each open <a>.
        self._links: list[tuple[str | None, int]] = []
        self._cells_in_row = 0
        # Depth of open <pre> and <code>, whose text keeps its whitespace.
        self._pre = 0

    def _break(self, newlines: int) -> None:
        """End the current line, leaving at least ``newlines`` newlines (none at the start)."""
        self._out = self._out.rstrip(" ")
        if self._out:
            missing = newlines - (len(self._out) - len(self._out.rstrip("\n")))
            self._out += "\n" * max(missing, 0)

    def _after_whitespace(self) -> bool:
        return not self._out or self._out.endswith(("\n", " "))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("ul", "ol"):
            self._break(1 if self._lists else 2)
            start = dict(attrs).get("start") or "1"
            self._lists.append(None if tag == "ul" else int(start) if start.isdecimal() else 1)
        elif tag == "li":
            self._break(1)
            marker = "- "
            if self._lists and self._lists[-1] is not None:
                marker = f"{self._lists[-1]}. "
                self._lists[-1] += 1
            self._out += "  " * max(len(self._lists) - 1, 0) + marker
        elif tag == "p" and self._in_fresh_item():
            pass  # A "loose" list wraps item text in <p>, keep it on the marker's line.
        elif tag in self._BLOCK_TAGS:
            self._break(2)
            if tag == "pre":
                self._pre += 1
            elif tag == "hr":
                self._out += "---"
                self._break(2)
        elif tag == "code":
            self._pre += 1
        elif tag == "br":
            self._out += "\n"
        elif tag == "tr":
            self._break(1)
            self._cells_in_row = 0
        elif tag in ("td", "th"):
            if self._cells_in_row:
                self._out = self._out.rstrip(" \n") + " | "
            self._cells_in_row += 1
        elif tag == "a":
            self._links.append((dict(attrs).get("href"), len(self._out)))
        elif tag == "img":
            attributes = dict(attrs)
            alt = (attributes.get("alt") or "").strip()
            src = attributes.get("src") or ""
            if src.startswith("data:"):
                src = ""
            self._out += f"{alt} ({src})" if alt and src else alt or src

    def _in_fresh_item(self) -> bool:
        line = self._out[self._out.rfind("\n") + 1 :]
        return bool(self._lists) and bool(re.fullmatch(r" *(-|\d+\.) ", line))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("ul", "ol"):
            if self._lists:
                self._lists.pop()
            self._break(1 if self._lists else 2)
        elif tag == "li":
            self._break(1)
        elif tag == "p" and self._lists:
            self._break(1)
        elif tag in self._BLOCK_TAGS:
            if tag == "pre":
                self._pre = max(self._pre - 1, 0)
            self._break(2)
        elif tag == "code":
            self._pre = max(self._pre - 1, 0)
        elif tag == "a" and self._links:
            href, start = self._links.pop()
            text = self._out[start:].strip()
            if href and not href.startswith("data:") and href not in (text, f"mailto:{text}"):
                self._out += f" ({href})" if text else href

    def handle_data(self, data: str) -> None:
        if not self._pre:
            # A line break inside a block stays a line break, other whitespace collapses to a space.
            data = re.sub(r"[^\S\n]+", " ", data)
            data = re.sub(r" ?\n[ \n]*", "\n", data)
            if self._after_whitespace():
                data = data.lstrip(" \n")
        self._out += data

    def get_text(self) -> str:
        lines = (line.rstrip() for line in self._out.splitlines())
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


def to_plain_text(basic_markdown: str) -> str:
    """Render basic Markdown as plain text, e.g. for the text/plain part of an email."""
    parser = _HtmlToPlainText()
    parser.feed(to_html(basic_markdown))
    parser.close()
    return parser.get_text()


def _require_data_url(url: str) -> None:
    if not url.startswith("data:"):
        raise ValueError(f"Refusing to fetch non-data URL during PDF export: {url[:100]}")


def _data_url_only_fetcher(url, *args, **kwargs):
    """WeasyPrint url_fetcher that only resolves data: URLs."""
    _require_data_url(url)
    return weasyprint.default_url_fetcher(url, *args, **kwargs)


if weasyprint is not None and hasattr(weasyprint, "URLFetcher"):

    class _DataUrlOnlyURLFetcher(weasyprint.URLFetcher):  # type: ignore[misc]
        """WeasyPrint URLFetcher that only resolves data: URLs."""

        # Check the scheme ourselves: allowed_protocols=["data"] rejects data: URLs on WeasyPrint 68.0.
        def fetch(self, url, headers=None):
            _require_data_url(url)
            return super().fetch(url, headers)


def _pdf_url_fetcher():
    """Return a WeasyPrint url_fetcher that only resolves data: URLs."""
    # Newer WeasyPrint replaced default_url_fetcher with the URLFetcher class.
    if hasattr(weasyprint, "URLFetcher"):
        return _DataUrlOnlyURLFetcher()
    return _data_url_only_fetcher


def to_pdf_raw(basic_markdown: str, css_paths: list[str] | None = None) -> bytes:
    """Convert RAW markdown with specified CSS paths into bytes of a PDF."""
    css_paths = css_paths or []
    url_fetcher = _pdf_url_fetcher()
    # No base_url, so relative URLs never resolve against the local filesystem.
    html = weasyprint.HTML(string=to_html(basic_markdown), url_fetcher=url_fetcher)
    stylesheets = [
        weasyprint.CSS(string=resource_string(__name__, "markdown_export_base.css"), url_fetcher=url_fetcher)
    ]
    for css_path in css_paths:
        with open(css_path) as f:
            css_content = f.read()
        stylesheets.append(weasyprint.CSS(string=css_content, url_fetcher=url_fetcher))
    return html.write_pdf(stylesheets=stylesheets)


def weasyprint_available() -> bool:
    return weasyprint is not None


def check_can_convert_to_pdf_or_raise():
    """Checks if the HTML to PDF converter is available."""
    if not weasyprint_available():
        raise ServerNotConfiguredForRequest("PDF conversion service not available.")


def internal_galaxy_markdown_to_pdf(
    trans: ProvidesHistoryContext, internal_galaxy_markdown: str, document_type: PdfDocumentType
) -> bytes:
    check_can_convert_to_pdf_or_raise()
    basic_markdown = to_basic_markdown(trans, internal_galaxy_markdown)
    config = trans.app.config
    return to_branded_pdf(basic_markdown, document_type, config)


def generate_branded_pdf(
    request: GeneratePdfDownload,
    config: GalaxyAppConfiguration,
    short_term_storage_monitor: ShortTermStorageMonitor,
    render_pool: pebble.ProcessPool | None = None,
):
    """Render the request's PDF into its short term storage target.

    With a ``render_pool`` the render runs in a pool process that is terminated after
    ``config.markdown_export_pdf_timeout`` seconds; without one it runs in this process
    with no time limit.
    """
    with storage_context(request.short_term_storage_request_id, short_term_storage_monitor) as target:
        branded_markdown, css_paths = branded_markdown_and_css_paths(
            request.basic_markdown, request.document_type, config
        )
        if render_pool is None:
            write_pdf(branded_markdown, css_paths, target.path)
        else:
            _write_pdf_in_pool(
                render_pool, config.markdown_export_pdf_timeout, branded_markdown, css_paths, target.path
            )


def _write_pdf_in_pool(
    render_pool: pebble.ProcessPool, timeout: int, branded_markdown: str, css_paths: list[str], path: str
) -> None:
    future = render_pool.submit(write_pdf, timeout or None, branded_markdown, css_paths, path)
    try:
        future.result()
    except TimeoutError:
        raise InternalServerError(
            f"Rendering the PDF did not finish within the configured limit of {timeout} seconds. "
            "A Galaxy administrator can raise the limit with the markdown_export_pdf_timeout option."
        )
    except pebble.ProcessExpired as e:
        raise InternalServerError(f"The process rendering the PDF exited unexpectedly ({e}).")


def write_pdf(branded_markdown: str, css_paths: list[str], path: str) -> None:
    with open(path, "wb") as f:
        f.write(to_pdf_raw(branded_markdown, css_paths=css_paths))


def branded_markdown_and_css_paths(
    basic_markdown: str, document_type: PdfDocumentType, config: GalaxyAppConfiguration
) -> tuple[str, list[str]]:
    document_type_prologue = getattr(config, f"markdown_export_prologue_{document_type}s", "") or ""
    document_type_epilogue = getattr(config, f"markdown_export_epilogue_{document_type}s", "") or ""
    general_prologue = config.markdown_export_prologue or ""
    general_epilogue = config.markdown_export_epilogue or ""
    effective_prologue = document_type_prologue or general_prologue
    effective_epilogue = document_type_epilogue or general_epilogue
    branded_markdown = effective_prologue + basic_markdown + effective_epilogue
    css_paths = []
    general_css_path = config.markdown_export_css
    document_type_css_path = getattr(config, f"markdown_export_css_{document_type}s", None)
    if general_css_path and os.path.exists(general_css_path):
        css_paths.append(general_css_path)
    if document_type_css_path and os.path.exists(document_type_css_path):
        css_paths.append(document_type_css_path)
    return branded_markdown, css_paths


def to_branded_pdf(basic_markdown: str, document_type: PdfDocumentType, config: GalaxyAppConfiguration) -> bytes:
    branded_markdown, css_paths = branded_markdown_and_css_paths(basic_markdown, document_type, config)
    return to_pdf_raw(branded_markdown, css_paths=css_paths)


def populate_invocation_markdown(trans: ProvidesHistoryContext, invocation, workflow_markdown):
    """
    Resolve invocation objects to convert markdown to 'internal' representation.

    Add the invocation_id to the relevant attributes where required.
    Avoid making irreversible changes to the markdown, as this could compromise the interchangeability between
    workflow reports and pages. In future updates, the `invocation_id` may be migrated from the markdown to a
    dedicated database relationship column for better management.

    Specifically:
    - Convert references to abstract workflow parts into attributes that include invocation-specific
    details, such as invocation_id. For example:
        - `output=name` becomes `invocation_id=<id>, output=name`
        - `input=name` becomes `invocation_id=<id>, input=name`
        - `step=name` becomes `invocation_id=<id>, step=name `

    Additionally, expand/convert workflow invocation-specific container sections into their
    corresponding Galaxy markdown representations. These sections include:
    - invocation_inputs
    - invocation_outputs
    - invocation_workflow
    """

    def _remap(container, line):
        invocation_id_match = re.search(INVOCATION_ID_PATTERN, line)
        if not invocation_id_match:
            for instance_directive in [
                "history_link",
                "invocation_inputs",
                "invocation_outputs",
                "invocation_time",
                "workflow_display",
                "workflow_image",
                "workflow_license",
            ]:
                if container == instance_directive:
                    return (
                        f"{instance_directive}(invocation_id={invocation.id})\n",
                        False,
                    )

            output_match = re.search(OUTPUT_LABEL_PATTERN, line)
            input_match = re.search(INPUT_LABEL_PATTERN, line)
            step_match = re.search(STEP_LABEL_PATTERN, line)
            if input_match or output_match or step_match:
                line = line.replace(f"{container}(", f"{container}(invocation_id={invocation.id}, ")

        return (line, False)

    def _remap_embed_container(match):
        """Add invocation_id to inline/embedded directives that have output/input labels."""
        whole_match = match.group()
        invocation_id_match = re.search(INVOCATION_ID_PATTERN, whole_match)
        if invocation_id_match:
            # Already has invocation_id
            return whole_match

        output_match = re.search(OUTPUT_LABEL_PATTERN, whole_match)
        input_match = re.search(INPUT_LABEL_PATTERN, whole_match)
        if output_match or input_match:
            # Add invocation_id to the directive
            container = match.group("container")
            whole_match = whole_match.replace(f"{container}(", f"{container}(invocation_id={invocation.id}, ")

        return whole_match

    galaxy_markdown = remap_galaxy_markdown_calls(_remap, workflow_markdown)
    galaxy_markdown = remap_galaxy_markdown_embedded_containers(_remap_embed_container, galaxy_markdown)
    galaxy_markdown = process_invocation_ids(lambda _: invocation.id, galaxy_markdown)
    return galaxy_markdown


def resolve_invocation_markdown(trans: ProvidesUserContext, workflow_markdown):
    """Resolve invocation objects to convert markdown to 'internal' representation.

    Replace references to abstract workflow parts with actual galaxy object IDs corresponding
    to the actual executed workflow. For instance:

        convert output=name -to- history_dataset_id=<id> | history_dataset_collection_id=<id>
        convert input=name -to- history_dataset_id=<id> | history_dataset_collection_id=<id>
        convert step=name -to- job_id=<id>

    Also expand/convert workflow invocation specific container sections into actual Galaxy
    markdown - these containers include: invocation_inputs, invocation_outputs, invocation_workflow.
    Hopefully this list will be expanded to include invocation_qc and step_output.
    """

    def get_invocation(trans: ProvidesUserContext, line):
        workflow_manager = trans.app.workflow_manager
        if invocation_id_match := re.search(INVOCATION_ID_PATTERN, line):
            invocation_id = int(invocation_id_match.group(1))
            invocation = workflow_manager.get_invocation(
                trans, invocation_id, check_ownership=False, check_accessible=True
            )
            return invocation
        else:
            return None

    def _remap(container, line):
        invocation = get_invocation(trans, line)
        if invocation is None:
            return line, False

        if container == "invocation_outputs":
            section_markdown = ""
            for output_assoc in invocation.output_associations:
                if output_assoc.workflow_output.label:
                    if output_assoc.history_content_type == "dataset":
                        section_markdown += (
                            f"#### Output Dataset: {output_assoc.workflow_output.label}\n"
                            "```galaxy\n"
                            f'history_dataset_display(output="{output_assoc.workflow_output.label}")\n'
                            "```\n"
                        )
                    else:
                        section_markdown += (
                            f"#### Output Dataset Collection: {output_assoc.workflow_output.label}\n"
                            "```galaxy\n"
                            f'history_dataset_collection_display(output="{output_assoc.workflow_output.label}")\n'
                            "```\n"
                        )
            return section_markdown, True
        elif container == "invocation_inputs":
            section_markdown = ""
            for input_assoc in invocation.input_associations:
                if input_assoc.workflow_step.label:
                    if input_assoc.history_content_type == "dataset":
                        section_markdown += (
                            f"#### Input Dataset: {input_assoc.workflow_step.label}\n"
                            "```galaxy\n"
                            f'history_dataset_display(input="{input_assoc.workflow_step.label}")\n'
                            "```\n"
                        )
                    else:
                        section_markdown += (
                            f"#### Input Dataset Collection: {input_assoc.workflow_step.label}\n"
                            "```galaxy\n"
                            f"history_dataset_collection_display(input={input_assoc.workflow_step.label})\n"
                            "```\n"
                        )
            return section_markdown, True
        elif container == "invocation_time":
            return (f"invocation_time(invocation_id={invocation.id})\n", False)
        elif container == "history_link":
            return (f"history_link(history_id={invocation.history.id})\n", False)
        elif container == "workflow_license":
            stored_workflow_id = invocation.workflow.stored_workflow.id
            return (
                f"workflow_license(workflow_id={stored_workflow_id})\n",
                False,
            )
        elif container in ["workflow_display", "workflow_image"]:
            stored_workflow_id = invocation.workflow.stored_workflow.id
            workflow_version = invocation.workflow.version
            return (
                f"{container}(workflow_id={stored_workflow_id}, workflow_checkpoint={workflow_version})\n",
                False,
            )

        ref_object_type = None
        invocation_id_match = re.search(INVOCATION_ID_PATTERN, line)
        output_match = re.search(OUTPUT_LABEL_PATTERN, line)
        input_match = re.search(INPUT_LABEL_PATTERN, line)
        step_match = re.search(STEP_LABEL_PATTERN, line)

        def find_non_empty_group(match):
            for group in match.groups():
                if group:
                    return group

        target_match: Match | None
        ref_object: Any | None
        if output_match:
            target_match = output_match
            name = find_non_empty_group(target_match)
            ref_object = invocation.get_output_object(name)
        elif input_match:
            target_match = input_match
            name = find_non_empty_group(target_match)
            ref_object = invocation.get_input_object(name)
        elif step_match:
            target_match = step_match
            name = find_non_empty_group(target_match)
            invocation_step = invocation.step_invocation_for_label(name)
            if invocation_step and invocation_step.job:
                ref_object_type = "job"
                ref_object = invocation_step.job
            elif invocation_step and invocation_step.implicit_collection_jobs:
                ref_object_type = "implicit_collection_jobs"
                ref_object = invocation_step.implicit_collection_jobs
        else:
            target_match = None
            ref_object = None
        if ref_object:
            assert target_match  # tell type system, this is set when ref_object is set
            if ref_object_type is None:
                if ref_object.history_content_type == "dataset":
                    ref_object_type = "history_dataset"
                else:
                    ref_object_type = "history_dataset_collection"
            line = line.replace(target_match.group(), f"{ref_object_type}_id={ref_object.id}")
            if invocation_id_match is not None:
                line = line.replace(invocation_id_match.group(), "")
        return line, False

    def _remap_embed_container(match):
        """Remap inline/embedded directives to resolve output/input labels to actual IDs."""
        whole_match = match.group()
        invocation_id_match = re.search(INVOCATION_ID_PATTERN, whole_match)
        invocation = get_invocation(trans, whole_match) if invocation_id_match else None
        if invocation is None:
            return whole_match

        def find_non_empty_group(match):
            for group in match.groups():
                if group:
                    return group

        ref_object = None
        target_match = None
        ref_object_type = None

        if output_match := re.search(OUTPUT_LABEL_PATTERN, whole_match):
            target_match = output_match
            name = find_non_empty_group(target_match)
            ref_object = invocation.get_output_object(name)
        elif input_match := re.search(INPUT_LABEL_PATTERN, whole_match):
            target_match = input_match
            name = find_non_empty_group(target_match)
            ref_object = invocation.get_input_object(name)

        if ref_object and target_match:
            if ref_object.history_content_type == "dataset":
                ref_object_type = "history_dataset"
            else:
                ref_object_type = "history_dataset_collection"
            whole_match = whole_match.replace(target_match.group(), f"{ref_object_type}_id={ref_object.id}")
            if invocation_id_match is not None:
                whole_match = whole_match.replace(invocation_id_match.group(), "")

        return whole_match

    workflow_markdown = remap_galaxy_markdown_calls(_remap, workflow_markdown)
    workflow_markdown = remap_galaxy_markdown_embedded_containers(_remap_embed_container, workflow_markdown)
    return workflow_markdown


def _resolve_job_reference(io_dicts: IoDicts, kind: Literal["output", "input"], name: str):
    """Resolve an output= or input= label against the datasets a job actually consumed or produced."""
    if kind == "output":
        if name in io_dicts.out_data:
            return io_dicts.out_data[name]
        if name in io_dicts.out_collections:
            return io_dicts.out_collections[name]
        valid_names = sorted({*io_dicts.out_data, *io_dicts.out_collections})
    else:
        if name in io_dicts.inp_data:
            return io_dicts.inp_data[name]
        valid_names = sorted(io_dicts.inp_data)
    raise MalformedContents(
        f"Failed to find job {kind} named [{name}] referenced by this Galaxy Markdown, "
        f"valid {kind} names are {valid_names}."
    )


def resolve_job_markdown(trans: ProvidesHistoryContext, job, job_markdown):
    """Resolve job objects to convert tool markdown to 'internal' representation.

    Replace references to abstract workflow parts with actual galaxy object IDs corresponding
    to the actual executed workflow. For instance:

        convert output=name -to- history_dataset_id=<id> | history_dataset_collection_id=<id>
        convert input=name -to- history_dataset_id=<id> | history_dataset_collection_id=<id>
        convert argument-less job directives to job
    """
    io_dicts = job.io_dicts()

    def _remap(container, line):
        if container == "history_link":
            return (f"history_link(history_id={job.history.id})\n", False)
        elif container == "tool_stdout":
            return (f"tool_stdout(job_id={job.id})\n", False)
        elif container == "tool_stderr":
            return (f"tool_stderr(job_id={job.id})\n", False)
        elif container == "job_parameters":
            return (f"job_parameters(job_id={job.id})\n", False)
        elif container == "job_metrics":
            return (f"job_metrics(job_id={job.id})\n", False)
        ref_object_type = None

        def find_non_empty_group(match):
            for group in match.groups():
                if group:
                    return group

        target_match: Match | None
        ref_object: Any | None
        if output_match := re.search(OUTPUT_LABEL_PATTERN, line):
            target_match = output_match
            ref_object = _resolve_job_reference(io_dicts, "output", find_non_empty_group(target_match))
        elif input_match := re.search(INPUT_LABEL_PATTERN, line):
            target_match = input_match
            ref_object = _resolve_job_reference(io_dicts, "input", find_non_empty_group(target_match))
        else:
            target_match = None
            ref_object = None
        if ref_object:
            assert target_match  # tell type system, this is set when ref_object is set
            if ref_object_type is None:
                if ref_object.history_content_type == "dataset":
                    ref_object_type = "history_dataset"
                else:
                    ref_object_type = "history_dataset_collection"
            line = line.replace(target_match.group(), f"{ref_object_type}_id={ref_object.id}")
        return (line, False)

    galaxy_markdown = remap_galaxy_markdown_calls(_remap, job_markdown)
    return galaxy_markdown


def _workflow_license_as_simple_markdown(stored_workflow):
    license_manager = LicensesManager()
    markdown = "*No license specified.*"
    if license_id := stored_workflow.latest_workflow.license:
        try:
            license_metadata = license_manager.get_license_by_id(license_id)
            markdown = f"[{license_metadata.name}]({license_metadata.url})"
        except ObjectNotFound:
            markdown = f"Unknown license ({license_id})"
    return markdown


def _check_object(object_id: int | None, line: str) -> None:
    if object_id is None:
        raise MalformedContents(f"Missing object identifier [{line}].")


def _database_time_to_str(database_time: datetime) -> str:
    return database_time.strftime("%Y-%m-%d, %H:%M:%S")


def _link_to_markdown(url: str | None, title: str | None = None):
    if not url:
        content = "*Link not configured, please contact Galaxy admin*"
        return content
    elif not title:
        title = url
    return f"[{title}]({url})"


def _remap_galaxy_markdown_containers(func, markdown):
    new_markdown = markdown

    searching_from = 0
    while True:
        from_markdown = new_markdown[searching_from:]
        match = re.search(GALAXY_FENCED_BLOCK, from_markdown)
        if match is not None:
            replace = match.group(1)
            replacement, whole_block = func(replace)
            if whole_block:
                start_pos = match.start()
                end_pos = match.end()
            else:
                start_pos = match.start(1)
                end_pos = match.end(1)
            start_pos = start_pos + searching_from
            end_pos = end_pos + searching_from
            new_markdown = new_markdown[:start_pos] + replacement + new_markdown[end_pos:]
            searching_from = start_pos + len(replacement)
        else:
            break

    return new_markdown


def remap_galaxy_markdown_embedded_containers(func, markdown):
    new_markdown = markdown

    searching_from = 0
    while True:
        from_markdown = new_markdown[searching_from:]
        match = re.search(EMBED_DIRECTIVE_REGEX, from_markdown)
        if match is not None:
            replacement = func(match)
            start_pos = match.start()
            end_pos = match.end()

            start_pos = start_pos + searching_from
            end_pos = end_pos + searching_from
            new_markdown = new_markdown[:start_pos] + replacement + new_markdown[end_pos:]
            searching_from = start_pos + len(replacement)
        else:
            break

    return new_markdown


def _parse_directive_argument_value(arg_name: str, line: str) -> str | None:
    arg_pattern = re.compile(rf"{arg_name}=\s*{ARG_VAL_CAPTURED_REGEX}\s*")
    match = re.search(arg_pattern, line)
    if not match:
        return None
    value = match.group(1)
    return value


def remap_galaxy_markdown_calls(func, markdown):
    def _remap_container(container):
        match = None
        for line in container.splitlines():
            line_match = GALAXY_MARKDOWN_FUNCTION_CALL_LINE.match(line)
            if line_match:
                if match is not None:
                    raise MalformedContents("Only one Galaxy directive is allowed per fenced Galaxy block (```galaxy)")
                match = line_match

        if match:
            return func(match.group(1), f"{match.group(0)}\n")
        else:
            return (container, True)

    return _remap_galaxy_markdown_containers(_remap_container, markdown)


def check_galaxy_markdown(*args, **kwds):
    """Light wrapper around validate_galaxy_markdown to throw galaxy exceptions instead of ValueError."""
    try:
        return validate_galaxy_markdown(*args, **kwds)
    except ValueError as e:
        raise MalformedContents(str(e))


__all__ = (
    "check_galaxy_markdown",
    "OBJECT_ID_ARGUMENTS",
    "remap_galaxy_markdown_calls",
    "remap_galaxy_markdown_embedded_containers",
    "internal_galaxy_markdown_to_pdf",
    "populate_invocation_markdown",
    "ready_galaxy_markdown_for_export",
    "ready_galaxy_markdown_for_import",
    "to_basic_markdown",
)
