"""Utilities for working with mulled abstractions outside the mulled package."""

import collections
import hashlib
import json
import logging
import os
import platform as _platform_module
import re
import sys
import threading
from collections.abc import (
    Callable,
    Iterable,
)
from typing import (
    Any,
    Literal,
    NamedTuple,
    Optional,
    TYPE_CHECKING,
)

from conda_package_streaming.package_streaming import stream_conda_info
from conda_package_streaming.url import stream_conda_info as stream_conda_info_from_url
from packaging.version import Version
from requests import (
    Response,
    Session,
)

from galaxy.tool_util.deps.conda_util import (
    CondaContext,
    CondaTarget,
)
from galaxy.tool_util.deps.docker_util import command_list as docker_command_list
from galaxy.tool_util.version import (
    LegacyVersion,
    parse_version,
)
from galaxy.util import requests

if TYPE_CHECKING:
    from galaxy.tool_util.deps.container_resolvers import ResolutionCache

log = logging.getLogger(__name__)

QUAY_REPOSITORY_API_ENDPOINT = "https://quay.io/api/v1/repository"
BUILD_NUMBER_REGEX = re.compile(r"\d+$")
MULLED_SOCKET_TIMEOUT = 12
QUAY_VERSIONS_CACHE_EXPIRY = 300
NAMESPACE_HAS_REPO_NAME_KEY = "galaxy.tool_util.deps.container_resolvers.mulled.util:namespace_repo_names"
TAG_CACHE_KEY = "galaxy.tool_util.deps.container_resolvers.mulled.util:tag_cache"
CONDA_IMAGE = os.environ.get("CONDA_IMAGE", "quay.io/condaforge/miniforge3:latest")

DEFAULT_DOCKER_PLATFORM = "linux/amd64"
DOCKER_PLATFORM_TAG_SUFFIXES: dict[str, str] = {
    "amd64": "linux/amd64",
    "arm64": "linux/arm64",
    "arm-v7": "linux/arm/v7",
    "ppc64le": "linux/ppc64le",
    "riscv64": "linux/riscv64",
}
MACHINE_TO_DOCKER_PLATFORM: dict[str, str] = {
    "x86_64": "linux/amd64",
    "amd64": "linux/amd64",
    "aarch64": "linux/arm64",
    "arm64": "linux/arm64",
    "armv7l": "linux/arm/v7",
    "ppc64le": "linux/ppc64le",
    "riscv64": "linux/riscv64",
}
DOCKER_PLATFORM_ALIASES: dict[str, str] = dict(MACHINE_TO_DOCKER_PLATFORM)
for _platform in DOCKER_PLATFORM_TAG_SUFFIXES.values():
    DOCKER_PLATFORM_ALIASES[_platform] = _platform
DOCKER_PLATFORM_ALIASES.update(DOCKER_PLATFORM_TAG_SUFFIXES)
QUAY_PLATFORM_CACHE_EXPIRY = 300


def host_docker_platform() -> str:
    """Return the Docker/OCI platform of the host, defaulting to linux/amd64."""
    return MACHINE_TO_DOCKER_PLATFORM.get(_platform_module.machine().lower(), DEFAULT_DOCKER_PLATFORM)


def resolve_target_platform(target_platform: str | None) -> str:
    """Normalize an explicit target platform, falling back to the host platform."""
    if not target_platform:
        return host_docker_platform()
    normalized = target_platform.lower()
    if normalized in DOCKER_PLATFORM_ALIASES:
        return DOCKER_PLATFORM_ALIASES[normalized]
    return normalized


def split_platform_suffix(tag: str) -> tuple[str, str | None]:
    """Split a platform suffix (e.g. ``-arm64``) from a mulled tag fragment.

    Returns the tag without the suffix and the normalized Docker platform, or
    ``(tag, None)`` when no known platform suffix is present.
    """
    lower_tag = tag.lower()
    for suffix, platform in DOCKER_PLATFORM_TAG_SUFFIXES.items():
        marker = f"-{suffix}"
        if lower_tag.endswith(marker) and len(tag) > len(marker):
            return tag[: -len(marker)], platform
    return tag, None


class PARSED_TAG(NamedTuple):
    tag: str
    version: LegacyVersion | Version
    build_string: LegacyVersion | Version
    build_number: int
    platform: str | None = None


def default_mulled_conda_channels_from_env() -> list[str] | None:
    if "DEFAULT_MULLED_CONDA_CHANNELS" in os.environ:
        return os.environ["DEFAULT_MULLED_CONDA_CHANNELS"].split(",")
    else:
        return None


DEFAULT_CHANNELS = default_mulled_conda_channels_from_env() or ["conda-forge", "bioconda"]


class CondaInDockerContext(CondaContext):
    def __init__(
        self,
        conda_prefix: str | None = None,
        conda_exec: str | list[str] | None = None,
        shell_exec: Callable[..., int] | None = None,
        debug: bool = False,
        ensure_channels: str | list[str] = DEFAULT_CHANNELS,
        condarc_override: str | None = None,
    ):
        if not conda_exec:
            binds = []
            for channel in ensure_channels:
                if channel.startswith("file://"):
                    bind_path = channel[7:]
                    binds.extend(["-v", f"{bind_path}:{bind_path}"])
            conda_exec = docker_command_list("run", binds + [CONDA_IMAGE, "conda"])
        super().__init__(
            conda_prefix=conda_prefix,
            conda_exec=conda_exec,
            shell_exec=shell_exec,
            debug=debug,
            ensure_channels=ensure_channels,
            condarc_override=condarc_override,
        )


def create_repository(namespace: str, repo_name: str, oauth_token: str) -> None:
    assert oauth_token
    headers = {"Authorization": f"Bearer {oauth_token}"}
    data = {
        "repository": repo_name,
        "namespace": namespace,
        "description": "",
        "visibility": "public",
    }
    response = requests.post(QUAY_REPOSITORY_API_ENDPOINT, json=data, headers=headers, timeout=MULLED_SOCKET_TIMEOUT)
    response.raise_for_status()


def quay_tag_metadata(namespace: str, pkg_name: str, session: Session | None = None) -> dict[str, dict[str, Any]]:
    """Return the tag metadata mapping (tag -> Quay metadata) for a repository."""
    data = quay_repository(namespace, pkg_name, session=session)

    if "error_type" in data and data["error_type"] == "invalid_token":
        return {}

    if "tags" not in data:
        raise Exception(f"Unexpected response from quay.io - no tags description found [{data}]")

    return data["tags"]


def quay_versions(namespace: str, pkg_name: str, session: Session | None = None) -> list[str]:
    """Get all version tags for a Docker image stored on quay.io for supplied package name."""
    tags = quay_tag_metadata(namespace, pkg_name, session=session)
    return [tag for tag in tags.keys() if tag != "latest"]


def quay_repository(namespace: str, pkg_name: str, session: Session | None = None) -> dict[str, Any]:
    assert namespace is not None
    assert pkg_name is not None
    url = f"{QUAY_REPOSITORY_API_ENDPOINT}/{namespace}/{pkg_name}"
    if not session:
        session = requests.Session()
    response = session.get(url, timeout=MULLED_SOCKET_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    return data


def quay_repositories(namespace: str) -> list[str]:
    """Return all public repository names in a Quay namespace."""
    log.debug(f"Querying {QUAY_REPOSITORY_API_ENDPOINT} for repos within {namespace}")
    next_page = None
    repo_names: list[str] = []
    repos_headers = {"Accept-encoding": "gzip", "Accept": "application/json"}
    while True:
        repos_parameters = {"public": "true", "namespace": namespace}
        if next_page:
            repos_parameters["next_page"] = next_page
        repos_response = requests.get(
            QUAY_REPOSITORY_API_ENDPOINT,
            headers=repos_headers,
            params=repos_parameters,
            timeout=MULLED_SOCKET_TIMEOUT,
        )
        repos_response.raise_for_status()
        repos_response_json = repos_response.json()
        repo_names.extend(repository["name"] for repository in repos_response_json["repositories"])
        next_page = repos_response_json.get("next_page")
        if not next_page:
            return repo_names


def _platform_cache(resolution_cache: Optional["ResolutionCache"]):
    if resolution_cache is None:
        return None
    if resolution_cache.mulled_resolution_cache is not None:
        return resolution_cache.mulled_resolution_cache._get_cache(
            "mulled_platform_cache", {"expire": QUAY_PLATFORM_CACHE_EXPIRY}
        )
    return resolution_cache


def _cache_get(cache: Any, key: str) -> Any:
    if cache is None:
        return None
    try:
        return cache.get(key)
    except KeyError:
        return None


def _cache_set(cache: Any, key: str, value: Any) -> None:
    if cache is None:
        return
    cache[key] = value


def quay_tag_metadata_cached(
    namespace: str,
    image: str,
    resolution_cache: Optional["ResolutionCache"] = None,
    session: Session | None = None,
) -> dict[str, dict[str, Any]]:
    cache = _platform_cache(resolution_cache)
    cache_key = f"tags:{namespace}/{image}"
    cached = _cache_get(cache, cache_key)
    if cached is not None:
        return cached
    metadata = quay_tag_metadata(namespace, image, session=session)
    _cache_set(cache, cache_key, metadata)
    return metadata


def quay_manifest_platforms(
    namespace: str,
    image: str,
    manifest_digest: str,
    resolution_cache: Optional["ResolutionCache"] = None,
    session: Session | None = None,
) -> frozenset[str] | None:
    """Return the Docker platforms supported by a manifest, or None if unknown."""
    cache = _platform_cache(resolution_cache)
    cache_key = f"manifest:{namespace}/{image}/{manifest_digest}"
    cached = _cache_get(cache, cache_key)
    if cached is not None:
        return frozenset(cached)

    url = f"{QUAY_REPOSITORY_API_ENDPOINT}/{namespace}/{image}/manifest/{manifest_digest}"
    if session is None:
        session = requests.Session()
    response = session.get(url, timeout=MULLED_SOCKET_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not data.get("is_manifest_list"):
        return None
    manifest_data_raw = data.get("manifest_data")
    if not manifest_data_raw:
        return None
    manifest_data = json.loads(manifest_data_raw)
    platforms: set[str] = set()
    for manifest in manifest_data.get("manifests", []):
        platform = manifest.get("platform") or {}
        os_name = platform.get("os")
        architecture = platform.get("architecture")
        variant = platform.get("variant")
        if os_name != "linux" or not architecture:
            continue
        if architecture == "arm" and variant:
            platforms.add(f"linux/arm/{variant}")
        else:
            platforms.add(f"linux/{architecture}")
    if not platforms:
        return None
    _cache_set(cache, cache_key, sorted(platforms))
    return frozenset(platforms)


def filter_tags_for_platform(
    tags: Iterable[str],
    target_platform: str | None = None,
    *,
    namespace: str | None = None,
    image: str | None = None,
    resolution_cache: Optional["ResolutionCache"] = None,
    session: Session | None = None,
) -> list[str]:
    """Keep tags compatible with the target Docker platform.

    Explicit platform suffixes are filtered first. Unsuffixed tags are verified
    against the registry manifest when metadata is available; unknown legacy
    unsuffixed tags remain acceptable on linux/amd64 only.
    """
    target = resolve_target_platform(target_platform)
    tag_list = list(tags)
    if not tag_list:
        return []

    tag_metadata: dict[str, dict[str, Any]] = {}
    metadata_available = False
    if namespace and image and resolution_cache is not None:
        try:
            tag_metadata = quay_tag_metadata_cached(namespace, image, resolution_cache, session)
            metadata_available = bool(tag_metadata)
        except Exception as e:
            log.debug(f"Unable to fetch tag metadata for {namespace}/{image}: {e}")

    filtered: list[str] = []
    for tag in tag_list:
        _, suffix_platform = split_platform_suffix(tag)
        if suffix_platform is not None:
            if suffix_platform == target:
                filtered.append(tag)
            continue

        platforms: frozenset[str] | None = None
        if metadata_available:
            metadata = tag_metadata.get(tag)
            if metadata:
                digest = metadata.get("manifest_digest")
                if digest:
                    try:
                        platforms = quay_manifest_platforms(namespace, image, digest, resolution_cache, session)
                    except Exception as e:
                        log.debug(f"Unable to inspect manifest for {namespace}/{image}:{tag}: {e}")

        if platforms is not None:
            if target in platforms:
                filtered.append(tag)
            continue

        # Unknown platform metadata: preserve legacy behaviour on the default
        # platform, but do not risk pulling an unsuffixed image on other
        # architectures unless we can verify it.
        if not metadata_available or target == DEFAULT_DOCKER_PLATFORM:
            filtered.append(tag)

    return filtered


def _namespace_has_repo_name(namespace: str, repo_name: str, resolution_cache: "ResolutionCache") -> bool:
    """
    Get all quay containers in the biocontainers repo
    """
    # resolution_cache.mulled_resolution_cache is the persistent variant of the resolution cache
    preferred_resolution_cache = resolution_cache.mulled_resolution_cache or resolution_cache
    cache_key = NAMESPACE_HAS_REPO_NAME_KEY
    if preferred_resolution_cache is not None:
        try:
            cached_namespace = preferred_resolution_cache.get(cache_key)
            if cached_namespace:
                return repo_name in cached_namespace
        except KeyError:
            # preferred_resolution_cache may be a beaker Cache instance, which
            # raises KeyError if key is not present on `.get`
            pass
    repo_names = quay_repositories(namespace)
    if preferred_resolution_cache is not None:
        preferred_resolution_cache[cache_key] = repo_names
    return repo_name in repo_names


def mulled_tags_for(
    namespace: str,
    image: str,
    tag_prefix: str | None = None,
    resolution_cache: Optional["ResolutionCache"] = None,
    session: Session | None = None,
    expire: float = QUAY_VERSIONS_CACHE_EXPIRY,
) -> list[str]:
    """Fetch remote tags available for supplied image name.

    The result will be sorted so newest tags are first.
    """
    if resolution_cache is not None:
        # Following check is pretty expensive against biocontainers... don't even bother doing it
        # if can't cache the response.
        if not _namespace_has_repo_name(namespace, image, resolution_cache):
            log.info(f"skipping mulled_tags_for [{image}] no repository")
            return []

    cache_key = TAG_CACHE_KEY
    if resolution_cache is not None:
        if resolution_cache.mulled_resolution_cache is not None:
            # Use persistent cache if possible. Since tags query is lightweight use a relatively short expiry time.
            resolution_cache = resolution_cache.mulled_resolution_cache._get_cache(
                "mulled_tag_cache", {"expire": expire}
            )
        assert resolution_cache is not None
        if cache_key not in resolution_cache:
            resolution_cache[cache_key] = collections.defaultdict(dict)
        tag_cache = resolution_cache.get(cache_key)
    else:
        tag_cache = collections.defaultdict(dict)

    tags_cached = False
    try:
        tags = tag_cache[namespace][image]
        tags_cached = True
    except KeyError:
        pass

    if not tags_cached:
        tags = quay_versions(namespace, image, session)
        tag_cache.setdefault(namespace, {})[image] = tags
        if resolution_cache is not None:
            # File-backed Beaker caches do not persist mutations made to a
            # previously retrieved value. Reassign it so subsequent resolver
            # requests (and Galaxy test applications) can reuse the response.
            resolution_cache[cache_key] = tag_cache

    if tag_prefix is not None:
        tags = [t for t in tags if t.startswith(tag_prefix)]
    tags = version_sorted(tags)
    return tags


def split_tag(tag: str) -> list[str]:
    """Split mulled image tag into conda version and conda build."""
    return tag.rsplit("--", 1)


def parse_tag(tag: str) -> PARSED_TAG:
    """Decompose tag of mulled images into version, build string, build number and platform."""
    version = tag.rsplit(":")[-1]
    version, platform = split_platform_suffix(version)
    build_string = "-1"
    build_number = -1
    if match := BUILD_NUMBER_REGEX.search(version):
        build_number = int(match.group(0))
    if "--" in version:
        version, build_string = version.rsplit("--", 1)
    elif "-" in version:
        # Should be mulled multi-container image tag
        version, build_string = version.rsplit("-", 1)
    else:
        # We don't have a build number, and the BUILD_NUMBER_REGEX above is only accurate for build strings,
        # so set build number to -1. Any matching image:version combination with a build number
        # will be considered newer.
        build_number = -1
    return PARSED_TAG(
        tag=tag,
        version=parse_version(version),
        build_string=parse_version(build_string),
        build_number=build_number,
        platform=platform,
    )


def version_sorted(elements: Iterable[str]) -> list[str]:
    """Sort iterable based on loose description of "version" from newest to oldest."""
    parsed_tags_iter = (parse_tag(tag) for tag in elements)
    sorted_tags = sorted(parsed_tags_iter, key=lambda tag: tag.build_string, reverse=True)
    sorted_tags = sorted(sorted_tags, key=lambda tag: tag.build_number, reverse=True)
    sorted_tags = sorted(sorted_tags, key=lambda tag: tag.version, reverse=True)
    return [e.tag for e in sorted_tags]


def build_target(
    package_name: str, version: str | None = None, build: str | None = None, tag: str | None = None
) -> CondaTarget:
    """Use supplied arguments to build a :class:`CondaTarget` object."""
    if tag is not None:
        assert version is None
        assert build is None
        version, build = split_tag(tag)

    # conda package and quay image names are lowercase
    return CondaTarget(package_name, version=version, build=build)


def conda_build_target_str(target: CondaTarget) -> str:
    rval = target.package
    if target.version:
        rval += f"={target.version}"

        if target.build:
            rval += f"={target.build}"

    return rval


def _simple_image_name(targets: list[CondaTarget], image_build: str | None = None) -> str:
    target = targets[0]
    suffix = ""
    if target.version is not None:
        build = target.build
        if build is None and image_build is not None and image_build != "0":
            # Special case image_build == "0", which has been built without a suffix
            print("WARNING: Hard-coding image build instead of using Conda build - this is not recommended.")
            build = image_build
        suffix += f":{target.version}"
        if build is not None:
            suffix += f"--{build}"
    return f"{target.package}{suffix}"


def v1_image_name(
    targets: Iterable[CondaTarget], image_build: str | None = None, name_override: str | None = None
) -> str:
    """Generate mulled hash version 1 container identifier for supplied arguments.

    If a single target is specified, simply use the supplied name and version as
    the repository name and tag respectively. If multiple targets are supplied,
    hash the package names and versions together as the repository name. For mulled
    version 1 containers the image build is the repository tag (if supplied).

    >>> single_targets = [build_target("samtools", version="1.3.1")]
    >>> v1_image_name(single_targets)
    'samtools:1.3.1'
    >>> multi_targets = [build_target("samtools", version="1.3.1"), build_target("bwa", version="0.7.13")]
    >>> v1_image_name(multi_targets)
    'mulled-v1-b06ecbd9141f0dbbc0c287375fc0813adfcbdfbd'
    >>> multi_targets_on_versionless = [build_target("samtools", version="1.3.1"), build_target("bwa")]
    >>> v1_image_name(multi_targets_on_versionless)
    'mulled-v1-bda945976caa5734347fbf7f35066d9f58519e0c'
    >>> multi_targets_versionless = [build_target("samtools"), build_target("bwa")]
    >>> v1_image_name(multi_targets_versionless)
    'mulled-v1-fe8faa35dbf6dc65a0f7f5d4ea12e31a79f73e40'
    """
    if name_override is not None:
        print(
            "WARNING: Overriding mulled image name, auto-detection of 'mulled' package attributes will fail to detect result."
        )
        return name_override

    targets = list(targets)
    if len(targets) == 1:
        return _simple_image_name(targets, image_build=image_build)
    else:
        targets_order = sorted(targets, key=lambda t: t.package)
        requirements_buffer = "\n".join(map(conda_build_target_str, targets_order))
        m = hashlib.sha1()
        m.update(requirements_buffer.encode())
        suffix = "" if not image_build else f":{image_build}"
        return f"mulled-v1-{m.hexdigest()}{suffix}"


def v2_image_name(
    targets: Iterable[CondaTarget], image_build: str | None = None, name_override: str | None = None
) -> str:
    """Generate mulled hash version 2 container identifier for supplied arguments.

    If a single target is specified, simply use the supplied name and version as
    the repository name and tag respectively. If multiple targets are supplied,
    hash the package names as the repository name and hash the package versions (if set)
    as the tag.

    >>> single_targets = [build_target("samtools", version="1.3.1")]
    >>> v2_image_name(single_targets)
    'samtools:1.3.1'
    >>> single_targets = [build_target("samtools", version="1.3.1", build="py_1")]
    >>> v2_image_name(single_targets)
    'samtools:1.3.1--py_1'
    >>> single_targets = [build_target("samtools", version="1.3.1")]
    >>> v2_image_name(single_targets, image_build="0")
    'samtools:1.3.1'
    >>> single_targets = [build_target("samtools", version="1.3.1", build="py_1")]
    >>> v2_image_name(single_targets, image_build="0")
    'samtools:1.3.1--py_1'
    >>> multi_targets = [build_target("samtools", version="1.3.1"), build_target("bwa", version="0.7.13")]
    >>> v2_image_name(multi_targets)
    'mulled-v2-fe8faa35dbf6dc65a0f7f5d4ea12e31a79f73e40:4d0535c94ef45be8459f429561f0894c3fe0ebcf'
    >>> multi_targets_on_versionless = [build_target("samtools", version="1.3.1"), build_target("bwa")]
    >>> v2_image_name(multi_targets_on_versionless)
    'mulled-v2-fe8faa35dbf6dc65a0f7f5d4ea12e31a79f73e40:b0c847e4fb89c343b04036e33b2daa19c4152cf5'
    >>> multi_targets_versionless = [build_target("samtools"), build_target("bwa")]
    >>> v2_image_name(multi_targets_versionless)
    'mulled-v2-fe8faa35dbf6dc65a0f7f5d4ea12e31a79f73e40'
    >>> targets_version_with_build = [build_target("samtools", version="1.3.1", build="h9071d68_10"), build_target("bedtools", version="2.26.0", build="0")]
    >>> v2_image_name(targets_version_with_build)
    'mulled-v2-8186960447c5cb2faa697666dc1e6d919ad23f3e:a6419f25efff953fc505dbd5ee734856180bb619'
    """

    if name_override is not None:
        print(
            "WARNING: Overriding mulled image name, auto-detection of 'mulled' package attributes will fail to detect result."
        )
        return name_override

    targets = list(targets)
    if len(targets) == 1:
        return _simple_image_name(targets, image_build=image_build)
    else:
        targets_order = sorted(targets, key=lambda t: t.package)
        package_name_buffer = "\n".join(t.package for t in targets_order)
        package_hash = hashlib.sha1()
        package_hash.update(package_name_buffer.encode())

        versions = (t.version for t in targets_order)
        if any(versions):
            # Only hash versions if at least one package has versions...
            version_name_buffer = "\n".join(t.version or "null" for t in targets_order)
            version_hash = hashlib.sha1()
            version_hash.update(version_name_buffer.encode())
            version_hash_str = version_hash.hexdigest()
        else:
            version_hash_str = ""

        if not image_build:
            build_suffix = ""
        elif version_hash_str:
            # tagged verson is <version_hash>-<build>
            build_suffix = f"-{image_build}"
        else:
            # tagged version is simply the build
            build_suffix = image_build
        suffix = ""
        if version_hash_str or build_suffix:
            suffix = f":{version_hash_str}{build_suffix}"
        return f"mulled-v2-{package_hash.hexdigest()}{suffix}"


class MulledNameMatch(NamedTuple):
    """A resolved remote mulled image name and whether it matched the request exactly.

    ``name`` is the unnamespaced image name (e.g. ``samtools:1.17--h0_0`` or
    ``mulled-v2-<hash>:<version_hash>-0``). ``exact`` is True when the tag matched the
    requested version / version-hash, False when it is a newest-available fallback.
    """

    name: str
    exact: bool


def _tag_version(tag: str) -> str:
    base_tag, _ = split_platform_suffix(tag)
    return split_tag(base_tag)[0]


def select_single_package_tag(
    tags: list[str], version: str | None, *, allow_newest_fallback: bool = False
) -> tuple[str | None, bool]:
    """Pick the best tag for a single-package repo (``tags`` newest-first).

    Returns ``(tag, exact)``: an exact version match when ``version`` is found, otherwise the
    newest tag with ``exact=False`` if ``allow_newest_fallback`` else ``(None, False)``.
    A version-level tag (without a conda build suffix) is preferred over
    build-specific tags when available.
    """
    if not tags:
        return None, False
    if version is not None:
        for tag in tags:
            base_tag, _ = split_platform_suffix(tag)
            if base_tag == version:
                return tag, True
        for tag in tags:
            if _tag_version(tag) == version:
                return tag, True
    if allow_newest_fallback:
        return tags[0], False
    return None, False


def select_mulled_v2_tag(
    tags: list[str], version_hash: str | None, *, allow_newest_fallback: bool = False
) -> tuple[str | None, bool]:
    """Pick the best tag for a ``mulled-v2`` repo (``tags`` newest-first).

    A mulled-v2 tag is ``<version_hash>-<build>``. With a ``version_hash`` an exact match is the
    newest tag carrying that hash; without one (e.g. v1 / unversioned) the newest tag *is* the
    canonical result (``exact=True`` -- there is no finer version to mismatch). When a requested
    ``version_hash`` isn't built, returns the newest tag with ``exact=False`` if
    ``allow_newest_fallback`` else ``(None, False)``.
    """
    if not tags:
        return None, False
    if version_hash:
        for tag in tags:
            base_tag, _ = split_platform_suffix(tag)
            if base_tag == version_hash:
                return tag, True
        for tag in tags:
            base_tag, _ = split_platform_suffix(tag)
            if base_tag == version_hash or base_tag.startswith(f"{version_hash}-"):
                return tag, True
        if allow_newest_fallback:
            return tags[0], False
        return None, False
    return tags[0], True


def find_remote_mulled_name(
    targets: list[CondaTarget],
    namespace: str,
    hash_func: Literal["v1", "v2"] = "v2",
    *,
    allow_newest_fallback: bool = False,
    resolution_cache: Optional["ResolutionCache"] = None,
    session: Session | None = None,
    target_platform: str | None = None,
) -> MulledNameMatch | None:
    """Resolve conda targets to a remote quay mulled image name (unnamespaced).

    Single target: the repo is the package name, matched by version. Multiple targets: the repo
    and version-hash come from :func:`v1_image_name` / :func:`v2_image_name`, matched by
    version-hash. With ``allow_newest_fallback`` the newest available tag is returned (with
    ``exact=False``) when there's no exact match; otherwise ``None``. Network errors from
    :func:`mulled_tags_for` propagate to the caller.
    """
    if len(targets) == 1:
        target = targets[0]
        tags = mulled_tags_for(namespace, target.package, resolution_cache=resolution_cache, session=session)
        tags = filter_tags_for_platform(
            tags,
            target_platform,
            namespace=namespace,
            image=target.package,
            resolution_cache=resolution_cache,
            session=session,
        )
        tag, exact = select_single_package_tag(tags, target.version, allow_newest_fallback=allow_newest_fallback)
        return MulledNameMatch(f"{target.package}:{tag}", exact) if tag is not None else None

    if hash_func == "v2":
        base_image_name = v2_image_name(targets)
    elif hash_func == "v1":
        base_image_name = v1_image_name(targets)
    else:
        raise Exception(f"Unimplemented mulled hash_func [{hash_func}]")

    if ":" in base_image_name:
        repo_name, version_hash = base_image_name.split(":", 1)
    else:
        repo_name, version_hash = base_image_name, None
    tags = mulled_tags_for(namespace, repo_name, resolution_cache=resolution_cache, session=session)
    tags = filter_tags_for_platform(
        tags,
        target_platform,
        namespace=namespace,
        image=repo_name,
        resolution_cache=resolution_cache,
        session=session,
    )
    tag, exact = select_mulled_v2_tag(tags, version_hash, allow_newest_fallback=allow_newest_fallback)
    return MulledNameMatch(f"{repo_name}:{tag}", exact) if tag is not None else None


def get_files_from_conda_package(url: str, filepaths: Iterable[str]) -> dict[str, bytes]:
    """
    Get content of specified files in a conda package.
    The url can be a path to a local file or an url.
    The filepaths is an iterable of paths to extract from the conda package, if
    found in it.
    Return a dictionary mapping each found filepath to the corresponding content
    (as bytes).
    """
    with requests.session() as session:
        # conda_package_streaming does not check the status of .tar.bz2 downloads,
        # so it would read an HTTP error page as a broken package.
        session.hooks["response"].append(_raise_for_status)
        try:
            stream = stream_conda_info(url)
        except FileNotFoundError:
            stream = stream_conda_info_from_url(url, session=session)
        ret = {}
        for tar, member in stream:
            if member.name in filepaths:
                ret[member.name] = tar.extractfile(member).read()
        return ret


def _raise_for_status(response: Response, *args: Any, **kwargs: Any) -> None:
    response.raise_for_status()


def split_container_name(name: str) -> list[str]:
    """
    Takes a container name (e.g. samtools:1.7--1) and returns a list (e.g. ['samtools', '1.7', '1'])
    >>> split_container_name('samtools:1.7--1')
    ['samtools', '1.7', '1']
    """
    return name.replace("--", ":").split(":")


class PrintProgress:
    def __init__(self) -> None:
        self.thread = threading.Thread(target=self.progress)
        self.stop = threading.Event()

    def progress(self) -> None:
        while not self.stop.is_set():
            print(".", end="")
            sys.stdout.flush()
            self.stop.wait(60)
        print("")

    def __enter__(self) -> "PrintProgress":
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop.set()
        self.thread.join()


image_name = v1_image_name  # deprecated

__all__ = (
    "build_target",
    "CONDA_IMAGE",
    "conda_build_target_str",
    "CondaInDockerContext",
    "DEFAULT_CHANNELS",
    "filter_tags_for_platform",
    "get_files_from_conda_package",
    "host_docker_platform",
    "image_name",
    "mulled_tags_for",
    "quay_manifest_platforms",
    "quay_tag_metadata",
    "quay_versions",
    "resolve_target_platform",
    "split_container_name",
    "split_platform_suffix",
    "split_tag",
    "v1_image_name",
    "v2_image_name",
    "version_sorted",
)
