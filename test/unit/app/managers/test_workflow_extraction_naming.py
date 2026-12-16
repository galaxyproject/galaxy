"""Default workflow output labels suggested by workflow extraction."""

from types import SimpleNamespace
from typing import cast

import pytest

from galaxy.managers import workflow_extraction_naming as naming
from galaxy.managers.context import ProvidesHistoryContext
from galaxy.managers.workflow_extraction_naming import SuggestedName
from galaxy.model import HistoryDatasetAssociation
from galaxy.tool_util.parser.output_objects import ToolOutputBase

EXTENSIONS = {"tabular", "tsv", "txt"}


@pytest.fixture
def rendered_name(monkeypatch):
    """Make the tool render its default output name as ``Filter on data 1``."""
    monkeypatch.setattr(naming, "get_output_name", lambda tool, output, params: "Filter on data 1")


def _apply_chain(content_name):
    return naming._apply_chain(
        content_name=content_name,
        tool_output=cast(ToolOutputBase, SimpleNamespace(label="${tool.name} on ${on_string}")),
        port_name="out_file1",
        params={},
        tool=object(),
        extensions=EXTENSIONS,
    )


def test_renamed_output_label_drops_a_datatype_extension(rendered_name):
    assert _apply_chain("significant_genes.tsv") == SuggestedName("significant_genes", "renamed")


def test_renamed_output_label_drops_the_extension_case_insensitively(rendered_name):
    assert _apply_chain("Significant_Genes.TSV") == SuggestedName("Significant_Genes", "renamed")


def test_renamed_output_label_keeps_a_suffix_that_is_not_a_datatype(rendered_name):
    assert _apply_chain("genes.v2") == SuggestedName("genes.v2", "renamed")


def test_renamed_output_label_keeps_a_name_that_is_only_the_extension(rendered_name):
    assert _apply_chain(".tsv") == SuggestedName(".tsv", "renamed")


def test_rendered_output_label_is_not_rewritten(rendered_name):
    assert _apply_chain("Filter on data 1") == SuggestedName("Filter on data 1", "rendered_label")


def test_output_without_a_creating_job_drops_its_own_extension():
    trans = SimpleNamespace(app=SimpleNamespace(datatypes_registry=SimpleNamespace(datatypes_by_extension={})))
    hda = SimpleNamespace(name="counts.fancy", extension="fancy", creating_job_associations=[])
    suggested = naming._suggested_hda_output_name(
        cast(ProvidesHistoryContext, trans), cast(HistoryDatasetAssociation, hda)
    )
    assert suggested == SuggestedName("counts", "renamed")
