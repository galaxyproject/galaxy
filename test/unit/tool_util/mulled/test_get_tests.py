import os.path
from unittest import (
    mock,
    SkipTest,
)

import pytest

from galaxy.tool_util.deps.mulled.get_tests import (
    deep_test_search,
    find_anaconda_download_url,
    get_alternative_versions,
    get_anaconda_url,
    get_commands_from_yaml,
    get_run_test,
    get_test_from_anaconda,
    hashed_test_search,
    main_test_search,
    open_recipe_file,
)
from galaxy.util import (
    requests,
    smart_str,
)
from galaxy.util.unittest_utils import skip_on_network_error
from ..util import external_dependency_management

SCRIPT_DIRECTORY = os.path.dirname(__file__)

TEST_RECIPE = r"""
{% set name = "eagle" %}
package:
  name: '{{ name }}'
requirements:
  run:
    - python
    - flask
test:
  imports:
    - eagle
  commands:
    - eagle --help
"""
RECIPE_WITHOUT_TESTS = "package:\n  name: foo\n"
RUN_TEST = "#!/bin/bash\nfoo --help"
RUN_TEST_COMMANDS = ["#!/bin/bash && foo --help"]
RAW_GITHUB = "https://raw.githubusercontent.com/bioconda/bioconda-recipes/master"
GITHUB_API = "https://api.github.com/repos/bioconda/bioconda-recipes/contents"


@pytest.fixture
def remote_files(mocker):
    """Answer HTTP requests from a dict mapping URLs to (status code, body), and with a 404 for other URLs."""
    files: dict[str, tuple[int, str]] = {}

    def send(adapter, request, **kwargs):
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code, body = files.get(request.url, (404, "404: Not Found"))
        response._content = body.encode("utf-8")
        return response

    mocker.patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=send)
    return files


def test_get_commands_from_yaml():
    commands = get_commands_from_yaml(smart_str(TEST_RECIPE))
    assert commands and commands["imports"] == ["eagle"]
    assert commands and commands["commands"] == ["eagle --help"]
    assert commands and commands["import_lang"] == "python -c"


def test_get_run_test():
    commands = get_run_test(b' #!/bin/bash\npslScore 2> /dev/null || [[ "$?" == 255 ]]')
    assert commands["commands"] == [' #!/bin/bash && pslScore 2> /dev/null || [[ "$?" == 255 ]]']


def test_deep_test_search_downloaded_run_test(remote_files):
    remote_files[f"{RAW_GITHUB}/recipes/foo/1.0/meta.yaml"] = (200, RECIPE_WITHOUT_TESTS)
    remote_files[f"{RAW_GITHUB}/recipes/foo/1.0/run_test.sh"] = (200, RUN_TEST)
    assert deep_test_search("foo:1.0--0") == {"commands": RUN_TEST_COMMANDS, "container": "foo:1.0--0"}


@pytest.mark.parametrize("filename", ["meta.yaml", "run_test.sh"])
def test_deep_test_search_raises_on_github_outage(remote_files, filename):
    remote_files[f"{RAW_GITHUB}/recipes/foo/1.0/{filename}"] = (503, "<html>\n<title>Unicorn!</title>\n</html>")
    with pytest.raises(requests.exceptions.HTTPError, match="503 Server Error"):
        deep_test_search("foo:1.0--0")


def test_get_alternative_versions_raises_on_github_outage(remote_files):
    remote_files[f"{GITHUB_API}/recipes/foo"] = (
        200,
        '[{"type": "dir", "path": "recipes/foo/0.8"}, {"type": "dir", "path": "recipes/foo/0.9"}]',
    )
    remote_files[f"{RAW_GITHUB}/recipes/foo/0.9/meta.yaml"] = (200, TEST_RECIPE)
    assert get_alternative_versions("recipes/foo", "meta.yaml") == ["recipes/foo/0.9/meta.yaml"]
    remote_files[f"{RAW_GITHUB}/recipes/foo/0.8/meta.yaml"] = (503, "")
    with pytest.raises(requests.exceptions.HTTPError, match="503 Server Error"):
        get_alternative_versions("recipes/foo", "meta.yaml")


def test_main_test_search_raises_on_anaconda_outage(remote_files):
    # the package does not exist
    assert main_test_search("foo:1.0--0") == {"container": "foo:1.0--0"}
    remote_files[get_anaconda_url("foo:1.0--0")] = (503, "")
    with pytest.raises(requests.exceptions.HTTPError, match="503 Server Error"):
        main_test_search("foo:1.0--0")


def test_deep_test_search_local_recipes(tmp_path):
    recipe_dir = tmp_path / "recipes" / "foo" / "1.0"
    recipe_dir.mkdir(parents=True)
    (recipe_dir / "meta.yaml").write_text(RECIPE_WITHOUT_TESTS)
    (recipe_dir / "run_test.sh").write_text(RUN_TEST)
    tests = deep_test_search("foo:1.0--0", recipes_path=str(tmp_path))
    assert tests == {"commands": RUN_TEST_COMMANDS, "container": "foo:1.0--0"}

    (recipe_dir / "meta.yaml").write_text(TEST_RECIPE)
    tests = deep_test_search("foo:1.0--0", recipes_path=str(tmp_path))
    assert tests["commands"] == ["eagle --help"]
    assert tests["imports"] == ["eagle"]


def test_get_anaconda_url():
    url = get_anaconda_url("samtools:1.7--1", conda_platform_str="linux-64")
    assert url == "https://anaconda.org/bioconda/samtools/1.7/download/linux-64/samtools-1.7-1.tar.bz2"


def test_get_anaconda_url_delegates_to_conda_platform():
    with mock.patch("galaxy.tool_util.deps.mulled.get_tests.conda_platform", return_value="linux-aarch64"):
        url = get_anaconda_url("samtools:1.7--1")
    assert url == "https://anaconda.org/bioconda/samtools/1.7/download/linux-aarch64/samtools-1.7-1.tar.bz2"


@external_dependency_management
@skip_on_network_error
def test_get_test_from_anaconda():
    # test old fashion tar.bz2 package
    tests = get_test_from_anaconda(
        "https://anaconda.org/bioconda/samtools/1.3.1/download/linux-64/samtools-1.3.1-5.tar.bz2"
    )
    assert tests and tests["commands"] == ["samtools --help"]
    assert tests and tests["import_lang"] == "python -c"

    # test new conda package
    tests = get_test_from_anaconda(
        "https://anaconda.org/conda-forge/chopin2/1.0.7/download/noarch/chopin2-1.0.7-pyhd8ed1ab_1.conda"
    )
    assert tests and tests["commands"] == ["pip check", "chopin2 --version"]
    assert tests and tests["imports"] == ["chopin2"]
    assert tests and tests["import_lang"] == "python -c"

    # test for package defining tests in info/recipe/run_test.sh
    tests = get_test_from_anaconda(
        "https://anaconda.org/bioconda/mugsy/1.2.3/download/noarch/mugsy-1.2.3-hdfd78af_4.tar.bz2"
    )
    assert tests and tests["commands"] == [
        "#!/bin/bash &&  && export MUGSY_INSTALL=${PREFIX}/bin && mugsy -h | grep mugsy > /dev/null && mugsyWGA  --version && synchain-mugsy 2>&1 | grep mugsy > /dev/null && "
    ]  # This script is clearly broken, but the whole get_tests module is currently far from usable


@external_dependency_management
@skip_on_network_error
def test_find_anaconda_download_url():
    download_url = find_anaconda_download_url("2pg_cartesian", "1.0.0")
    assert download_url is None
    # anaconda decides the download host and path layout, so only check the scheme and the file
    download_url = find_anaconda_download_url("2pg_cartesian", "1.0.1")
    assert download_url is not None
    assert download_url.startswith("https://")
    assert "/linux-64/2pg_cartesian-1.0.1-" in download_url
    download_url = find_anaconda_download_url("2pg_cartesian", "1.0.1", "0")
    assert download_url is not None
    assert download_url.startswith("https://")
    assert download_url.endswith("/linux-64/2pg_cartesian-1.0.1-0.tar.bz2")


@external_dependency_management
@skip_on_network_error
def test_open_recipe_file():
    recipe = open_recipe_file("recipes/samtools/1.1/meta.yaml")
    assert b"samtools" in recipe


@external_dependency_management
@skip_on_network_error
def test_get_alternative_versions():
    local_versions = get_alternative_versions("recipes/my_recipe", "meta.yaml", recipes_path=SCRIPT_DIRECTORY)
    assert local_versions == ["recipes/my_recipe/1.0/meta.yaml"]

    try:
        versions = get_alternative_versions("recipes/bioblend", "meta.yaml")
    except Exception as e:
        if "API rate limit" in str(e):
            raise SkipTest("Hitting GitHub API rate limit")
        raise
    assert versions == ["recipes/bioblend/0.7.0/meta.yaml"]


@external_dependency_management
@skip_on_network_error
def test_deep_test_search():
    tests = deep_test_search("abundancebin:1.0.1--0")
    assert tests["commands"] == ["command -v abundancebin", 'abundancebin &> /dev/null || [[ "$?" == "255" ]]']
    assert tests["container"] == "abundancebin:1.0.1--0"
    assert tests["import_lang"] == "python -c"


@external_dependency_management
@skip_on_network_error
def test_main_test_search():
    tests = main_test_search("abundancebin:1.0.1--0")
    assert tests["commands"] == ["command -v abundancebin", 'abundancebin &> /dev/null || [[ "$?" == "255" ]]']
    assert tests["container"] == "abundancebin:1.0.1--0"
    assert tests["import_lang"] == "python -c"


@external_dependency_management
@skip_on_network_error
def test_hashed_test_search():
    tests = hashed_test_search(
        "mulled-v2-0560a8046fc82aa4338588eca29ff18edab2c5aa:c17ce694dd57ab0ac1a2b86bb214e65fedef760e-0"
    )
    assert tests["commands"] == ["bamtools --help", "samtools --help"]
    assert (
        tests["container"]
        == "mulled-v2-0560a8046fc82aa4338588eca29ff18edab2c5aa:c17ce694dd57ab0ac1a2b86bb214e65fedef760e-0"
    )
    assert tests["import_lang"] == "python -c"
    assert tests["imports"] == []
