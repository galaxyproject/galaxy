import tracemalloc
from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from typing import (
    Any,
    cast,
    TYPE_CHECKING,
)

import pytest
from whoosh import (
    index,
    scoring,
)
from whoosh.qparser import QueryParser

from galaxy.exceptions import (
    ObjectNotFound,
    RequestParameterInvalidException,
)
from tool_shed.webapp.search import (
    repo_search,
    tool_search,
)
from tool_shed.webapp.search.multi_term import stream_multi_terms
from tool_shed.webapp.search.repo_search import RepoBoosts
from tool_shed.webapp.search.tool_search import ToolBoosts

if TYPE_CHECKING:
    from tool_shed.structured_app import ToolShedApp


@pytest.fixture(params=["tool", "repository"])
def search_index(request, tmp_path) -> tuple[str, Callable[[int], None], Callable[[int, int], dict[str, Any]]]:
    kind = request.param
    config = SimpleNamespace(whoosh_index_dir=str(tmp_path))
    app = cast("ToolShedApp", SimpleNamespace(config=config))
    if kind == "tool":
        index_dir = tmp_path / "tools"
        index_dir.mkdir()
        schema = tool_search.schema
        tool_boosts = ToolBoosts(
            tool_name_boost=1.2,
            tool_description_boost=0.6,
            tool_help_boost=0.4,
            tool_repo_owner_username_boost=0.3,
        )
        search = partial(tool_search.ToolSearch().search, app, "cutadapt", boosts=tool_boosts)
    else:
        index_dir = tmp_path
        schema = repo_search.schema
        repo_boosts = RepoBoosts(
            repo_name_boost=1.2,
            repo_description_boost=0.6,
            repo_long_description_boost=0.4,
            repo_homepage_url_boost=0.3,
            repo_remote_repository_url_boost=0.3,
            repo_owner_username_boost=0.3,
            categories_boost=0.3,
        )
        trans = SimpleNamespace(app=app, security=SimpleNamespace(encode_id=str))
        search = partial(repo_search.RepoSearch().search, trans, "cutadapt", boosts=repo_boosts)
    search_index = index.create_in(index_dir, schema)

    def populate(total: int) -> None:
        with search_index.writer() as writer:
            for i in range(total):
                document = dict(id=str(i) if kind == "tool" else i, name="cutadapt")
                if kind == "repository":
                    document.update(times_downloaded=1, approved="no")
                writer.add_document(**document)

    return kind, populate, search


@pytest.mark.parametrize("total,page_size", [(0, 2), (4, 2), (5, 2), (20, 20)])
def test_search_pagination(search_index, total: int, page_size: int) -> None:
    kind, populate, search = search_index
    populate(total)
    seen: set[str] = set()
    for page in (1, 2, 3, 4, 100):
        results = search(page=page, page_size=page_size)
        assert results["total_results"] == str(total)
        assert results["page"] == str(page)
        assert results["page_size"] == str(page_size)
        expected_count = min(page_size, max(0, total - (page - 1) * page_size))
        assert len(results["hits"]) == expected_count
        ids = {hit[kind]["id"] for hit in results["hits"]}
        assert len(ids) == expected_count
        assert not seen.intersection(ids)
        seen.update(ids)
    assert len(seen) == total


@pytest.mark.parametrize("page", [0, -1])
def test_search_invalid_page(search_index, page: int) -> None:
    _, populate, search = search_index
    populate(1)
    with pytest.raises(ObjectNotFound, match="The requested page does not exist"):
        search(page=page, page_size=2)


@pytest.mark.parametrize(
    "query", ["*a*", "*map*", "map*", "*sort* bed*", "*nomatch*", "*map* OR *sort*", "[map TO sort]"]
)
def test_stream_multi_terms_matches_like_whoosh(tmp_path, query: str) -> None:
    search_index = index.create_in(tmp_path, tool_search.schema)
    names = ["bwa mapper", "map reads", "sort bam", "bed sorter", "mapsort bedtools", "cat", "map map bitmap"]
    # two commits, for an index with more than one segment
    for i in range(2):
        with search_index.writer() as writer:
            for j, name in enumerate(names):
                writer.add_document(id=f"{i}-{j}", name=name)
            writer.merge = False
    parsed = QueryParser("name", tool_search.schema).parse(query)
    with search_index.searcher(weighting=scoring.BM25F()) as searcher:
        expected = searcher.search(parsed, limit=None, terms=True)
        results = searcher.search(stream_multi_terms(parsed), limit=None, terms=True)
        assert len(results) == len(expected)
        assert {hit["id"]: hit.score for hit in results} == pytest.approx({hit["id"]: hit.score for hit in expected})
        for hit, expected_hit in zip(
            sorted(results, key=lambda h: h["id"]), sorted(expected, key=lambda h: h["id"]), strict=True
        ):
            assert set(hit.matched_terms()) <= set(expected_hit.matched_terms())
            assert hit.matched_terms()


def test_tool_search_with_operator_and_wildcards(tmp_path) -> None:
    (tmp_path / "tools").mkdir()
    search_index = index.create_in(tmp_path / "tools", tool_search.schema)
    with search_index.writer() as writer:
        writer.add_document(id="0", name="tool", description="tool mapper", help="alpha", repo_owner_username="iuc")
        writer.add_document(id="1", name="map", description="tool sorter", help="sort", repo_owner_username="iuc")
    app = cast("ToolShedApp", SimpleNamespace(config=SimpleNamespace(whoosh_index_dir=str(tmp_path))))
    boosts = ToolBoosts(1.2, 0.6, 0.4, 0.3)
    results = tool_search.ToolSearch().search(app, "*a* ANDNOT s*", page=1, page_size=10, boosts=boosts)
    assert [hit["tool"]["id"] for hit in results["hits"]] == ["0"]


def test_stream_multi_terms_ranks_by_relevance_with_many_matching_terms(tmp_path) -> None:
    search_index = index.create_in(tmp_path, tool_search.schema)
    with search_index.writer() as writer:
        for i in range(1100):
            writer.add_document(id=str(i), name=f"map{i} other words in this name")
        writer.add_document(id="best", name="mapper mapping")
    query = stream_multi_terms(QueryParser("name", tool_search.schema).parse("*map*"))
    with search_index.searcher(weighting=scoring.BM25F()) as searcher:
        results = searcher.search(query, limit=10)
        assert len(results) == 1101
        assert results[0]["id"] == "best"


def test_tool_search_memory_does_not_grow_with_matching_terms(tmp_path) -> None:
    (tmp_path / "tools").mkdir()
    search_index = index.create_in(tmp_path / "tools", tool_search.schema)
    with search_index.writer() as writer:
        for i in range(100):
            writer.add_document(id=str(i), name="tool", help=" ".join(f"ab{i}x{j}" for j in range(100)))
    app = cast("ToolShedApp", SimpleNamespace(config=SimpleNamespace(whoosh_index_dir=str(tmp_path))))
    search = partial(tool_search.ToolSearch().search, app, page=1, page_size=1, boosts=ToolBoosts(1.2, 0.6, 0.4, 0.3))
    search("tool")
    tracemalloc.start()
    try:
        results = search("ab")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert results["total_results"] == "100"
    # Holding on to the postings of all 10,000 terms takes more than 50 MB.
    assert peak < 10_000_000


@pytest.mark.parametrize("term", ["", "a", "*", "**", "?", "a b c d", "c++", "__"])
def test_tool_search_rejects_too_broad_terms(tmp_path, term: str) -> None:
    app = cast("ToolShedApp", SimpleNamespace(config=SimpleNamespace(whoosh_index_dir=str(tmp_path))))
    with pytest.raises(RequestParameterInvalidException, match="two consecutive letters or digits"):
        tool_search.ToolSearch().search(app, term, page=1, page_size=10, boosts=ToolBoosts(1.2, 0.6, 0.4, 0.3))


@pytest.mark.parametrize(
    "term,accepted",
    [("a", False), ("**", False), ("owner:iuc a", False), ("owner:iuc", True), ("owner:iuc r2", True), ("r2", True)],
)
def test_repository_search_term_length(tmp_path, term: str, accepted: bool) -> None:
    search_index = index.create_in(tmp_path, repo_search.schema)
    with search_index.writer() as writer:
        writer.add_document(id=1, name="r2_plot", repo_owner_username="iuc", times_downloaded=1, approved="no")
    app = SimpleNamespace(config=SimpleNamespace(whoosh_index_dir=str(tmp_path)))
    trans = cast(Any, SimpleNamespace(app=app, security=SimpleNamespace(encode_id=str)))
    boosts = RepoBoosts(0.9, 0.6, 0.5, 0.3, 0.2, 0.5, 0.3)
    search = partial(repo_search.RepoSearch().search, trans, term, page=1, page_size=10, boosts=boosts)
    if accepted:
        assert search()["total_results"] == "1"
    else:
        with pytest.raises(RequestParameterInvalidException, match="two consecutive letters or digits"):
            search()


def test_repository_search_finds_all_repositories_of_an_owner(tmp_path) -> None:
    search_index = index.create_in(tmp_path, repo_search.schema)
    with search_index.writer() as writer:
        for i in range(100):
            writer.add_document(
                id=i,
                name=f"iuc{i}" if i % 7 == 0 else f"repo{i}",
                description="iuc tool" if i % 3 == 0 else "tool",
                repo_owner_username="iuc",
                times_downloaded=1_000_000 if i < 5 else 1,
                approved="no",
            )
    app = SimpleNamespace(config=SimpleNamespace(whoosh_index_dir=str(tmp_path)))
    trans = cast(Any, SimpleNamespace(app=app, security=SimpleNamespace(encode_id=str)))
    boosts = RepoBoosts(0.9, 0.6, 0.5, 0.3, 0.2, 0.5, 0.3)
    results = repo_search.RepoSearch().search(trans, "iuc", page=1, page_size=3, boosts=boosts)
    assert results["total_results"] == "100"
