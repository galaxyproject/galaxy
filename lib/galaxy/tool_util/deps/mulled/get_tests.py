#!/usr/bin/env python

"""
searches for tests for packages in the bioconda-recipes repo and on Anaconda, looking in different file locations. If no test can be found for the specified version, it will look for tests for other versions of the same package.

A shallow search (default for singularity and conda generation scripts) just checks once on Anaconda for the specified version.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import (
    Any,
    TypeVar,
)

import yaml
from yaml.scanner import ScannerError

from galaxy.util import requests
from galaxy.util.path import StrPath

Template: Callable[[str], Any] | None
UndefinedError: type[Exception]
try:
    from jinja2 import Template as _JinjaTemplate
    from jinja2.exceptions import UndefinedError as _JinjaUndefinedError
except ImportError:
    Template = None
    UndefinedError = Exception
else:
    Template = _JinjaTemplate
    UndefinedError = _JinjaUndefinedError

from galaxy.tool_util.deps.conda_util import (
    best_search_result,
    CondaTarget,
)
from galaxy.util import (
    check_github_api_response_rate_limit,
    unicodify,
)
from galaxy.util.commands import argv_to_str
from .mulled_build import conda_platform
from .util import (
    CondaInDockerContext,
    get_files_from_conda_package,
    MULLED_SOCKET_TIMEOUT,
    split_container_name,
)

INSTALL_JINJA_EXCEPTION = (
    "This mulled functionality required jinja2 but it is unavailable, install condatesting extras."
)


def get_commands_from_yaml(yaml_content: bytes) -> dict[str, Any] | None:
    """
    Parse tests from Conda's meta.yaml file contents
    """
    if Template is None:
        raise Exception(INSTALL_JINJA_EXCEPTION)
    package_tests = {}

    try:
        # we expect to get an input in bytes, so first decode to string; run the file through the jinja processing; load as yaml
        meta_yaml = yaml.safe_load(Template(yaml_content.decode("utf-8")).render())
    except (ScannerError, UndefinedError) as e:  # what about things like {{ compiler('cxx') }}
        logging.info(e, exc_info=True)
        return None
    try:
        if meta_yaml["test"]["commands"] != [None] and meta_yaml["test"]["commands"] is not None:
            package_tests["commands"] = meta_yaml["test"]["commands"]
    except (KeyError, TypeError):
        logging.info("Error reading commands")
    try:
        if meta_yaml["test"]["imports"] != [None] and meta_yaml["test"]["imports"] is not None:
            package_tests["imports"] = meta_yaml["test"]["imports"]
    except (KeyError, TypeError):
        logging.info("Error reading imports")

    if len(package_tests.get("commands", []) + package_tests.get("imports", [])) == 0:
        return None

    # need to know what scripting languages are needed to run the container
    package_tests["import_lang"] = "python -c"  # python by default
    try:
        requirements = list(meta_yaml["requirements"]["run"])
    except (KeyError, TypeError):
        logging.info("Error reading requirements", exc_info=True)
    else:
        for requirement in requirements:
            if requirement.split()[0] == "perl":
                package_tests["import_lang"] = "perl -e"
                break
            # elif ... :
            # other languages if necessary ... hopefully python and perl should suffice though
    return package_tests


def get_run_test(file: str) -> dict[str, Any]:
    r"""
    Get tests from a run_test.sh file
    """
    package_tests = {}
    package_tests["commands"] = [file.replace("\n", " && ")]
    return package_tests


def get_anaconda_url(container: str, anaconda_channel: str = "bioconda", conda_platform_str: str | None = None) -> str:
    """
    Download tarball from anaconda for test
    """
    if conda_platform_str is None:
        conda_platform_str = conda_platform()
    name = split_container_name(container)
    return f"https://anaconda.org/{anaconda_channel}/{name[0]}/{name[1]}/download/{conda_platform_str}/{'-'.join(name)}.tar.bz2"


def get_test_from_anaconda(url: str) -> dict[str, Any] | None:
    """
    Given the URL of an anaconda tarball, return tests
    """
    content_dict = get_files_from_conda_package(
        url, ["info/recipe/meta.yaml", "info/recipe/meta.yaml.template", "info/recipe/run_test.sh"]
    )
    content = content_dict.get("info/recipe/meta.yaml", content_dict.get("info/recipe/meta.yaml.template"))
    if content:
        package_tests = get_commands_from_yaml(content)
        if package_tests:
            return package_tests
    if "info/recipe/run_test.sh" in content_dict:
        return get_run_test(unicodify(content_dict["info/recipe/run_test.sh"]))
    return None


def find_anaconda_download_url(
    name: str,
    version: str,
    build: str | None = None,
    anaconda_channel: str = "bioconda",
    conda_platform_str: str | None = None,
) -> str | None:
    """
    Find the anaconda download url for a given package.
    """
    if conda_platform_str is None:
        conda_platform_str = conda_platform()
    r = requests.get(
        f"https://api.anaconda.org/package/{anaconda_channel}/{name}/files",
        timeout=MULLED_SOCKET_TIMEOUT,
    )
    r.raise_for_status()
    package_files = r.json()
    for package_file in reversed(package_files):
        if (
            package_file["version"] == version
            and (build is None or package_file["attrs"]["build"] == build)
            and package_file["attrs"]["subdir"] in [conda_platform_str, "noarch"]
        ):
            return f"https:{package_file['download_url']}"
    return None


def open_recipe_file(
    file: str, recipes_path: StrPath | None = None, github_repo: str = "bioconda/bioconda-recipes"
) -> bytes:
    """
    Open a file at a particular location and return its contents as bytes.
    """
    if recipes_path:
        return (Path(recipes_path) / file).read_bytes()
    else:  # if no clone of the repo is available locally, download from GitHub
        r = requests.get(
            f"https://raw.githubusercontent.com/{github_repo}/master/{file}",
            timeout=MULLED_SOCKET_TIMEOUT,
        )
        if r.status_code == 404:
            raise OSError
        else:
            return r.content


def _open_recipe_text(
    file: str, recipes_path: StrPath | None = None, github_repo: str = "bioconda/bioconda-recipes"
) -> str:
    return unicodify(open_recipe_file(file, recipes_path, github_repo))


def get_alternative_versions(
    filepath: str, filename: str, recipes_path: StrPath | None = None, github_repo: str = "bioconda/bioconda-recipes"
) -> list[str]:
    """
    Return files that match ``filepath/*/filename`` in the bioconda-recipes repository
    """
    if recipes_path:
        root = Path(recipes_path)
        return [str(p.relative_to(root)) for p in root.glob(f"{filepath}/*/{filename}")]
    # else use the GitHub API:
    versions: list[str] = []
    r = requests.get(
        f"https://api.github.com/repos/{github_repo}/contents/{filepath}",
        timeout=MULLED_SOCKET_TIMEOUT,
    )
    check_github_api_response_rate_limit(r)
    r.raise_for_status()
    for subfile in json.loads(r.text):
        if subfile["type"] == "dir":
            if (
                requests.get(
                    f"https://raw.githubusercontent.com/{github_repo}/master/{subfile['path']}/{filename}",
                    timeout=MULLED_SOCKET_TIMEOUT,
                ).status_code
                == 200
            ):
                versions.append(f"{subfile['path']}/{filename}")
    return versions


_T = TypeVar("_T")


def _identity(value: _T) -> _T:
    return value


def try_a_func(
    func1: Callable[..., dict[str, Any] | None],
    func2: Callable[..., Any],
    param: tuple[Any, ...],
    container: str,
) -> dict[str, Any] | None:
    """
    Try to perform a function (or actually a combination of two functions: first getting the file and then processing it)
    """
    try:
        result = func1(func2(*param))
    except OSError:
        return None
    if result:
        result["container"] = container
        return result
    return None


def deep_test_search(
    container: str,
    recipes_path: str | None = None,
    anaconda_channel: str = "bioconda",
    github_repo: str = "bioconda/bioconda-recipes",
    conda_platform_str: str | None = None,
) -> dict[str, Any]:
    """
    Look in bioconda-recipes repo as well as anaconda for the tests, checking in multiple possible locations. If no test is found for the specified version, search if other package versions have a test available.
    """
    if conda_platform_str is None:
        conda_platform_str = conda_platform()
    name_tuple = split_container_name(container)
    assert len(name_tuple) in (2, 3)
    name = name_tuple[0]
    version = name_tuple[1]
    build = name_tuple[2] if len(name_tuple) == 3 else None
    searches: list[tuple[Callable[..., dict[str, Any] | None], Callable[..., Any], tuple[Any, ...], str]] = [
        (
            get_commands_from_yaml,
            open_recipe_file,
            (f"recipes/{name}/{version}/meta.yaml", recipes_path, github_repo),
            container,
        ),
        (
            get_run_test,
            _open_recipe_text,
            (f"recipes/{name}/{version}/run_test.sh", recipes_path, github_repo),
            container,
        ),
        (
            get_commands_from_yaml,
            open_recipe_file,
            (f"recipes/{name}/meta.yaml", recipes_path, github_repo),
            container,
        ),
        (get_run_test, _open_recipe_text, (f"recipes/{name}/run_test.sh", recipes_path, github_repo), container),
        (get_test_from_anaconda, get_anaconda_url, (container, anaconda_channel, conda_platform_str), container),
    ]
    for search in searches:
        result = try_a_func(*search)
        if result:
            return result

    alt_versions = get_alternative_versions(f"recipes/{name}", "meta.yaml", recipes_path, github_repo)
    for alt_version in alt_versions:
        result = try_a_func(
            get_commands_from_yaml, open_recipe_file, (alt_version, recipes_path, github_repo), container
        )
        if result:
            return result

    alt_versions = get_alternative_versions(f"recipes/{name}", "run_test.sh", recipes_path, github_repo)
    for alt_version in alt_versions:
        result = try_a_func(get_run_test, _open_recipe_text, (alt_version, recipes_path, github_repo), container)
        if result:
            return result

    url = find_anaconda_download_url(
        name, version, build=build, anaconda_channel=anaconda_channel, conda_platform_str=conda_platform_str
    )
    result = try_a_func(get_test_from_anaconda, _identity, (url,), container)
    if result:
        return result

    # if everything fails
    return {"container": container}


def main_test_search(
    container: str,
    recipes_path: str | None = None,
    deep: bool = False,
    anaconda_channel: str = "bioconda",
    github_repo: str = "bioconda/bioconda-recipes",
    conda_platform_str: str | None = None,
) -> dict[str, Any]:
    """
    Download tarball from anaconda for test
    """
    if conda_platform_str is None:
        conda_platform_str = conda_platform()
    if deep:  # do a deep search
        return deep_test_search(container, recipes_path, anaconda_channel, github_repo, conda_platform_str)
    # else shallow
    result = try_a_func(
        get_test_from_anaconda, get_anaconda_url, (container, anaconda_channel, conda_platform_str), container
    )
    if result:
        return result
    return {"container": container}


def import_test_to_command_list(import_lang: str, import_: str) -> list[str]:
    if import_lang == "python -c":
        return ["python", "-c", f"import {import_}"]
    elif import_lang == "perl -e":
        return ["perl", "-e", f"use {import_}"]
    else:
        raise ValueError(f"Unsupported import_lang '{import_lang}'")


def hashed_test_search(
    container: str,
    recipes_path: str | None = None,
    deep: bool = False,
    anaconda_channel: str = "bioconda",
    github_repo: str = "bioconda/bioconda-recipes",
    conda_platform_str: str | None = None,
) -> dict[str, Any]:
    """
    Get test for hashed containers
    """
    if conda_platform_str is None:
        conda_platform_str = conda_platform()
    package_tests: dict[str, Any] = {"commands": [], "imports": [], "container": container, "import_lang": "python -c"}

    response = requests.get(
        f"https://raw.githubusercontent.com/BioContainers/multi-package-containers/master/combinations/{container}.tsv",
        timeout=MULLED_SOCKET_TIMEOUT,
    )
    response.raise_for_status()
    for line in response.text.splitlines():
        if not line.startswith("#"):
            break
    concatenated_targets = line.split("\t")[0]
    targets = concatenated_targets.split(",")
    packages = [target.split("=") for target in targets]

    conda_context = CondaInDockerContext(ensure_channels=[anaconda_channel])
    containers = []
    for package_name, package_version in packages:
        conda_target = CondaTarget(package_name, package_version)
        hit, exact = best_search_result(conda_target, conda_context, platform=conda_platform_str)
        if not hit or not exact:
            raise Exception(f"Could not find {conda_target}")
        build = hit["build"]
        if build:
            containers.append(f"{package_name}:{package_version}--{build}")
        else:
            containers.append(f"{package_name}:{package_version}")

    for container in containers:
        tests = main_test_search(container, recipes_path, deep, anaconda_channel, github_repo, conda_platform_str)
        package_tests["commands"] += tests.get("commands", [])  # not a very nice solution but probably the simplest
        # Given that this could be a mix of Python and Perl packages, translate imports to commands
        for imp in tests.get("imports", []):
            package_tests["commands"].append(argv_to_str(import_test_to_command_list(tests["import_lang"], imp)))

    return package_tests
