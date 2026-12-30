from types import SimpleNamespace
from typing import cast

import pytest

from galaxy.config import GalaxyAppConfiguration
from galaxy.tools.search import ToolPanelViewSearch


def _config() -> GalaxyAppConfiguration:
    return cast(
        GalaxyAppConfiguration,
        SimpleNamespace(
            tool_id_boost=20.0,
            tool_name_boost=10.0,
            tool_name_exact_multiplier=2.0,
            tool_stub_boost=5.0,
            tool_section_boost=4.0,
            tool_description_boost=3.0,
            tool_label_boost=3.0,
            tool_help_boost=1.0,
            tool_help_bm25f_k1=1.2,
            tool_ngram_minsize=3,
            tool_ngram_maxsize=4,
            tool_enable_ngram_search=True,
            tool_ngram_factor=0.5,
            index_tool_help=True,
        ),
    )


def _tool(tool_id: str, name: str, description: str, help_text: str):
    return SimpleNamespace(
        id=tool_id,
        guid=None,
        name=name,
        description=description,
        get_panel_section=lambda: ("mapping", "Mapping"),
        edam_operations=[],
        edam_topics=[],
        repository_name=None,
        repository_owner=None,
        labels=[],
        tool_tags=None,
        raw_help=help_text,
        tool_type="default",
    )


@pytest.fixture
def search(tmp_path):
    config = _config()
    panel_search = ToolPanelViewSearch("default", str(tmp_path), config)
    with panel_search.index.writer() as writer:
        for tool in (
            _tool("mapper_a", "Sequence mapper", "Maps genomic reads", "aligns reads with quaxifier"),
            _tool("mapper_b", "Mapper deluxe", "Maps sequences", "alignment helper"),
        ):
            writer.add_document(**panel_search._create_doc(tool))
    return lambda query: sorted(panel_search.search(query, config))


@pytest.mark.parametrize(
    "query,expected",
    [
        # Both words are in the name, an n-gram field without positions.
        ('"sequence mapper"', ["mapper_a"]),
        ('name:"sequence mapper"', ["mapper_a"]),
        # A single quoted word is several n-grams, so a phrase in those fields.
        ('"deluxe"', ["mapper_b"]),
        # The stub is a KEYWORD field, also without positions.
        ('stub:"mapper_a mapper_b"', []),
        # The description stores positions, so word order still counts there.
        ('"genomic reads"', ["mapper_a"]),
        ('"reads genomic"', []),
        ('tool * "sequence mapper" for this option', ["mapper_a", "mapper_b"]),
    ],
)
def test_quoted_phrase_searches_fields_without_positions(search, query, expected):
    assert search(query) == expected
