from types import SimpleNamespace
from unittest import mock

import pytest

from galaxy.actions.library import LibraryActions
from galaxy.util.bunch import Bunch


def _uploaded_dataset_name(name: str, link_data_only: str = "copy_files") -> str:
    trans = SimpleNamespace(app=SimpleNamespace(config=SimpleNamespace(ftp_upload_purge=True)), sa_session=mock.Mock())
    params = {"link_data_only": link_data_only}
    with mock.patch("galaxy.actions.library.upload_common.new_upload", return_value=mock.Mock()):
        uploaded_dataset = LibraryActions()._make_library_uploaded_dataset(
            trans, params, name, "/tmp/path", "file", Bunch()
        )
    return uploaded_dataset.name


@pytest.mark.parametrize(
    "name,expected",
    [
        ("reg.gz", "reg"),
        ("reads.fastq.gz", "reads.fastq"),
        ("zz.gz", "zz"),
        ("tabs.zip", "tabs"),
        ("zip.zip", "zip"),
        ("pgz.zip", "pgz"),
        ("data.bed", "data.bed"),
        ("data.txt.gz", "data.txt"),
    ],
)
def test_compressed_extension_removed_when_copying(name, expected):
    assert _uploaded_dataset_name(name) == expected


def test_compressed_extension_kept_when_linking():
    uploaded_dataset = _uploaded_dataset_name("reg.gz", link_data_only="link_to_files")
    assert uploaded_dataset == "reg.gz"
