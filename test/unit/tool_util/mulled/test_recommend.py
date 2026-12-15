from collections.abc import (
    Callable,
    Iterator,
)
from typing import (
    Any,
    NoReturn,
)

import pytest
from requests import (
    ConnectionError as RequestsConnectionError,
    HTTPError,
)

from galaxy.tool_util.deps.mulled import (
    recommend,
    util,
)
from galaxy.tool_util.deps.mulled.recommend import (
    biocontainer_tag_built,
    ContainerRecommendation,
    MatchQuality,
    PackageSpec,
    recommend_container,
    RecommendationSource,
)
from galaxy.tool_util.deps.mulled.util import (
    build_target,
    v2_image_name,
)
from galaxy.util.unittest_utils import skip_if_quay_down
from ..util import external_dependency_management


def _version_hash(*name_versions: tuple[str, str]) -> str:
    """The mulled-v2 version-hash for a set of (name, version) pairs.

    Computes a *real* hash (not mocked) via the production hashing helpers, so it
    can be seeded into a faked tag list -- the test then exercises the real
    version-matching logic with only the network faked.
    """
    targets = [build_target(name, version=version) for name, version in name_versions]
    return v2_image_name(targets).split(":")[1]


def _package_repo(*names: str) -> str:
    """The mulled-v2 repo name (package names only) for a set of packages."""
    return v2_image_name([build_target(n) for n in names]).split(":")[0]


def _constant_tags(tags: list[str]) -> Callable[..., list[str]]:
    def fake_tags(*args: Any, **kwargs: Any) -> list[str]:
        return tags

    return fake_tags


def _patch_tags(monkeypatch: pytest.MonkeyPatch, fake: Callable[..., list[str]]) -> None:
    """Fake mulled_tags_for everywhere the recommender reaches it.

    The recommender calls it directly (candidate-version lookups, the partial-repo
    fetch) and indirectly via the shared ``find_remote_mulled_name`` in util, so both
    name bindings must be patched.
    """
    monkeypatch.setattr(recommend, "mulled_tags_for", fake)
    monkeypatch.setattr(util, "mulled_tags_for", fake)


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    # recommend_container memoizes in a module-level cache; clear it around every
    # test so results don't leak between cases.
    recommend._cache.clear()
    yield
    recommend._cache.clear()


# --- single-package recommend_container (mocked network) --------------------


def test_single_exact_version(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_tags(monkeypatch, _constant_tags(["1.17--h00cdaf9_0", "1.16--h0_0"]))
    rec = recommend_container([PackageSpec("samtools", "1.17")])
    assert rec.image == "quay.io/biocontainers/samtools:1.17--h00cdaf9_0"
    assert rec.source == RecommendationSource.QUAY_SINGLE
    assert rec.match_quality == MatchQuality.EXACT_VERSION
    assert not rec.multi_package


def test_single_name_only_when_version_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_tags(monkeypatch, _constant_tags(["1.17--h0_0"]))
    rec = recommend_container([PackageSpec("samtools", "9.9")])
    assert rec.image == "quay.io/biocontainers/samtools:1.17--h0_0"
    assert rec.match_quality == MatchQuality.NAME_ONLY
    assert rec.notes  # explanatory note present


def test_single_no_version(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_tags(monkeypatch, _constant_tags(["1.17--h0_0", "1.16--h0_0"]))
    rec = recommend_container([PackageSpec("samtools")])
    assert rec.image == "quay.io/biocontainers/samtools:1.17--h0_0"
    assert rec.match_quality == MatchQuality.NAME_ONLY


def test_single_uppercase_name_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, str] = {}

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        seen["image"] = image
        return ["1.17--h0_0"]

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("SamTools", "1.17")])
    assert seen["image"] == "samtools"
    assert rec.image == "quay.io/biocontainers/samtools:1.17--h0_0"


def test_single_repo_absent_404(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_tags(*a: Any, **k: Any) -> NoReturn:
        raise HTTPError("404")

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("nopackage", "1.0")])
    assert rec.image is None
    assert rec.source == RecommendationSource.NONE
    assert rec.match_quality == MatchQuality.NOT_FOUND


def test_single_network_error_is_lookup_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_tags(*a: Any, **k: Any) -> NoReturn:
        raise RequestsConnectionError("boom")

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("samtools", "1.0")])
    assert rec.image is None
    assert rec.source == RecommendationSource.NONE
    assert any("lookup failed" in n for n in rec.notes)


# --- multi-package recommend_container (mocked network) ---------------------


def test_multi_exact_version(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _package_repo("bwa", "samtools")
    vh = _version_hash(("bwa", "0.7.17"), ("samtools", "1.17"))

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        return [f"{vh}-1", f"{vh}-0", "other-0"] if image == repo else []

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("bwa", "0.7.17"), PackageSpec("samtools", "1.17")])
    assert rec.image == f"quay.io/biocontainers/{repo}:{vh}-1"
    assert rec.source == RecommendationSource.QUAY_MULLED_V2
    assert rec.match_quality == MatchQuality.EXACT_VERSION
    assert rec.multi_package


def test_multi_exact_combination_not_built_name_only(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _package_repo("bwa", "samtools")

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        return ["unrelatedhash-0"] if image == repo else []

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("bwa", "0.7.17"), PackageSpec("samtools", "1.17")])
    assert rec.image == f"quay.io/biocontainers/{repo}:unrelatedhash-0"
    assert rec.match_quality == MatchQuality.NAME_ONLY
    assert any("exact version combination not built" in n for n in rec.notes)


def test_multi_not_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_tags(monkeypatch, _constant_tags([]))
    rec = recommend_container([PackageSpec("bwa", "0.7.17"), PackageSpec("samtools", "1.17")])
    assert rec.image is None
    assert rec.source == RecommendationSource.NONE


def test_multi_network_error_is_lookup_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_tags(*a: Any, **k: Any) -> NoReturn:
        raise RequestsConnectionError("boom")

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("bwa", "0.7.17"), PackageSpec("samtools", "1.17")])
    assert rec.image is None
    assert any("lookup failed" in n for n in rec.notes)


def test_multi_partial_versions_dropped_when_resolution_off(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _package_repo("bwa", "samtools")

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        return ["somehash-0"] if image == repo else []

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("bwa", "0.7.17"), PackageSpec("samtools")], resolve_versions=False)
    assert rec.match_quality == MatchQuality.NAME_ONLY
    assert rec.image == f"quay.io/biocontainers/{repo}:somehash-0"
    assert any("not all packages were versioned" in n for n in rec.notes)


def test_multi_resolve_finds_built_combination(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unpinned package's version is resolved so a pinned+unpinned set matches exactly."""
    repo = _package_repo("bwa", "samtools")
    target_hash = _version_hash(("bwa", "0.7.17"), ("samtools", "1.17"))

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        if image == repo:
            return [f"{target_hash}-0", "olderhash-0"]  # tags actually built for the repo
        if image == "bwa":
            return ["0.7.18--h0_0", "0.7.17--h0_0", "0.7.16--h0_0"]  # candidate versions, newest first
        return []

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("samtools", "1.17"), PackageSpec("bwa")])
    assert rec.match_quality == MatchQuality.EXACT_VERSION
    assert rec.image == f"quay.io/biocontainers/{repo}:{target_hash}-0"
    assert any("resolved version(s): bwa=0.7.17" in n for n in rec.notes)


def test_multi_resolve_no_built_combination_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """When no tried combination is built, fall back to a name-only newest tag."""
    repo = _package_repo("bwa", "samtools")

    def fake_tags(namespace: str, image: str, **k: Any) -> list[str]:
        if image == repo:
            return ["unbuiltcombohash-0"]  # repo exists but no candidate combo hashes to this
        if image == "bwa":
            return ["0.7.18--h0_0", "0.7.17--h0_0"]
        return []

    _patch_tags(monkeypatch, fake_tags)
    rec = recommend_container([PackageSpec("samtools", "1.17"), PackageSpec("bwa")])
    assert rec.match_quality == MatchQuality.NAME_ONLY
    assert rec.image == f"quay.io/biocontainers/{repo}:unbuiltcombohash-0"
    assert any("could not resolve" in n for n in rec.notes)


def test_empty_packages() -> None:
    rec = recommend_container([])
    assert rec.image is None
    assert rec.source == RecommendationSource.NONE


def test_cache_avoids_second_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, int] = {"n": 0}

    def fake_tags(*a: Any, **k: Any) -> list[str]:
        calls["n"] += 1
        return ["1.17--h0_0"]

    _patch_tags(monkeypatch, fake_tags)
    first = recommend_container([PackageSpec("samtools", "1.17")])
    second = recommend_container([PackageSpec("samtools", "1.17")])
    assert calls["n"] == 1
    assert first == second


# --- live smoke tests (hit quay.io; skipped without the marker) -------------


@external_dependency_management
@skip_if_quay_down
def test_live_single_samtools() -> None:
    rec = recommend_container([PackageSpec("samtools", "1.17")], use_cache=False)
    assert rec.image is not None
    assert rec.image.startswith("quay.io/biocontainers/samtools:1.17")
    assert rec.match_quality == MatchQuality.EXACT_VERSION


@external_dependency_management
@skip_if_quay_down
def test_live_multi_bamtools_samtools() -> None:
    rec = recommend_container([PackageSpec("bamtools", "2.4.0"), PackageSpec("samtools", "1.3.1")], use_cache=False)
    assert rec.image is not None
    assert rec.image.startswith("quay.io/biocontainers/mulled-v2-")
    assert isinstance(rec, ContainerRecommendation)


@external_dependency_management
@skip_if_quay_down
def test_live_multi_resolves_unpinned_versions() -> None:
    """Two unpinned packages resolve to a real, built mulled-v2 image."""
    rec = recommend_container([PackageSpec("bwa"), PackageSpec("samtools")], use_cache=False)
    assert rec.image is not None
    assert rec.match_quality == MatchQuality.EXACT_VERSION
    assert any("resolved version(s)" in n for n in rec.notes)


# --- biocontainer_tag_built tag verifier (mocked network) -------------------


def test_tag_built_true_when_tag_present(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_tags(monkeypatch, _constant_tags(["2.2.1", "2.1.4--py311h1128e8f_0", "2.0.0"]))
    assert biocontainer_tag_built("quay.io/biocontainers/pandas:2.2.1") is True


def test_tag_built_false_when_tag_absent_but_repo_has_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    # The hallucinated build suffix isn't among the repo's real tags -> broken.
    _patch_tags(monkeypatch, _constant_tags(["2.2.1", "2.2.0", "2.1.4"]))
    assert biocontainer_tag_built("quay.io/biocontainers/pandas:2.1.4--py311h1128e8f_0") is False


def test_tag_built_none_when_repo_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    # Empty list can't distinguish a missing repo from a transient blip -> unverifiable.
    _patch_tags(monkeypatch, _constant_tags([]))
    assert biocontainer_tag_built("quay.io/biocontainers/pandas:2.1.4--py311h1128e8f_0") is None


def test_tag_built_none_for_digest_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected(*a: Any, **k: Any) -> NoReturn:
        raise AssertionError("a digest reference names no tag to look up")

    _patch_tags(monkeypatch, unexpected)
    assert biocontainer_tag_built("quay.io/biocontainers/pandas@sha256:" + "a" * 64) is None


def test_tag_built_none_on_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> NoReturn:
        raise HTTPError("boom")

    _patch_tags(monkeypatch, boom)
    assert biocontainer_tag_built("quay.io/biocontainers/pandas:2.2.1") is None


def test_tag_built_none_on_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> NoReturn:
        raise RequestsConnectionError("no route")

    _patch_tags(monkeypatch, boom)
    assert biocontainer_tag_built("quay.io/biocontainers/pandas:2.2.1") is None


@pytest.mark.parametrize(
    "image",
    [
        "ubuntu:latest",  # not a biocontainers reference
        "quay.io/biocontainers/pandas",  # no tag
        "",  # empty
        "docker.io/library/python:3.13",  # different registry
    ],
)
def test_tag_built_none_for_unverifiable_references(monkeypatch: pytest.MonkeyPatch, image: str) -> None:
    # Should short-circuit without ever touching the network.
    def fail(*a: Any, **k: Any) -> NoReturn:
        raise AssertionError("network must not be consulted for unverifiable refs")

    _patch_tags(monkeypatch, fail)
    assert biocontainer_tag_built(image) is None
