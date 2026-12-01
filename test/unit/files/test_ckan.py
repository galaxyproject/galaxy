from typing import Any

from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.sources._rdm import RDMFileSourceTemplateConfiguration
from galaxy.files.sources.ckan import (
    CKANRDMFilesSource,
    CKANRepositoryInteractor,
)


def _ckan_interactor() -> CKANRepositoryInteractor:
    plugin = CKANRDMFilesSource(
        RDMFileSourceTemplateConfiguration(
            id="ckan",
            type="ckan",
            url="https://ckan.example.org",
            file_sources_config=FileSourcePluginsConfig(),
        )
    )
    return CKANRepositoryInteractor("https://ckan.example.org", plugin)


def test_ckan_resources_without_a_size_have_unknown_size():
    resources: list[dict[str, Any]] = [
        {"id": "1", "name": "missing.csv"},
        {"id": "2", "name": "null.csv", "size": None},
        {"id": "3", "name": "blank.csv", "size": ""},
        {"id": "4", "name": "empty.csv", "size": 0},
        {"id": "5", "name": "known.csv", "size": "2048"},
    ]

    files = _ckan_interactor()._get_files_from_response("dataset", resources)

    assert {file.name: file.size for file in files} == {
        "missing.csv": None,
        "null.csv": None,
        "blank.csv": None,
        "empty.csv": 0,
        "known.csv": 2048,
    }
