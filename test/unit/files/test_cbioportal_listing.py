from galaxy.files.models import (
    FileSourcePluginsConfig,
    RemoteFile,
)
from galaxy.files.sources.cbioportal import (
    CBioPortalFileSourceTemplateConfiguration,
    CBioPortalFilesSource,
)


def _cbioportal_file_source() -> CBioPortalFilesSource:
    return CBioPortalFilesSource(
        CBioPortalFileSourceTemplateConfiguration(
            id="cbioportal",
            type="cbioportal",
            api_url="https://www.cbioportal.org/api",
            datahub_url="https://datahub.example.org/public",
            file_sources_config=FileSourcePluginsConfig(),
        )
    )


def test_cbioportal_study_files_have_unknown_size():
    entries, count = _cbioportal_file_source().list("/studies/acc_tcga")

    assert count == len(entries)
    assert [entry.name for entry in entries] == [
        "study.json",
        "data_clinical_patient.txt",
        "data_clinical_sample.txt",
        "data_mutations.txt",
        "data_cna.txt",
        "acc_tcga.tar.gz",
    ]
    for entry in entries:
        assert isinstance(entry, RemoteFile)
        # the files are only known after downloading the study archive, so their size is unknown, not 0
        assert entry.size is None
        assert entry.model_dump(by_alias=True)["size"] is None
