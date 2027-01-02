"""Files of a repository are found when a directory above the repository has .hg or hgrc in its name."""

from pathlib import Path

import pytest

from galaxy.app_unittest_utils.galaxy_mock import MockApp
from galaxy.tool_shed.util.hg_util import get_config_from_disk
from galaxy.tool_shed.util.repository_util import get_absolute_path_to_file_in_repository
from galaxy.tools.repositories import ValidationContext
from tool_shed.context import ProvidesRepositoriesContext
from tool_shed.metadata.repository_metadata_manager import RepositoryMetadataManager
from tool_shed.tools.tool_validator import ToolValidator
from tool_shed.webapp.model import Repository
from ._util import (
    TEST_DATA_FILES,
    TestToolShedApp,
    upload,
)

COLUMN_MAKER = TEST_DATA_FILES / "repos" / "column_maker" / "1" / "column_maker.xml"


@pytest.fixture(params=["toolshedtestinstalltargetdhgrc7qn", "my.hgstuff"])
def parent_directory(request, tmp_path: Path) -> Path:
    path = tmp_path / request.param
    path.mkdir()
    return path


@pytest.fixture
def shed_app(parent_directory: Path) -> TestToolShedApp:
    return TestToolShedApp(str(parent_directory))


@pytest.fixture
def repository_directory(parent_directory: Path) -> Path:
    repository_directory = parent_directory / "repo"
    # os.walk may visit .hg first, so the files in it would be found if it was not skipped.
    for directory in (repository_directory / ".hg", repository_directory / "sub"):
        directory.mkdir(parents=True)
        (directory / "config.xml").write_text("<config/>")
    (repository_directory / ".hg" / "internal.loc.sample").write_text("")
    (repository_directory / ".hg" / "internal.xml").write_text("<config/>")
    (repository_directory / "sub" / "test.loc.sample").write_text("")
    return repository_directory


def test_upload_sets_metadata_and_removes_files(
    provides_repositories: ProvidesRepositoriesContext, new_repository: Repository, tmp_path: Path
):
    upload_directory = tmp_path / "upload"
    upload_directory.mkdir()
    (upload_directory / "column_maker.xml").write_text(COLUMN_MAKER.read_text())
    (upload_directory / "removed.txt").write_text("not in the second upload")
    upload(provides_repositories, new_repository, upload_directory, arcname=".")
    assert set(new_repository.hg_repo[b"tip"].manifest()) == {b"column_maker.xml", b"removed.txt"}

    repository_path = Path(new_repository.repo_path(provides_repositories.app))
    internal_tool = repository_path / ".hg" / "internal_tool.xml"
    internal_tool.write_text(COLUMN_MAKER.read_text())
    (upload_directory / "removed.txt").unlink()
    (upload_directory / "README").write_text("readme")
    upload(provides_repositories, new_repository, upload_directory, arcname=".")

    assert set(new_repository.hg_repo[b"tip"].manifest()) == {b"column_maker.xml", b"README"}
    assert internal_tool.exists()
    metadata = new_repository.downloadable_revisions[0].metadata
    assert [Path(tool["tool_config"]).name for tool in metadata["tools"]] == ["column_maker.xml"]
    assert [Path(readme).name for readme in metadata["readme_files"]] == ["README"]


def test_get_sample_files_from_disk(
    provides_repositories: ProvidesRepositoriesContext, new_repository: Repository, repository_directory: Path
):
    rmm = RepositoryMetadataManager(provides_repositories, repository=new_repository)
    _, sample_files = rmm.get_sample_files_from_disk(str(repository_directory))
    assert sample_files == [str(repository_directory / "sub" / "test.loc.sample")]


def test_copy_disk_sample_files_to_dir(repository_directory: Path, tmp_path: Path):
    destination = tmp_path / "destination"
    destination.mkdir()
    app = MockApp()
    with ValidationContext.from_app(app) as validation_context:
        sample_files = ToolValidator(validation_context).copy_disk_sample_files_to_dir(
            str(repository_directory), str(destination)
        )
    assert sample_files == ["test.loc.sample"]
    assert (destination / "test.loc.sample").exists()


def test_get_config_from_disk(repository_directory: Path):
    expected = str(repository_directory / "sub" / "config.xml")
    assert get_config_from_disk("config.xml", str(repository_directory)) == expected
    assert get_config_from_disk("internal.xml", str(repository_directory)) is None


def test_get_absolute_path_to_file_in_repository(repository_directory: Path):
    expected = str(repository_directory / "sub" / "config.xml")
    assert get_absolute_path_to_file_in_repository(str(repository_directory), "config.xml") == expected
    assert get_absolute_path_to_file_in_repository(str(repository_directory), "internal.xml") is None
