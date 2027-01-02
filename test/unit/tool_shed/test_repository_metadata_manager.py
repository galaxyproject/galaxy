from pathlib import Path

from tool_shed.context import ProvidesRepositoriesContext
from tool_shed.metadata import repository_metadata_manager
from tool_shed.webapp.model import Repository
from ._util import (
    provides_repositories_fixture,
    random_name,
    repository_fixture,
    TEST_DATA_FILES,
    TestToolShedApp,
    upload,
    upload_directories_to_repository,
    user_fixture,
)


def test_reset_simple(provides_repositories: ProvidesRepositoriesContext, new_repository: Repository):
    shed_app = provides_repositories.app
    upload_directories_to_repository(provides_repositories, new_repository, "column_maker")
    assert len(new_repository.downloadable_revisions) == 3
    assert "2:" in new_repository.revision()
    rmm = repository_metadata_manager.RepositoryMetadataManager(
        provides_repositories,
        repository=new_repository,
        resetting_all_metadata_on_repository=True,
        updating_installed_repository=False,
        persist=False,
    )
    repo_path = new_repository.repo_path(app=shed_app)
    rmm.reset_all_metadata_on_repository_in_tool_shed(repository_clone_url=repo_path)
    assert len(new_repository.downloadable_revisions) == 3


def test_reset_on_repo_with_uninstallable_revisions(
    provides_repositories: ProvidesRepositoriesContext, new_repository: Repository
):
    shed_app = provides_repositories.app
    upload_directories_to_repository(provides_repositories, new_repository, "column_maker_with_download_gaps")
    assert len(new_repository.downloadable_revisions) == 3
    assert "3:" in new_repository.revision()
    rmm = repository_metadata_manager.RepositoryMetadataManager(
        provides_repositories,
        repository=new_repository,
        resetting_all_metadata_on_repository=True,
        updating_installed_repository=False,
        persist=False,
    )
    repo_path = new_repository.repo_path(app=shed_app)
    rmm.reset_all_metadata_on_repository_in_tool_shed(repository_clone_url=repo_path)
    assert len(new_repository.downloadable_revisions) == 3


def test_reset_dm_with_uninstallable_revisions(
    provides_repositories: ProvidesRepositoriesContext, new_repository: Repository
):
    shed_app = provides_repositories.app
    upload_directories_to_repository(provides_repositories, new_repository, "data_manager_gaps")
    assert len(new_repository.downloadable_revisions) == 1
    assert "2:" in new_repository.revision()
    rmm = repository_metadata_manager.RepositoryMetadataManager(
        provides_repositories,
        repository=new_repository,
        resetting_all_metadata_on_repository=True,
        updating_installed_repository=False,
        persist=False,
    )
    repo_path = new_repository.repo_path(app=shed_app)
    rmm.reset_all_metadata_on_repository_in_tool_shed(repository_clone_url=repo_path)
    assert len(new_repository.downloadable_revisions) == 2


def test_upload_below_directory_with_hgrc_in_name(tmp_path):
    shed_app = TestToolShedApp(str(tmp_path / "my.hgrc"))
    user = user_fixture(shed_app, random_name())
    repository = repository_fixture(shed_app, user, random_name())
    trans = provides_repositories_fixture(shed_app, user)
    column_maker = Path(str(TEST_DATA_FILES / "repos" / "column_maker" / "1"))
    upload(trans, repository, column_maker, arcname="old")
    upload(trans, repository, column_maker, arcname="new")
    # The second upload replaces the files of the first one, and its tool is recorded.
    assert list(repository.hg_repo[b"tip"].manifest()) == [b"new/column_maker.xml"]
    assert len(repository.downloadable_revisions[-1].metadata["tools"]) == 1
