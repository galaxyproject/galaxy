from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    MagicMock,
    patch,
)

import pytest

pytest.importorskip("cloudbridge")

from galaxy.objectstore.cloud import Cloud
from galaxy.objectstore.examples import get_example
from galaxy.objectstore.unittest_utils import Config as StoreConfig

REMOTE_CONTENT = b"remote object content"
# The example caches under database/; each test gets its own cache instead.
CLOUD_CONFIG = get_example("cloud_aws_simple.yml").replace("database/", "${temp_directory}/")


class UninitializedCloudObjectStore(Cloud):
    def _initialize(self):
        pass


@pytest.fixture
def cloud_store():
    # Built from the written config, which (unlike a config handed to a class) has ${temp_directory} filled in.
    with patch("galaxy.objectstore.cloud.Cloud", UninitializedCloudObjectStore):
        with StoreConfig(CLOUD_CONFIG) as (_, store):
            store._ensure_staging_path_writable()
            store.bucket = MagicMock()
            # Release branches choose axel in the skipped _initialize; download through cloudbridge.
            store.use_axel = False
            yield store


def _remote_object(name, remote_size, downloaded_content):
    """A bucket object of ``remote_size`` bytes whose download writes ``downloaded_content``.

    Both of cloudbridge's download methods are provided: release branches use save_content(), dev
    uses download_to_file().
    """

    def save_content(target_stream):
        target_stream.write(downloaded_content)

    def download_to_file(path, **_):
        Path(path).write_bytes(downloaded_content)

    return SimpleNamespace(name=name, size=remote_size, save_content=save_content, download_to_file=download_to_file)


def _serve_object(store, downloaded_content, remote_size=len(REMOTE_CONTENT)):
    store.bucket.objects.get.return_value = _remote_object("object", remote_size, downloaded_content)


def _cache(store) -> Path:
    return Path(store.staging_path)


def _assert_nothing_published(store, rel_path="object"):
    assert not (_cache(store) / rel_path).exists()
    assert not list(_cache(store).rglob("*.tmp"))


@pytest.mark.parametrize("downloaded_content", [REMOTE_CONTENT[:5], b""], ids=["truncated", "empty"])
def test_cloud_does_not_publish_short_download(cloud_store, downloaded_content):
    # A download that ends early, as when another thread's request took over a shared Swift
    # connection (CloudVE/cloudbridge#353), must not be cached as the object.
    _serve_object(cloud_store, downloaded_content)

    assert not cloud_store._pull_into_cache("object", object_id=1)

    _assert_nothing_published(cloud_store)


def test_cloud_publishes_complete_download(cloud_store):
    _serve_object(cloud_store, REMOTE_CONTENT)

    assert cloud_store._pull_into_cache("object", object_id=1)
    assert (_cache(cloud_store) / "object").read_bytes() == REMOTE_CONTENT


def test_cloud_preserves_legitimate_empty_remote_object(cloud_store):
    _serve_object(cloud_store, b"", remote_size=0)

    assert cloud_store._pull_into_cache("object", object_id=1)
    assert (_cache(cloud_store) / "object").read_bytes() == b""


def test_cloud_directory_download_checks_listed_sizes(cloud_store):
    listing = [
        _remote_object("dataset_1_files/a.txt", len(REMOTE_CONTENT), REMOTE_CONTENT),
        _remote_object("dataset_1_files/sub/b.txt", len(REMOTE_CONTENT), REMOTE_CONTENT[:5]),
    ]
    # Release branches list a directory with list(), dev with iter().
    cloud_store.bucket.objects.list.return_value = listing
    cloud_store.bucket.objects.iter.return_value = listing
    cache_dir = _cache(cloud_store) / "dataset_1_files"

    with pytest.raises(OSError, match="downloaded object size"):
        cloud_store._download_directory_into_cache("dataset_1_files", str(cache_dir))

    assert (cache_dir / "a.txt").read_bytes() == REMOTE_CONTENT
    _assert_nothing_published(cloud_store, "dataset_1_files/sub/b.txt")
    # The sizes come from the listing, without a request per object.
    cloud_store.bucket.objects.get.assert_not_called()
