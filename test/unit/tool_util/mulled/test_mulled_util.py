import json

import pytest

from galaxy.tool_util.deps.container_resolvers import ResolutionCache
from galaxy.tool_util.deps.mulled import util
from galaxy.tool_util.deps.mulled.util import (
    build_target,
    filter_tags_for_platform,
    find_remote_mulled_name,
    get_files_from_conda_package,
    parse_tag,
    quay_manifest_platforms,
    quay_repositories,
    select_mulled_v2_tag,
    select_single_package_tag,
    split_platform_suffix,
    v2_image_name,
    version_sorted,
)
from galaxy.util.unittest_utils import skip_on_network_error
from ..util import external_dependency_management


def test_quay_repositories_paginates(mocker):
    first_page = mocker.Mock()
    first_page.json.return_value = {
        "repositories": [{"name": "bwa"}],
        "next_page": "page-2",
    }
    second_page = mocker.Mock()
    second_page.json.return_value = {"repositories": [{"name": "samtools"}]}
    get = mocker.patch("galaxy.tool_util.deps.mulled.util.requests.get", side_effect=[first_page, second_page])

    assert quay_repositories("biocontainers") == ["bwa", "samtools"]
    assert get.call_args_list[0].kwargs["params"] == {"public": "true", "namespace": "biocontainers"}
    assert get.call_args_list[1].kwargs["params"]["next_page"] == "page-2"
    first_page.raise_for_status.assert_called_once_with()
    second_page.raise_for_status.assert_called_once_with()


@pytest.mark.parametrize(
    "tags,tag",
    [
        (["2.22--he941832_1", "2.22--he860b03_2", "2.22--hdbcaa40_3"], "2.22--hdbcaa40_3"),
        (["1.1.2--py27_0", "1.1.2--py36_0", "1.1.2--py35_0"], "1.1.2--py36_0"),
        (
            ["6725cda82000b8e514baddcbf8c2dce054e3f797-1", "6725cda82000b8e514baddcbf8c2dce054e3f797-0"],
            "6725cda82000b8e514baddcbf8c2dce054e3f797-1",
        ),
        (["python:3.5", "python:3.7", "python:3.7--2"], "python:3.7--2"),
    ],
)
def test_version_sorted(tags, tag):
    assert version_sorted(tags)[0] == tag


# --- shared tag selectors (pure, no network) --------------------------------


def test_select_single_package_tag_exact():
    tags = ["1.17--h0_0", "1.16--h0_0"]
    assert select_single_package_tag(tags, "1.16") == ("1.16--h0_0", True)


def test_select_single_package_tag_no_exact_no_fallback():
    assert select_single_package_tag(["1.17--h0_0"], "9.9") == (None, False)


def test_select_single_package_tag_no_exact_with_fallback():
    assert select_single_package_tag(["1.17--h0_0"], "9.9", allow_newest_fallback=True) == ("1.17--h0_0", False)


def test_select_single_package_tag_no_version_requires_fallback():
    assert select_single_package_tag(["1.17--h0_0"], None) == (None, False)
    assert select_single_package_tag(["1.17--h0_0"], None, allow_newest_fallback=True) == ("1.17--h0_0", False)


def test_select_single_package_tag_empty():
    assert select_single_package_tag([], "1.0") == (None, False)


def test_select_single_package_tag_prefers_version_level_tag():
    tags = ["0.2.7--h3be2455_12-amd64", "0.2.7", "0.2.7--h84a7dbf_12-arm64"]
    assert select_single_package_tag(tags, "0.2.7") == ("0.2.7", True)


def test_parse_tag_platform_suffix():
    parsed = parse_tag("0.2.7--h84a7dbf_12-arm64")
    assert str(parsed.version) == "0.2.7"
    assert str(parsed.build_string) == "h84a7dbf_12"
    assert parsed.build_number == 12
    assert parsed.platform == "linux/arm64"


def test_split_platform_suffix():
    assert split_platform_suffix("1.0--h123_1-arm64") == ("1.0--h123_1", "linux/arm64")
    assert split_platform_suffix("1.0--h123_1-amd64") == ("1.0--h123_1", "linux/amd64")
    assert split_platform_suffix("1.0--h123_1") == ("1.0--h123_1", None)


def test_select_mulled_v2_tag_exact():
    tags = ["abc123-1", "abc123-0", "def456-0"]
    assert select_mulled_v2_tag(tags, "abc123") == ("abc123-1", True)


def test_select_mulled_v2_tag_no_match_no_fallback():
    assert select_mulled_v2_tag(["def456-0"], "abc123") == (None, False)


def test_select_mulled_v2_tag_no_match_with_fallback():
    assert select_mulled_v2_tag(["def456-0"], "abc123", allow_newest_fallback=True) == ("def456-0", False)


def test_select_mulled_v2_tag_no_version_hash_is_newest_exact():
    # No version-hash (v1 / unversioned): the newest tag is the canonical match.
    assert select_mulled_v2_tag(["def456-0"], None) == ("def456-0", True)


def test_select_mulled_v2_tag_empty():
    assert select_mulled_v2_tag([], "abc123") == (None, False)


# --- find_remote_mulled_name (network faked) --------------------------------


NGMLR_TAGS = [
    "0.2.7",
    "0.2.7--h84a7dbf_12",
    "0.2.7--h84a7dbf_12-arm64",
    "0.2.7--h3be2455_12",
    "0.2.7--h3be2455_12-amd64",
]
NGMLR_TAG_METADATA = {
    "0.2.7": {"manifest_digest": "sha256:multi"},
    "0.2.7--h84a7dbf_12": {"manifest_digest": "sha256:arm-list"},
    "0.2.7--h84a7dbf_12-arm64": {"manifest_digest": "sha256:arm-single"},
    "0.2.7--h3be2455_12": {"manifest_digest": "sha256:amd-list"},
    "0.2.7--h3be2455_12-amd64": {"manifest_digest": "sha256:amd-single"},
}
NGMLR_PLATFORMS = {
    "sha256:multi": frozenset({"linux/amd64", "linux/arm64"}),
    "sha256:arm-list": frozenset({"linux/arm64"}),
    "sha256:amd-list": frozenset({"linux/amd64"}),
}


def _mock_ngmlr_metadata(monkeypatch):
    monkeypatch.setattr(util, "quay_tag_metadata_cached", lambda *a, **k: NGMLR_TAG_METADATA)
    monkeypatch.setattr(
        util,
        "quay_manifest_platforms",
        lambda namespace, image, digest, *a, **k: NGMLR_PLATFORMS.get(digest),
    )


def test_quay_manifest_platforms_parses_manifest_list():
    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "is_manifest_list": True,
                "manifest_data": json.dumps(
                    {
                        "manifests": [
                            {"platform": {"os": "linux", "architecture": "amd64"}},
                            {"platform": {"os": "linux", "architecture": "arm64"}},
                            {"platform": {"os": "linux", "architecture": "arm", "variant": "v7"}},
                        ]
                    }
                ),
            }

    class FakeSession:
        def get(self, url, timeout=None):
            return FakeResponse()

    platforms = quay_manifest_platforms(
        "biocontainers", "ngmlr", "sha256:multi", resolution_cache=ResolutionCache(), session=FakeSession()
    )
    assert platforms == frozenset({"linux/amd64", "linux/arm64", "linux/arm/v7"})


def test_filter_tags_for_platform_amd64(monkeypatch):
    _mock_ngmlr_metadata(monkeypatch)
    assert filter_tags_for_platform(
        NGMLR_TAGS,
        "linux/amd64",
        namespace="biocontainers",
        image="ngmlr",
        resolution_cache=ResolutionCache(),
    ) == ["0.2.7", "0.2.7--h3be2455_12", "0.2.7--h3be2455_12-amd64"]


def test_filter_tags_for_platform_arm64(monkeypatch):
    _mock_ngmlr_metadata(monkeypatch)
    assert filter_tags_for_platform(
        NGMLR_TAGS,
        "linux/arm64",
        namespace="biocontainers",
        image="ngmlr",
        resolution_cache=ResolutionCache(),
    ) == ["0.2.7", "0.2.7--h84a7dbf_12", "0.2.7--h84a7dbf_12-arm64"]


def test_find_remote_ngmlr_prefers_multi_arch_version_tag(monkeypatch):
    _mock_ngmlr_metadata(monkeypatch)
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: version_sorted(NGMLR_TAGS))
    match = find_remote_mulled_name(
        [build_target("ngmlr", version="0.2.7")],
        "biocontainers",
        resolution_cache=ResolutionCache(),
        target_platform="linux/amd64",
    )
    assert match == ("ngmlr:0.2.7", True)


def test_find_remote_ngmlr_arm64_falls_back_to_compatible_build(monkeypatch):
    _mock_ngmlr_metadata(monkeypatch)
    tags = [tag for tag in NGMLR_TAGS if tag != "0.2.7"]
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: version_sorted(tags))
    match = find_remote_mulled_name(
        [build_target("ngmlr", version="0.2.7")],
        "biocontainers",
        resolution_cache=ResolutionCache(),
        target_platform="linux/arm64",
    )
    assert match == ("ngmlr:0.2.7--h84a7dbf_12", True)


# --- find_remote_mulled_name (network faked) --------------------------------


def test_find_remote_ngmlr_amd64_falls_back_to_compatible_build(monkeypatch):
    _mock_ngmlr_metadata(monkeypatch)
    tags = [tag for tag in NGMLR_TAGS if tag != "0.2.7"]
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: version_sorted(tags))
    match = find_remote_mulled_name(
        [build_target("ngmlr", version="0.2.7")],
        "biocontainers",
        resolution_cache=ResolutionCache(),
        target_platform="linux/amd64",
    )
    assert match == ("ngmlr:0.2.7--h3be2455_12", True)


def test_find_remote_single_exact(monkeypatch):
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: ["1.17--h0_0", "1.16--h0_0"])
    match = find_remote_mulled_name([build_target("samtools", version="1.17")], "biocontainers")
    assert match == ("samtools:1.17--h0_0", True)


def test_find_remote_single_no_fallback_returns_none(monkeypatch):
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: ["1.17--h0_0"])
    # exact-only (resolver semantics): a missing version yields no match.
    assert find_remote_mulled_name([build_target("samtools", version="9.9")], "biocontainers") is None


def test_find_remote_single_newest_fallback(monkeypatch):
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: ["1.17--h0_0", "1.16--h0_0"])
    match = find_remote_mulled_name(
        [build_target("samtools", version="9.9")], "biocontainers", allow_newest_fallback=True
    )
    assert match == ("samtools:1.17--h0_0", False)


def test_find_remote_multi_exact(monkeypatch):
    targets = [build_target("bwa", version="0.7.17"), build_target("samtools", version="1.17")]
    repo, version_hash = v2_image_name(targets).split(":", 1)

    def fake_tags(namespace, image, **k):
        return [f"{version_hash}-0"] if image == repo else []

    monkeypatch.setattr(util, "mulled_tags_for", fake_tags)
    match = find_remote_mulled_name(targets, "biocontainers")
    assert match == (f"{repo}:{version_hash}-0", True)


def test_find_remote_multi_no_match_returns_none(monkeypatch):
    targets = [build_target("bwa", version="0.7.17"), build_target("samtools", version="1.17")]
    monkeypatch.setattr(util, "mulled_tags_for", lambda *a, **k: ["unrelated-0"])
    assert find_remote_mulled_name(targets, "biocontainers") is None
    match = find_remote_mulled_name(targets, "biocontainers", allow_newest_fallback=True)
    assert match is not None and match.exact is False


@external_dependency_management
@skip_on_network_error
def test_get_files_from_conda_package():
    content_dict = get_files_from_conda_package(
        "https://anaconda.org/conda-forge/chopin2/1.0.6/download/noarch/chopin2-1.0.6-pyhd8ed1ab_0.tar.bz2",
        ["info/recipe/meta.yaml"],
    )
    assert "info/recipe/meta.yaml" in content_dict, content_dict
    assert isinstance(content_dict["info/recipe/meta.yaml"], bytes)
    content_dict = get_files_from_conda_package(
        "https://anaconda.org/conda-forge/chopin2/1.0.7/download/noarch/chopin2-1.0.7-pyhd8ed1ab_1.conda",
        ["info/about.json", "info/recipe/meta.yaml", "foo/bar"],
    )
    assert sorted(content_dict.keys()) == ["info/about.json", "info/recipe/meta.yaml"], content_dict
