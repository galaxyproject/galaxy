import json
import os
import tarfile
import tempfile
from pathlib import Path

from galaxy.tool_util.parser import get_tool_source
from galaxy.util.compression_utils import CompressedFile
from galaxy.util.resources import resource_path
from galaxy_test.base import api_asserts
from galaxy_test.base.api_util import random_name
from tool_shed.test.base.api_util import create_user
from tool_shed.test.base.hg_operations import HgRepositoryOperations
from tool_shed.test.base.populators import (
    HasRepositoryId,
    repo_tars,
    TEST_DATA_REPO_FILES,
)
from tool_shed.util import hg_util
from tool_shed_client.schema import (
    CategorySummary,
    Repository,
    RepositoryIndexRequest,
    RepositoryPaginatedIndexRequest,
    RepositoryRevisionMetadata,
    UpdateRepositoryRequest,
)
from ..base.api import ShedApiTestCase
from ..base.populators import ToolShedPopulator

COLUMN_MAKER_PATH = resource_path(__name__, "../test_data/column_maker/column_maker.tar")


INDEXED_TOOL_XML = """<tool id="indexed_tool" name="indexed_tool" version="{version}">
    <command>echo $index</command>
    <inputs>
        <param name="index" type="select" label="Index">
            <options from_data_table="indexes" />
        </param>
    </inputs>
    <outputs>
        <data name="output" format="txt" />
    </outputs>
</tool>
"""

TOOL_DATA_TABLE_CONF = """<tables>
    <table name="indexes" comment_char="#">
        <columns>value, path</columns>
        <file path="tool-data/{loc}.loc" />
    </table>
</tables>
"""


def _upload_files(populator: ToolShedPopulator, repository: Repository, files: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory) / "repo"
        root.mkdir()
        for name, content in files.items():
            (root / name).write_text(content)
        archive = Path(directory) / "repo.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(root, arcname="repo")
        assert populator.upload_revision(repository, archive).is_ok


def _metadata_rows(populator: ToolShedPopulator, repository: Repository) -> dict[str, list[tuple[str, str]]]:
    return {
        row.changeset_revision: sorted((tool.id, tool.version) for tool in row.tools or [])
        for row in populator.get_metadata(repository, downloadable_only=False).root.values()
    }


# test_0000 tests commit_message  - find a way to test it here
class TestShedRepositoriesApi(ShedApiTestCase):
    def test_create(self):
        populator = self.populator
        category1_id = populator.new_category(prefix="testcreate").id
        populator.assert_category_has_n_repositories(category1_id, 0)

        populator.new_repository(category1_id)
        populator.assert_category_has_n_repositories(category1_id, 1)

        # Test creating repository with multiple categories
        category2_id = populator.new_category(prefix="testcreate").id
        populator.assert_category_has_n_repositories(category2_id, 0)
        populator.new_repository([category1_id, category2_id])
        populator.assert_category_has_n_repositories(category1_id, 2)
        populator.assert_category_has_n_repositories(category2_id, 1)

    def test_update_repository(self):
        populator = self.populator
        prefix = "testupdate"
        category_id = populator.new_category(prefix=prefix).id
        repository = populator.new_repository(category_id, prefix=prefix)
        repository_id = repository.id
        repository_update = populator.upload_revision(
            repository_id,
            COLUMN_MAKER_PATH,
        )
        assert repository_update.is_ok

    def test_update_repository_info(self):
        populator = self.populator
        prefix = "testupdateinfo"
        category_id = populator.new_category(prefix=prefix).id
        repository = populator.new_repository(category_id, prefix=prefix)
        repository_id = repository.id
        request = UpdateRepositoryRequest(homepage_url="https://www.google.com")
        update = populator.update(repository_id, request)
        assert update.homepage_url == "https://www.google.com"
        assert populator.get_repository(repository_id).homepage_url == "https://www.google.com"

    def test_push_collaborator_can_update_repository_info(self) -> None:
        populator = self.populator
        email = "publishcollaborator@galaxyproject.org"
        username = "publishcollaborator"
        password = "testPassword1"
        create_user(self.admin_api_interactor, {"email": email, "username": username, "password": password})
        interactor = self._api_interactor_by_credentials(email, password)
        collaborator = self._get_populator(interactor)
        category = populator.new_category(prefix="delegatepublishing")
        repository = populator.new_repository(category.id, prefix="delegatepublishing")
        request = UpdateRepositoryRequest(
            synopsis="Published by a push collaborator",
            homepage_url="https://example.org/tool",
            remote_repository_url="https://github.com/example/tool",
            category_ids=[category.id],
        )

        api_asserts.assert_status_code_is(collaborator.update_raw(repository, request), 403)
        populator.allow_user_to_push(repository, username)
        permissions = interactor.get(f"repositories/{repository.id}/permissions")
        api_asserts.assert_status_code_is_ok(permissions)
        assert permissions.json()["can_push"] is True
        assert permissions.json()["can_manage"] is False

        # Exercise the content upload followed by metadata PUT used by shed_update.
        assert collaborator.upload_revision(repository, COLUMN_MAKER_PATH).is_ok
        collaborator.update(repository, request)
        updated = populator.get_repository(repository.id)
        assert updated.owner == repository.owner
        assert updated.description == request.synopsis
        assert updated.homepage_url == request.homepage_url
        assert updated.remote_repository_url == request.remote_repository_url

        # Publishing permission does not grant control over collaborators or admins.
        response = interactor.post(f"repositories/{repository.id}/allow_push/{username}")
        api_asserts.assert_status_code_is(response, 403)
        api_asserts.assert_status_code_is(collaborator.add_admin_user_raw(repository, username), 403)

        populator.disallow_user_to_push(repository, username)
        request.synopsis = "Should not be applied after revocation"
        api_asserts.assert_status_code_is(collaborator.update_raw(repository, request), 403)
        assert populator.get_repository(repository.id).description == updated.description

    def test_update_repository_descriptions(self):
        populator = self.populator
        prefix = "testupdatedescriptions"
        category_id = populator.new_category(prefix=prefix).id
        repository = populator.new_repository(category_id, prefix=prefix)
        repository_id = repository.id
        request = UpdateRepositoryRequest(synopsis="new synopsis", description="new long description")
        update = populator.update(repository_id, request)
        assert update.description == "new synopsis"
        detailed = populator.get_repository(repository_id)
        assert detailed.description == "new synopsis"
        assert detailed.long_description == "new long description"

    def test_show_lists_categories_by_name(self):
        populator = self.populator
        name_base = random_name(prefix="testshowcategories")
        # Created out of order and in mixed case, as the list is sorted by name ignoring case
        beta = populator.new_category(name=f"{name_base} Beta")
        alpha = populator.new_category(name=f"{name_base} alpha")
        repository = populator.new_repository([beta.id, alpha.id])
        assert populator.get_repository(repository.id).categories == [
            CategorySummary(id=alpha.id, name=alpha.name),
            CategorySummary(id=beta.id, name=beta.name),
        ]

    def test_show_clone_url_clones(self):
        repository = self.populator.setup_column_maker_repo(prefix="testshowcloneurl")
        clone_url = self.populator.get_repository(repository.id).clone_url
        assert clone_url == f"{self.url.rstrip('/')}/repos/{repository.owner}/{repository.name}"
        clone_dir = os.path.join(tempfile.mkdtemp(), repository.name)
        success, message = hg_util.clone_repository(clone_url, clone_dir, "tip")
        assert success, message
        assert "column_maker.xml" in os.listdir(clone_dir)

    def test_update_category(self):
        populator = self.populator
        prefix = "testupdatecategory"

        old_category_id = populator.new_category(prefix=prefix).id
        new_category_id = populator.new_category(prefix=prefix).id

        populator.assert_category_has_n_repositories(old_category_id, 0)
        populator.assert_category_has_n_repositories(new_category_id, 0)

        repository = populator.new_repository(old_category_id, prefix=prefix)
        repository_id = repository.id

        populator.assert_category_has_n_repositories(old_category_id, 1)
        populator.assert_category_has_n_repositories(new_category_id, 0)

        request = UpdateRepositoryRequest(category_ids=[new_category_id])
        assert [category.id for category in populator.update(repository_id, request).categories] == [new_category_id]

        # does this mean we cannot remove categories?
        populator.assert_category_has_n_repositories(old_category_id, 0)
        populator.assert_category_has_n_repositories(new_category_id, 1)

    # used by getRepository in TS client.
    def test_metadata_simple(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoformetadata")
        repository_metadata = populator.get_metadata(repository)
        metadata_for_revisions = repository_metadata.root
        assert len(metadata_for_revisions) == 1
        only_key = list(metadata_for_revisions.keys())[0]
        assert only_key.startswith("0:")
        only_revision = list(metadata_for_revisions.values())[0]
        assert only_revision
        assert only_revision.downloadable
        assert not only_revision.malicious

    def test_metadata_invalid_tools(self):
        populator = self.populator
        repository = populator.setup_bismark_repo()
        repository_metadata = populator.get_metadata(repository)
        assert repository_metadata
        for _, value in repository_metadata.root.items():
            assert value.invalid_tools
            for invalid_tool in value.invalid_tools:
                assert invalid_tool.tool_config
                assert invalid_tool.error_message

    def test_index_simple(self):
        # Logic and typing is pretty different if given a tool id to search for - this should
        # be tested or dropped in v2.
        populator = self.populator
        repo = populator.setup_column_maker_repo(prefix="repoforindex")
        repository_id = repo.id
        show_response = self.api_interactor.get(f"repositories/{repository_id}")
        index_response = self.api_interactor.get("repositories")
        api_asserts.assert_status_code_is_ok(show_response)
        api_asserts.assert_status_code_is_ok(index_response)
        repository_ids = [r["id"] for r in index_response.json()]
        assert repository_id in repository_ids

        repository = self.populator.get_repository_for(repo.owner, repo.name)
        assert repository
        assert repository.owner == repo.owner
        assert repository.name == repo.name

    def test_index_pagination(self):
        populator = self.populator
        category1 = populator.new_category(prefix="paginatecat1")
        category2 = populator.new_category(prefix="paginatecat2")
        populator.setup_column_maker_repo(prefix="repoforindexpagination1", category_id=category1.id)
        populator.setup_column_maker_repo(prefix="repoforindexpagination2", category_id=category1.id)
        populator.setup_column_maker_repo(prefix="repoforindexpagination3", category_id=category2.id)
        populator.setup_column_maker_repo(prefix="repoforindexpagination4", category_id=category2.id)
        populator.setup_column_maker_repo(prefix="repoforindexpagination5", category_id=category2.id)
        request = RepositoryPaginatedIndexRequest(
            page=1,
            page_size=2,
            category_id=category1.id,
        )
        response = populator.repository_index_paginated(request)
        assert len(response.hits) == 2
        assert response.total_results == 2
        assert response.page == 1
        assert response.page_size == 2

        request.category_id = category2.id
        response = populator.repository_index_paginated(request)
        assert response.total_results == 3
        assert response.page == 1
        assert response.page_size == 2

        request.filter = "repoforindexpagination4"
        response = populator.repository_index_paginated(request)
        assert response.total_results == 1

    def test_index_sorting(self):
        populator = self.populator
        category1 = populator.new_category(prefix="paginatecat1")
        populator.setup_column_maker_repo(prefix="repoforsort_z", category_id=category1.id)
        populator.setup_column_maker_repo(prefix="repoforsort_a", category_id=category1.id)

        response = populator.repository_index(RepositoryIndexRequest())
        order_of_these = [r.name for r in response.root if r.name.startswith("repoforsort")]
        assert "_a" in order_of_these[0]
        assert "_z" in order_of_these[1]

        response = populator.repository_index(RepositoryIndexRequest(sort_desc=True))
        order_of_these = [r.name for r in response.root if r.name.startswith("repoforsort")]
        assert "_z" in order_of_these[0]
        assert "_a" in order_of_these[1]

        # test recently created query
        response = populator.repository_index(RepositoryIndexRequest(sort_desc=True, sort_by="create_time"))
        order_of_these = [r.name for r in response.root if r.name.startswith("repoforsort")]
        assert "_a" in order_of_these[0]
        assert "_z" in order_of_these[1]

    def test_allow_push(self):
        populator = self.populator
        request = {
            "email": "sharewith@galaxyproject.org",
            "username": "sharewith",
            "password": "pAssworD1",
        }
        create_user(self.admin_api_interactor, request)
        request = {
            "email": "alsosharewith@galaxyproject.org",
            "username": "alsosharewith",
            "password": "pAssworD2",
        }
        create_user(self.admin_api_interactor, request)

        repo = populator.setup_column_maker_repo(prefix="repoforindex")
        assert "sharewith" not in populator.get_usernames_allowed_to_push(repo)
        assert "alsosharewith" not in populator.get_usernames_allowed_to_push(repo)

        populator.allow_user_to_push(repo, "sharewith")
        assert "sharewith" in populator.get_usernames_allowed_to_push(repo)
        assert "alsosharewith" not in populator.get_usernames_allowed_to_push(repo)

        populator.allow_user_to_push(repo, "alsosharewith")
        assert "sharewith" in populator.get_usernames_allowed_to_push(repo)
        assert "alsosharewith" in populator.get_usernames_allowed_to_push(repo)

        populator.disallow_user_to_push(repo, "sharewith")
        assert "sharewith" not in populator.get_usernames_allowed_to_push(repo)
        assert "alsosharewith" in populator.get_usernames_allowed_to_push(repo)

    def test_set_malicious(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoformalicious")

        only_revision = self._get_only_revision(repository)
        assert only_revision.downloadable
        assert not only_revision.malicious

        assert not populator.tip_is_malicious(repository)
        populator.set_malicious(repository, only_revision.changeset_revision)
        assert populator.tip_is_malicious(repository)
        populator.unset_malicious(repository, only_revision.changeset_revision)
        assert not populator.tip_is_malicious(repository)

    def test_set_deprecated(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repofordeprecated")
        assert not repository.deprecated
        assert not populator.is_deprecated(repository)
        populator.set_deprecated(repository)
        assert populator.is_deprecated(repository)
        populator.unset_deprecated(repository)
        assert not populator.is_deprecated(repository)

    def test_install_info(self):
        # actually installing requires a whole Galaxy setup and the install manager but
        # we can test the response validates against the future facing InstallInfo pydandic
        # models.
        populator = self.populator
        repo = populator.setup_column_maker_and_get_metadata(prefix="repoforinstallinfo")
        populator.get_install_info(repo)

    def test_install_info_is_cacheable(self):
        populator = self.populator
        repo = populator.setup_column_maker_and_get_metadata(prefix="repoforinstallinfocache")

        for path in (
            "repositories/get_repository_revision_install_info",
            "repositories/install_info",
        ):
            response = populator.get_install_info_raw(repo, path=path)
            api_asserts.assert_status_code_is_ok(response)
            etag = response.headers["ETag"]
            assert response.headers["Cache-Control"] == "public, max-age=86400"

            for tag in (etag, f"W/{etag}", f'"unrelated", {etag}'):
                not_modified = populator.get_install_info_raw(repo, path=path, headers={"If-None-Match": tag})
                assert not_modified.status_code == 304
                assert not_modified.content == b""
                assert not_modified.headers["ETag"] == etag

            stale = populator.get_install_info_raw(repo, path=path, headers={"If-None-Match": '"nolongercurrent"'})
            api_asserts.assert_status_code_is_ok(stale)
            assert stale.content == response.content

    def test_install_info_etag_tracks_the_revision(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoforinstallinfoetag")
        first_metadata = populator.get_metadata(repository, True)
        first_etag = populator.get_install_info_raw(first_metadata).headers["ETag"]

        populator.update_column_maker_repo(repository)
        second_metadata = populator.get_metadata(repository, True)
        second_etag = populator.get_install_info_raw(second_metadata).headers["ETag"]

        assert second_metadata.latest_revision.changeset_revision != first_metadata.latest_revision.changeset_revision
        assert second_etag != first_etag
        assert populator.get_install_info_raw(first_metadata).headers["ETag"] == first_etag

    def test_get_ordered_installable_revisions(self):
        # Used in ephemeris...
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoforindex")
        assert repository.owner
        assert repository.name
        revisions = populator.get_ordered_installable_revisions(repository.owner, repository.name)
        assert len(revisions.root) == 1

    def test_reset_on_repository(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoforreseta")
        assert repository.owner
        assert repository.name
        revisions = populator.get_ordered_installable_revisions(repository.owner, repository.name)
        assert len(revisions.root) == 1
        metadata_response = populator.reset_metadata(repository)
        assert metadata_response.start_time
        assert metadata_response.stop_time
        assert metadata_response.status == "ok"
        assert len(metadata_response.repository_status) == 1
        revisions = populator.get_ordered_installable_revisions(repository.owner, repository.name)
        assert len(revisions.root) == 1

    def test_reset_ignores_tools_shipped_only_as_samples(self):
        populator = self.populator
        repository = populator.new_repository(populator.new_category().id)
        filter_tool = TEST_DATA_REPO_FILES.joinpath("repos/column_maker_subset/2/filter_tool.xml").read_text()
        _upload_files(populator, repository, {"filter_tool.xml.sample": filter_tool})
        column_maker = TEST_DATA_REPO_FILES.joinpath("repos/column_maker/1/column_maker.xml").read_text()
        _upload_files(populator, repository, {"column_maker.xml": column_maker})
        rows = _metadata_rows(populator, repository)
        assert {tool_id for tools in rows.values() for tool_id, _ in tools} == {"Add_a_column1"}
        reset_response = populator.reset_metadata(repository)
        rows = _metadata_rows(populator, repository)
        assert {tool_id for tools in rows.values() for tool_id, _ in tools} == {"Add_a_column1"}
        assert reset_response.status == "ok"

    def test_reset_reads_sample_files_from_each_revision(self):
        populator = self.populator
        repository = populator.new_repository(populator.new_category().id)
        for version, loc in [("1.0", "first"), ("2.0", "second")]:
            _upload_files(
                populator,
                repository,
                {
                    "indexed_tool.xml": INDEXED_TOOL_XML.format(version=version),
                    "tool_data_table_conf.xml.sample": TOOL_DATA_TABLE_CONF.format(loc=loc),
                    f"{loc}.loc.sample": "",
                },
            )
        rows = _metadata_rows(populator, repository)
        assert sorted(rows.values()) == [[("indexed_tool", "1.0")], [("indexed_tool", "2.0")]]
        reset_response = populator.reset_metadata(repository)
        assert _metadata_rows(populator, repository) == rows
        assert reset_response.status == "ok"

    def test_repository_search(self):
        populator = self.populator
        repository = populator.setup_column_maker_repo(prefix="repoforreposearch")
        populator.reindex()
        results = populator.repo_search_query("repoforreposearch")
        assert len(results.hits) == 1
        first_hit = results.hits[0]
        assert first_hit.repository.name == repository.name
        assert first_hit.repository.times_downloaded == 0

    def test_repo_tars(self):
        for index, repo_path in enumerate(repo_tars("column_maker")):
            with CompressedFile(repo_path) as cf:
                path = cf.extract(tempfile.mkdtemp())
            tool_xml_path = os.path.join(path, "column_maker.xml")
            tool_source = get_tool_source(config_file=tool_xml_path)
            tool_version = tool_source.parse_version()
            if index == 0:
                assert tool_version == "1.1.0"
            elif index == 1:
                assert tool_version == "1.2.0"
            elif index == 2:
                assert tool_version == "1.3.0"
            else:
                raise AssertionError("Wrong number of repo tars returned...")

    def test_readmes(self):
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker_with_readme")
        only_revision = self._get_only_revision(repository)
        populator.assert_has_n_installable_revisions(repository, 1)
        response = self.api_interactor.get(
            f"repositories/{repository.id}/revisions/{only_revision.changeset_revision}/readmes"
        )
        api_asserts.assert_status_code_is_ok(response)
        readme_dicts = response.json()
        assert "readme.txt" in readme_dicts

    def test_reset_on_simple_repository(self):
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")
        populator.assert_has_n_installable_revisions(repository, 3)
        response = self.api_interactor.post(
            "repositories/reset_metadata_on_repository", data={"repository_id": repository.id}
        )
        api_asserts.assert_status_code_is_ok(response)
        populator.assert_has_n_installable_revisions(repository, 3)

    def test_reset_with_uninstallable_revisions(self):
        populator = self.populator
        # setup a repository with 4 revisions but only 3 installable ones due to no version change in a tool
        repository = populator.setup_test_data_repo("column_maker_with_download_gaps")
        populator.assert_has_n_installable_revisions(repository, 3)
        response = self.api_interactor.post(
            "repositories/reset_metadata_on_repository", data={"repository_id": repository.id}
        )
        api_asserts.assert_status_code_is_ok(response)
        populator.assert_has_n_installable_revisions(repository, 3)

    def test_reset_all_v2(self):
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker_with_download_gaps")
        populator.assert_has_n_installable_revisions(repository, 3)
        response = self.api_interactor.post("repositories/reset_metadata_on_repositories", json={})
        api_asserts.assert_status_code_is_ok(response)
        populator.assert_has_n_installable_revisions(repository, 3)

    def test_reset_metadata_dry_run(self):
        """Verify dry_run=True returns success but doesn't modify repository."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")
        populator.assert_has_n_installable_revisions(repository, 3)

        response = self.api_interactor.post(
            f"repositories/{repository.id}/reset_metadata",
            params={"dry_run": True},
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()
        assert result["status"] == "ok"
        assert result["dry_run"] is True
        assert "Would reset" in result["repository_status"][0]
        # changeset_details should be None when verbose=False (default)
        assert result.get("changeset_details") is None

        # Revisions should still be there (nothing changed)
        populator.assert_has_n_installable_revisions(repository, 3)

    def test_reset_metadata_verbose(self):
        """Verify verbose=True returns per-changeset details."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")

        response = self.api_interactor.post(
            f"repositories/{repository.id}/reset_metadata",
            params={"verbose": True},
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()
        assert result["status"] == "ok"
        assert result["changeset_details"] is not None
        assert len(result["changeset_details"]) >= 1

        # Verify changeset detail structure
        for detail in result["changeset_details"]:
            assert "changeset_revision" in detail
            assert "numeric_revision" in detail
            assert "comparison_result" in detail or "error" in detail

    def test_reset_metadata_dry_run_and_verbose(self):
        """Verify dry_run + verbose returns details without persisting."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker_with_download_gaps")
        populator.assert_has_n_installable_revisions(repository, 3)

        response = self.api_interactor.post(
            f"repositories/{repository.id}/reset_metadata",
            params={"dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()

        assert result["dry_run"] is True
        assert result["changeset_details"] is not None
        assert len(result["changeset_details"]) > 0

        # Verify repo unchanged
        populator.assert_has_n_installable_revisions(repository, 3)

    def test_reset_metadata_legacy_endpoint_with_dry_run(self):
        """Verify legacy endpoint supports dry_run in request body."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")

        response = self.api_interactor.post(
            "repositories/reset_metadata_on_repository",
            json={"repository_id": repository.id, "dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()

        assert result["dry_run"] is True
        assert result["changeset_details"] is not None

    def test_reset_metadata_verbose_includes_before_after(self):
        """Verify verbose=True returns repository_metadata_before and after snapshots."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")

        response = self.api_interactor.post(
            f"repositories/{repository.id}/reset_metadata",
            params={"verbose": True},
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()

        # Verify before/after are present
        assert "repository_metadata_before" in result
        assert "repository_metadata_after" in result
        assert result["repository_metadata_before"] is not None
        assert result["repository_metadata_after"] is not None

        # Verify structure - should have revision keys
        before = result["repository_metadata_before"]
        after = result["repository_metadata_after"]
        assert len(before) > 0
        assert len(after) > 0

        # Verify each revision has tools with tool_config
        for _rev_key, rev_data in after.items():
            if rev_data.get("tools"):
                for tool in rev_data["tools"]:
                    assert "tool_config" in tool

    def test_reset_metadata_non_verbose_omits_before_after(self):
        """Verify verbose=False (default) omits before/after metadata."""
        populator = self.populator
        repository = populator.setup_test_data_repo("column_maker")

        response = self.api_interactor.post(
            f"repositories/{repository.id}/reset_metadata",
        )
        api_asserts.assert_status_code_is_ok(response)
        result = response.json()

        # Before/after should be None when not verbose
        assert result.get("repository_metadata_before") is None
        assert result.get("repository_metadata_after") is None

    def _get_only_revision(self, repository: HasRepositoryId) -> RepositoryRevisionMetadata:
        populator = self.populator
        repository_metadata = populator.get_metadata(repository)
        metadata_for_revisions = repository_metadata.root
        assert len(metadata_for_revisions) == 1
        only_key = list(metadata_for_revisions.keys())[0]
        assert only_key.startswith("0:")
        only_revision = list(metadata_for_revisions.values())[0]
        assert only_revision
        return only_revision

    def test_generate_frontend_fixtures(self):
        """Generate JSON fixture files for frontend unit tests.

        This test captures real API responses and writes them to JSON files that can be
        used as typed mock data in Vitest unit tests for MetadataInspector components.

        By default, fixtures are written to a temp directory and the path is printed.
        To write fixtures to the frontend test directory, set:

            TOOL_SHED_FIXTURE_OUTPUT_DIR=packages/tool_shed/src/tool_shed/webapp/frontend/src/components/MetadataInspector/__fixtures__

        The generated fixtures include:
        - repository_metadata_column_maker.json: Multi-revision repo with tools (RepositoryMetadata)
        - repository_metadata_bismark.json: Repo with invalid_tools (RepositoryMetadata)
        - reset_metadata_preview.json: Dry-run reset response for column_maker (ResetMetadataOnRepositoryResponse)
        - reset_metadata_applied.json: Applied reset response for column_maker (ResetMetadataOnRepositoryResponse)
        - reset_metadata_bismark.json: Dry-run reset response for bismark (ResetMetadataOnRepositoryResponse)
        """
        populator = self.populator
        output_dir = os.environ.get("TOOL_SHED_FIXTURE_OUTPUT_DIR", tempfile.mkdtemp(prefix="ts_fixtures_"))
        os.makedirs(output_dir, exist_ok=True)

        # 1. RepositoryMetadata - column_maker (multi-revision with tools)
        column_maker_repo = populator.setup_test_data_repo("column_maker")
        metadata_response = self.api_interactor.get(
            f"repositories/{column_maker_repo.id}/metadata?downloadable_only=false"
        )
        api_asserts.assert_status_code_is_ok(metadata_response)
        column_maker_metadata = metadata_response.json()
        assert len(column_maker_metadata) >= 3, "column_maker should have 3+ revisions"

        with open(os.path.join(output_dir, "repository_metadata_column_maker.json"), "w") as f:
            json.dump(column_maker_metadata, f, indent=2)

        # 2. RepositoryMetadata - bismark (with invalid_tools)
        bismark_repo = populator.setup_bismark_repo()
        assert not isinstance(bismark_repo, str)  # type narrowing for mypy
        bismark_response = self.api_interactor.get(f"repositories/{bismark_repo.id}/metadata?downloadable_only=false")
        api_asserts.assert_status_code_is_ok(bismark_response)
        bismark_metadata = bismark_response.json()
        # Verify it has invalid_tools
        has_invalid = any(rev.get("invalid_tools") for rev in bismark_metadata.values())
        assert has_invalid, "bismark should have invalid_tools"

        with open(os.path.join(output_dir, "repository_metadata_bismark.json"), "w") as f:
            json.dump(bismark_metadata, f, indent=2)

        # 3. ResetMetadataOnRepositoryResponse - dry_run preview
        preview_response = self.api_interactor.post(
            f"repositories/{column_maker_repo.id}/reset_metadata",
            params={"dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(preview_response)
        preview_data = preview_response.json()
        assert preview_data["dry_run"] is True
        assert preview_data["changeset_details"] is not None

        with open(os.path.join(output_dir, "reset_metadata_preview.json"), "w") as f:
            json.dump(preview_data, f, indent=2)

        # 4. ResetMetadataOnRepositoryResponse - applied (non-dry-run)
        # Use a fresh repo so we don't affect other tests
        apply_repo = populator.setup_test_data_repo("column_maker")
        apply_response = self.api_interactor.post(
            f"repositories/{apply_repo.id}/reset_metadata",
            params={"dry_run": False, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(apply_response)
        apply_data = apply_response.json()
        assert apply_data["dry_run"] is False
        assert apply_data["changeset_details"] is not None

        with open(os.path.join(output_dir, "reset_metadata_applied.json"), "w") as f:
            json.dump(apply_data, f, indent=2)

        # 5. ResetMetadataOnRepositoryResponse - bismark (has invalid_tools, tool dependencies)
        bismark_reset_response = self.api_interactor.post(
            f"repositories/{bismark_repo.id}/reset_metadata",
            params={"dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(bismark_reset_response)
        bismark_reset_data = bismark_reset_response.json()
        assert bismark_reset_data["dry_run"] is True
        assert bismark_reset_data["changeset_details"] is not None

        with open(os.path.join(output_dir, "reset_metadata_bismark.json"), "w") as f:
            json.dump(bismark_reset_data, f, indent=2)

        # 6. ResetMetadataOnRepositoryResponse - unchanged (has "equal" comparison_result)
        # This repo has identical tool XML in revisions 1 and 2, producing comparison_result: "equal"
        unchanged_repo = populator.setup_test_data_repo("column_maker_unchanged")
        unchanged_reset_response = self.api_interactor.post(
            f"repositories/{unchanged_repo.id}/reset_metadata",
            params={"dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(unchanged_reset_response)
        unchanged_reset_data = unchanged_reset_response.json()
        assert unchanged_reset_data["dry_run"] is True
        assert unchanged_reset_data["changeset_details"] is not None
        # Verify we got an "equal" comparison - this is the whole point of this fixture
        has_equal = any(d.get("comparison_result") == "equal" for d in unchanged_reset_data["changeset_details"])
        assert has_equal, "column_maker_unchanged should produce 'equal' comparison_result"

        with open(os.path.join(output_dir, "reset_metadata_unchanged.json"), "w") as f:
            json.dump(unchanged_reset_data, f, indent=2)

        # 7. ResetMetadataOnRepositoryResponse - subset (has "subset" comparison_result)
        # This repo adds a new tool in revision 2 without changing existing tool,
        # so revision 1's metadata is a subset of revision 2's metadata
        subset_repo = populator.setup_test_data_repo("column_maker_subset")
        subset_reset_response = self.api_interactor.post(
            f"repositories/{subset_repo.id}/reset_metadata",
            params={"dry_run": True, "verbose": True},
        )
        api_asserts.assert_status_code_is_ok(subset_reset_response)
        subset_reset_data = subset_reset_response.json()
        assert subset_reset_data["dry_run"] is True
        assert subset_reset_data["changeset_details"] is not None
        # Verify we got a "subset" comparison - this is the whole point of this fixture
        has_subset = any(d.get("comparison_result") == "subset" for d in subset_reset_data["changeset_details"])
        assert has_subset, "column_maker_subset should produce 'subset' comparison_result"

        with open(os.path.join(output_dir, "reset_metadata_subset.json"), "w") as f:
            json.dump(subset_reset_data, f, indent=2)

        # 8. ResetMetadataOnRepositoryResponse - direct_push (has "created" record_operation)
        # This repo is created via API (creates metadata), then modified via direct hg push
        # (no metadata created). Reset should show record_operation: "created" for the pushed changeset.
        # NOTE: Requires TOOL_SHED_CONFIG_CONFIG_HG_FOR_DEV=1 when starting the tool shed.
        direct_push_repo = populator.setup_test_data_repo("column_maker_direct_push")
        # Clone the repo locally
        clone_dir = tempfile.mkdtemp(prefix="hg_clone_")
        hg_ops = HgRepositoryOperations(
            shed_url=self.url,
            username=direct_push_repo.owner,
            password="testpass",  # Default test password
        )
        hg_ops.clone_repo(direct_push_repo.owner, direct_push_repo.name, clone_dir)
        # Modify the tool and push via hg - this creates a changeset WITHOUT metadata
        updated_tool_xml = """<tool id="Add_a_column1" name="Compute" version="1.1.0">
  <description>an expression on every row</description>
  <command interpreter="python">
    column_maker.py $input $out_file1 "$cond" $round ${input.metadata.columns} "${input.metadata.column_types}"
  </command>
  <inputs>
    <param name="cond" size="40" type="text" value="c3-c2" label="Add expression"/>
    <param format="tabular" name="input" type="data" label="as a new column to" help="Query missing? See TIP below"/>
    <param name="round" type="select" label="Round result?">
      <option value="no">NO</option>
      <option value="yes">YES</option>
    </param>
  </inputs>
  <outputs>
    <data format="input" name="out_file1" metadata_source="input"/>
  </outputs>
  <help>
Computes an expression for every row and appends result as new column.
Now with improved help text!
</help>
</tool>
"""
        hg_ops.add_and_commit(
            clone_dir,
            {"column_maker.xml": updated_tool_xml},
            "Update to version 1.1.0",
        )
        try:
            hg_ops.push(clone_dir, direct_push_repo.owner, direct_push_repo.name)
        except Exception as e:
            if "authorization failed" in str(e):
                print("\n  WARNING: Skipping fixture #8 (reset_metadata_direct_push.json)")
                print("  Push authorization failed. Start tool shed with:")
                print("    TOOL_SHED_CONFIG_CONFIG_HG_FOR_DEV=1")
            else:
                raise
        else:
            # Reset metadata - should show "created" for the pushed changeset
            direct_push_reset_response = self.api_interactor.post(
                f"repositories/{direct_push_repo.id}/reset_metadata",
                params={"dry_run": True, "verbose": True},
            )
            api_asserts.assert_status_code_is_ok(direct_push_reset_response)
            direct_push_reset_data = direct_push_reset_response.json()
            assert direct_push_reset_data["dry_run"] is True
            assert direct_push_reset_data["changeset_details"] is not None
            # Verify we got a "created" record_operation - this is the whole point of this fixture
            has_created = any(
                d.get("record_operation") == "created" for d in direct_push_reset_data["changeset_details"]
            )
            assert has_created, "direct_push should produce 'created' record_operation"

            with open(os.path.join(output_dir, "reset_metadata_direct_push.json"), "w") as f:
                json.dump(direct_push_reset_data, f, indent=2)

        print(f"\nFixtures written to: {output_dir}")
        print("Files generated:")
        for filename in sorted(os.listdir(output_dir)):
            filepath = os.path.join(output_dir, filename)
            size = os.path.getsize(filepath)
            print(f"  - {filename} ({size} bytes)")


class TestRepositoryAdminRole(ShedApiTestCase):
    """Tests for repository admin role management API endpoints."""

    _SECOND_USER_NAME = "admintest_user2"

    def _second_user_populator(self) -> ToolShedPopulator:
        email = "admintest_user2@galaxyproject.org"
        password = "testPassword1"
        create_user(
            self.admin_api_interactor,
            {"email": email, "username": self._SECOND_USER_NAME, "password": password},
            assert_ok=False,
        )
        interactor = self._api_interactor_by_credentials(email, password)
        return self._get_populator(interactor)

    def test_admin_list_contains_owner(self):
        populator = self.populator
        repo = populator.setup_column_maker_repo(prefix="adminlist")
        admins = populator.get_admin_users(repo)
        # The owner should always be in the admin list
        assert len(admins) >= 1

    def test_grant_admin_to_user(self):
        populator = self.populator
        create_user(
            self.admin_api_interactor,
            {"email": "admingrant@galaxyproject.org", "username": "admingrant", "password": "testPassword1"},
        )
        repo = populator.setup_column_maker_repo(prefix="admingrant")
        assert "admingrant" not in populator.get_admin_users(repo)

        populator.add_admin_user(repo, "admingrant")
        assert "admingrant" in populator.get_admin_users(repo)

    def test_revoke_admin_from_user(self):
        populator = self.populator
        create_user(
            self.admin_api_interactor,
            {"email": "adminrevoke@galaxyproject.org", "username": "adminrevoke", "password": "testPassword1"},
        )
        repo = populator.setup_column_maker_repo(prefix="adminrevoke")

        populator.add_admin_user(repo, "adminrevoke")
        assert "adminrevoke" in populator.get_admin_users(repo)

        populator.remove_admin_user(repo, "adminrevoke")
        assert "adminrevoke" not in populator.get_admin_users(repo)

    def test_cannot_remove_owner(self):
        populator = self.populator
        repo = populator.setup_column_maker_repo(prefix="adminowner")
        admins = populator.get_admin_users(repo)
        assert len(admins) >= 1
        owner_username = admins[0]  # owner is always present

        response = populator.remove_admin_user_raw(repo, owner_username)
        api_asserts.assert_status_code_is(response, 400)

    def test_non_manager_gets_403(self):
        populator = self.populator
        repo = populator.setup_column_maker_repo(prefix="admin403")
        user2_populator = self._second_user_populator()

        # user2 cannot list admins
        response = user2_populator.get_admin_users_raw(repo)
        api_asserts.assert_status_code_is(response, 403)

        # user2 cannot grant admin
        response = user2_populator.add_admin_user_raw(repo, self._SECOND_USER_NAME)
        api_asserts.assert_status_code_is(response, 403)

        # user2 cannot revoke admin
        response = user2_populator.remove_admin_user_raw(repo, self._SECOND_USER_NAME)
        api_asserts.assert_status_code_is(response, 403)

    def test_grant_nonexistent_user_404(self):
        populator = self.populator
        repo = populator.setup_column_maker_repo(prefix="admin404")
        response = populator.add_admin_user_raw(repo, "nosuchuser_xyzzy")
        api_asserts.assert_status_code_is(response, 404)

    def test_idempotent_grant(self):
        populator = self.populator
        create_user(
            self.admin_api_interactor,
            {"email": "adminidem@galaxyproject.org", "username": "adminidem", "password": "testPassword1"},
        )
        repo = populator.setup_column_maker_repo(prefix="adminidem")

        populator.add_admin_user(repo, "adminidem")
        admins_after_first = populator.get_admin_users(repo)

        # Second grant should be a no-op
        populator.add_admin_user(repo, "adminidem")
        admins_after_second = populator.get_admin_users(repo)
        assert sorted(admins_after_first) == sorted(admins_after_second)

    def test_revoke_non_admin_user_404(self):
        populator = self.populator
        create_user(
            self.admin_api_interactor,
            {"email": "adminnotadmin@galaxyproject.org", "username": "adminnotadmin", "password": "testPassword1"},
        )
        repo = populator.setup_column_maker_repo(prefix="adminnotadmin")
        # User exists but is not an admin — should get 404
        response = populator.remove_admin_user_raw(repo, "adminnotadmin")
        api_asserts.assert_status_code_is(response, 404)

    def test_admin_can_manage(self):
        populator = self.populator
        user2_populator = self._second_user_populator()
        repo = populator.setup_column_maker_repo(prefix="adminmanage")

        # user2 cannot update repo before being granted admin
        response = user2_populator.update_raw(repo, UpdateRepositoryRequest(synopsis="should fail"))
        api_asserts.assert_status_code_is(response, 403)

        # Grant admin to user2
        populator.add_admin_user(repo, self._SECOND_USER_NAME)

        # Now user2 can update the repo description
        updated = user2_populator.update(repo, UpdateRepositoryRequest(synopsis="updated by admin"))
        assert updated.description == "updated by admin"
