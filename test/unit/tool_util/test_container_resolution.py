import os
from subprocess import CalledProcessError

import pytest

from galaxy.tool_util.deps.container_classes import DOCKER_CONTAINER_TYPE
from galaxy.tool_util.deps.container_resolvers.explicit import CachedExplicitSingularityContainerResolver
from galaxy.tool_util.deps.container_resolvers.mulled import (
    CachedMulledDockerContainerResolver,
    CachedMulledSingularityContainerResolver,
    identifier_to_cached_target,
    MulledDockerContainerResolver,
)
from galaxy.tool_util.deps.containers import ContainerRegistry
from galaxy.tool_util.deps.dependencies import (
    AppInfo,
    ToolInfo,
)
from galaxy.tool_util.deps.requirements import ToolRequirement

SINGULARITY_IMAGES = (
    "foo:1.0--bar",
    "baz:2.22",
    "mulled-v2-fe8a3b846bc50d24e5df78fa0b562c43477fe9ce:9f946d13f673ab2903cb0da849ad42916d619d18-0",
)


@pytest.fixture
def appinfo() -> AppInfo:
    return AppInfo(
        involucro_auto_init=True,
        enable_mulled_containers=True,
        container_image_cache_path=".",
    )


@pytest.fixture
def container_registry():
    app_info = AppInfo(
        involucro_auto_init=True,
        enable_mulled_containers=True,
        container_image_cache_path=".",
    )
    return ContainerRegistry(app_info)


def test_container_registry(container_registry, mocker):
    mocker.patch("galaxy.tool_util.deps.mulled.util.quay_repositories", return_value=["samtools"])
    tool_info = ToolInfo(requirements=[ToolRequirement(name="samtools", version="1.10", type="package")])
    container_description = container_registry.find_best_container_description(
        [DOCKER_CONTAINER_TYPE],
        tool_info,
        install=False,
    )
    assert container_description.type == "docker"
    assert "samtools:1.10" in container_description.identifier


def test_docker_container_resolver_detects_docker_cli_absent(appinfo, mocker):
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value=None)
    resolver = CachedMulledDockerContainerResolver(appinfo)
    assert resolver._cli_available is False


def test_docker_container_resolver_detects_docker_cli(appinfo, mocker):
    """
    - CachedMulledDockerContainerResolver properly detects present docker binary
    """
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value="/bin/docker")
    resolver = CachedMulledDockerContainerResolver(appinfo)
    assert resolver.cli_available


def test_cached_docker_container_docker_cli_absent_resolve(appinfo, mocker) -> None:
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value=None)
    resolver = CachedMulledDockerContainerResolver(appinfo)
    assert resolver.cli_available is False
    assert resolver.resolve(enabled_container_types=[], tool_info=ToolInfo()) is None


def test_docker_container_docker_cli_absent_resolve(appinfo, mocker):
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value=None)
    resolver = MulledDockerContainerResolver(appinfo)
    assert resolver.cli_available is False
    requirement = ToolRequirement(name="samtools", version="1.10", type="package")
    tool_info = ToolInfo(requirements=[requirement])
    mocker.patch(
        "galaxy.tool_util.deps.container_resolvers.mulled.targets_to_mulled_name",
        return_value="samtools:1.10--h2e538c0_3",
    )
    container_description = resolver.resolve(enabled_container_types=["docker"], tool_info=tool_info)
    assert container_description
    assert container_description.type == "docker"
    assert container_description.identifier == "quay.io/biocontainers/samtools:1.10--h2e538c0_3"


def test_docker_container_docker_cli_exception_resolve(appinfo, mocker):
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value="/bin/docker")
    resolver = MulledDockerContainerResolver(appinfo)
    assert resolver.cli_available is True
    requirement = ToolRequirement(name="samtools", version="1.10", type="package")
    tool_info = ToolInfo(requirements=[requirement])
    mocker.patch(
        "galaxy.tool_util.deps.container_resolvers.mulled.targets_to_mulled_name",
        return_value="samtools:1.10--h2e538c0_3",
    )
    mocker.patch(
        "galaxy.tool_util.deps.container_resolvers.mulled.docker_cached_container_description",
        side_effect=CalledProcessError(1, "bla"),
    )
    container_description = resolver.resolve(enabled_container_types=["docker"], tool_info=tool_info, install=True)
    assert resolver.cli_available is True
    assert container_description
    assert container_description.type == "docker"
    assert container_description.identifier == "quay.io/biocontainers/samtools:1.10--h2e538c0_3"


def test_cached_singularity_container_resolver_uncached(mocker):
    mocker.patch("os.listdir", return_value=SINGULARITY_IMAGES)
    mocker.patch("os.path.exists", return_value=True)
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.safe_makedirs")
    resolver = CachedMulledSingularityContainerResolver(app_info=mocker.Mock(container_image_cache_path="/"))
    requirement = ToolRequirement(name="foo", version="1.0", type="package")
    tool_info = ToolInfo(requirements=[requirement])
    container_description = resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
    assert container_description
    assert container_description.type == "singularity"
    assert container_description.identifier == "/singularity/mulled/foo:1.0--bar"


def test_cached_singularity_container_resolver_dir_mtime_cached(mocker):
    mocker.patch("os.listdir", return_value=SINGULARITY_IMAGES)
    mocker.patch("os.path.exists", return_value=True)
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.safe_makedirs")
    mocker.patch("os.stat", return_value=mocker.Mock(st_mtime=42))
    resolver = CachedMulledSingularityContainerResolver(
        app_info=mocker.Mock(container_image_cache_path="/"), cache_directory_cacher_type="dir_mtime"
    )
    requirement = ToolRequirement(name="baz", version="2.22", type="package")
    tool_info = ToolInfo(requirements=[requirement])
    container_description = resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
    assert container_description
    assert container_description.type == "singularity"
    assert container_description.identifier == "/singularity/mulled/baz:2.22"
    requirement = ToolRequirement(name="foo", version="1.0", type="package")
    tool_info.requirements.append(requirement)
    container_description = resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
    assert container_description
    assert container_description.type == "singularity"
    assert (
        container_description.identifier
        == "/singularity/mulled/mulled-v2-fe8a3b846bc50d24e5df78fa0b562c43477fe9ce:9f946d13f673ab2903cb0da849ad42916d619d18-0"
    )


def test_dir_mtime_cache_directory_listing_shared_across_registries(tmp_path, mocker):
    cache_directory = tmp_path / "singularity"
    cache_directory.mkdir()
    for image in SINGULARITY_IMAGES:
        (cache_directory / image).touch()
    app_info = AppInfo(container_image_cache_path=str(tmp_path))
    destination_info = {
        "container_resolvers": [
            {
                "type": "cached_explicit_singularity",
                "cache_directory": str(cache_directory),
                "cache_directory_cacher_type": "dir_mtime",
            },
            {
                "type": "cached_mulled_singularity",
                "cache_directory": str(cache_directory),
                "cache_directory_cacher_type": "dir_mtime",
            },
        ]
    }
    registries = [ContainerRegistry(app_info, destination_info=destination_info) for _ in range(2)]
    cache_directories = []
    for registry in registries:
        explicit, mulled = registry.container_resolvers
        assert isinstance(explicit, CachedExplicitSingularityContainerResolver)
        assert isinstance(mulled, CachedMulledSingularityContainerResolver)
        cache_directories.extend([explicit.cache_directory, mulled.cache_directory])
    listdir = mocker.spy(os, "listdir")

    def cache_listings():
        return [call for call in listdir.call_args_list if call.args == (str(cache_directory),)]

    tool_info = ToolInfo(requirements=[ToolRequirement(name="foo", version="1.0", type="package")])
    for registry in registries:
        container_description = registry.find_best_container_description(["singularity"], tool_info)
        assert container_description
        assert container_description.identifier == str(cache_directory / "foo:1.0--bar")
    listings = [c.list_cached_mulled_images_from_path() for c in cache_directories]
    assert len(cache_listings()) == 1
    assert all(listing is listings[0] for listing in listings)

    (cache_directory / "qux:3.0--0").touch()
    mtime = os.stat(cache_directory).st_mtime + 10
    os.utime(cache_directory, (mtime, mtime))
    listings = [c.list_cached_mulled_images_from_path() for c in cache_directories]
    assert len(cache_listings()) == 2
    assert all(listing is listings[0] for listing in listings)
    assert "qux:3.0--0" in [image.image_identifier for image in listings[0]]


def test_cached_singularity_container_resolver_picks_newest_cached_image(tmp_path):
    for image in ("foo:1.0--0", "bar:2.0--0", "foo:1.10--0", "foo:1.2--0", "bar:10.0--0", "foo:1.2--1"):
        (tmp_path / image).touch()
    resolver = CachedMulledSingularityContainerResolver(
        app_info=AppInfo(container_image_cache_path=str(tmp_path)), cache_directory=str(tmp_path)
    )

    def resolve(name, version):
        tool_info = ToolInfo(requirements=[ToolRequirement(name=name, version=version, type="package")])
        container_description = resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
        assert container_description
        return os.path.basename(container_description.identifier)

    assert resolve("foo", None) == "foo:1.10--0"
    assert resolve("foo", "1.2") == "foo:1.2--1"
    assert resolve("bar", None) == "bar:10.0--0"


def test_mulled_docker_resolver_passes_target_platform(appinfo, mocker):
    mocker.patch("galaxy.tool_util.deps.container_resolvers.mulled.which", return_value=None)
    resolver = MulledDockerContainerResolver(appinfo, target_platform="linux/arm64")
    requirement = ToolRequirement(name="samtools", version="1.10", type="package")
    tool_info = ToolInfo(requirements=[requirement])
    targets_to_mulled_name = mocker.patch(
        "galaxy.tool_util.deps.container_resolvers.mulled.targets_to_mulled_name",
        return_value="samtools:1.10",
    )
    resolver.resolve(enabled_container_types=["docker"], tool_info=tool_info)
    assert targets_to_mulled_name.call_args.kwargs["target_platform"] == "linux/arm64"


def test_identifier_to_cached_target_tracks_platform():
    target = identifier_to_cached_target("foo:1.0--0-arm64", "v2")
    assert target is not None
    assert target.version == "1.0"
    assert target.platform == "linux/arm64"

    target = identifier_to_cached_target("foo:1.0-arm64", "v2")
    assert target is not None
    assert target.version == "1.0"
    assert target.platform == "linux/arm64"


def test_cached_singularity_container_resolver_filters_platform(tmp_path):
    for image in ("foo:1.0--0-amd64", "foo:1.0--0-arm64"):
        (tmp_path / image).touch()
    app_info = AppInfo(container_image_cache_path=str(tmp_path))
    requirement = ToolRequirement(name="foo", version="1.0", type="package")
    tool_info = ToolInfo(requirements=[requirement])

    amd64_resolver = CachedMulledSingularityContainerResolver(
        app_info=app_info, cache_directory=str(tmp_path), target_platform="linux/amd64"
    )
    description = amd64_resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
    assert description
    assert os.path.basename(description.identifier) == "foo:1.0--0-amd64"

    arm64_resolver = CachedMulledSingularityContainerResolver(
        app_info=app_info, cache_directory=str(tmp_path), target_platform="linux/arm64"
    )
    description = arm64_resolver.resolve(enabled_container_types=["singularity"], tool_info=tool_info)
    assert description
    assert os.path.basename(description.identifier) == "foo:1.0--0-arm64"
