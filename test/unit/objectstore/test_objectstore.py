import errno
import hashlib
import importlib.metadata
import io
import os
import shutil
import time
from datetime import (
    datetime,
    timedelta,
)
from functools import wraps
from itertools import count
from tempfile import (
    mkdtemp,
    mkstemp,
)
from types import SimpleNamespace
from typing import (
    Any,
    cast,
)
from unittest.mock import (
    call,
    create_autospec,
    MagicMock,
    patch,
)
from uuid import uuid4

import boto3
import pytest
from botocore.exceptions import ClientError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from requests import get

from galaxy.exceptions import (
    ObjectInvalid,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.objectstore import (
    DeviceSourceMap,
    MultipartUploadTarget,
    ObjectStoreAuth,
    persist_extra_files_for_dataset,
)
from galaxy.objectstore._caching_base import (
    RemoteDataStream,
    STREAM_CHUNK_SIZE,
)
from galaxy.objectstore.azure_blob import AzureBlobObjectStore
from galaxy.objectstore.caching import (
    CacheTarget,
    check_cache,
    InProcessCacheMonitor,
    reset_cache,
)
from galaxy.objectstore.cloud import Cloud
from galaxy.objectstore.examples import get_example
from galaxy.objectstore.pithos import PithosObjectStore
from galaxy.objectstore.s3 import S3ObjectStore
from galaxy.objectstore.s3_boto3 import S3ObjectStore as Boto3ObjectStore
from galaxy.objectstore.unittest_utils import (
    Config as TestConfig,
    DISK_TEST_CONFIG,
    DISK_TEST_CONFIG_YAML,
)
from galaxy.util import (
    directory_hash_id,
    now,
    unlink,
)
from galaxy.util.unittest_utils import skip_unless_environ

try:
    # Guarded like lib/galaxy/objectstore/cloud.py so this module still imports
    # where cloudbridge is not installed.
    from cloudbridge.base.resources import (
        BaseBucketObject,
        BasePageableObjectMixin,
        BasePresignedRequest,
        ClientPagedResultList,
    )
    from cloudbridge.interfaces.exceptions import InvalidPartException
    from cloudbridge.interfaces.resources import (
        Bucket,
        BucketObject,
    )
    from cloudbridge.interfaces.subservices import BucketObjectSubService
except ImportError:
    BaseBucketObject = BasePageableObjectMixin = None  # type: ignore[assignment,misc]
    BasePresignedRequest = ClientPagedResultList = None  # type: ignore[assignment,misc]
    InvalidPartException = None  # type: ignore[assignment,misc]
    Bucket = BucketObject = BucketObjectSubService = None  # type: ignore[assignment,misc]


def test_persist_extra_files_skips_symlink_outside_source_directory(tmp_path):
    extra_files_path = tmp_path / "extra"
    extra_files_path.mkdir()
    valid_path = extra_files_path / "valid.txt"
    valid_path.write_text("valid")
    outside_path = tmp_path / "outside.txt"
    outside_path.write_text("outside")
    (extra_files_path / "escaped.txt").symlink_to(outside_path)

    with TestConfig(DISK_TEST_CONFIG) as (_directory, object_store):
        dataset = MockDataset(1)
        object_store.create(dataset)
        persist_extra_files_for_dataset(
            object_store,
            extra_files_path,
            dataset,  # type: ignore[arg-type,unused-ignore]
            dataset._extra_files_rel_path,
        )

        persisted_extra_files = _extra_file_path(object_store, dataset)
        assert open(os.path.join(persisted_extra_files, "valid.txt")).read() == "valid"
        assert not os.path.lexists(os.path.join(persisted_extra_files, "escaped.txt"))


# Unit testing the cloud and advanced infrastructure object stores is difficult, but
# we can at least stub out initializing and test the configuration of these things from
# XML and dicts.
class UninitializedPithosObjectStore(PithosObjectStore):
    def _initialize(self):
        pass


class UninitializedS3ObjectStore(S3ObjectStore):
    def _initialize(self):
        pass


class UninitializedBoto3ObjectStore(Boto3ObjectStore):
    def _initialize(self):
        pass


class UninitializedAzureBlobObjectStore(AzureBlobObjectStore):
    def _initialize(self):
        pass


class UninitializedCloudObjectStore(Cloud):
    def _initialize(self):
        pass


def patch_object_stores_to_skip_initialize(f):

    @wraps(f)
    @patch("galaxy.objectstore.s3.S3ObjectStore", UninitializedS3ObjectStore)
    @patch("galaxy.objectstore.s3_boto3.S3ObjectStore", UninitializedBoto3ObjectStore)
    @patch("galaxy.objectstore.pithos.PithosObjectStore", UninitializedPithosObjectStore)
    @patch("galaxy.objectstore.cloud.Cloud", UninitializedCloudObjectStore)
    @patch("galaxy.objectstore.azure_blob.AzureBlobObjectStore", UninitializedAzureBlobObjectStore)
    def wrapper(*args, **kwd):
        f(*args, **kwd)

    return wrapper


def test_unlink_path():
    with pytest.raises(FileNotFoundError):
        unlink(uuid4().hex)
    unlink(uuid4().hex, ignore_errors=True)
    fd, path = mkstemp()
    os.close(fd)
    assert os.path.exists(path)
    unlink(path)
    assert not os.path.exists(path)


def test_disk_store():
    for config_str in [DISK_TEST_CONFIG, DISK_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            # Test no dataset with id 1 exists.
            absent_dataset = MockDataset(1)
            assert not object_store.exists(absent_dataset)

            # Write empty dataset 2 in second backend, ensure it is empty and
            # exists.
            empty_dataset = MockDataset(2)
            directory.write("", "files1/000/dataset_2.dat")
            assert object_store.exists(empty_dataset)
            assert object_store.empty(empty_dataset)

            # Write non-empty dataset in backend 1, test it is not emtpy & exists.
            hello_world_dataset = MockDataset(3)
            directory.write("Hello World!", "files1/000/dataset_3.dat")
            assert object_store.exists(hello_world_dataset)
            assert not object_store.empty(hello_world_dataset)

            # Test get_data
            data = object_store.get_data(hello_world_dataset)
            assert data == "Hello World!"

            data = object_store.get_data(hello_world_dataset, start=1, count=6)
            assert data == "ello W"

            # Test Size

            # Test absent and empty datasets yield size of 0.
            assert object_store.size(absent_dataset) == 0
            assert object_store.size(empty_dataset) == 0
            # Elsewise
            assert object_store.size(hello_world_dataset) > 0  # Should this always be the number of bytes?

            # Test percent used (to some degree)
            percent_store_used = object_store.get_store_usage_percent()
            assert percent_store_used > 0.0
            assert percent_store_used < 100.0

            # Test update_from_file test
            output_dataset = MockDataset(4)
            output_real_path = os.path.join(directory.temp_directory, "files1", "000", "dataset_4.dat")
            assert not os.path.exists(output_real_path)
            output_working_path = directory.write("NEW CONTENTS", "job_working_directory1/example_output")
            object_store.update_from_file(output_dataset, file_name=output_working_path, create=True)
            assert os.path.exists(output_real_path)

            # Test delete
            to_delete_dataset = MockDataset(5)
            to_delete_real_path = directory.write("content to be deleted!", "files1/000/dataset_5.dat")
            assert object_store.exists(to_delete_dataset)
            assert object_store.delete(to_delete_dataset)
            assert not object_store.exists(to_delete_dataset)
            assert not os.path.exists(to_delete_real_path)


def test_disk_store_delete_job_working_directory_rmtree_oserror():
    """A failed rmtree is reported as an unsuccessful delete, not an exception."""
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        job = MockDataset(1)
        directory.write("output", "job_working_directory1/000/1/outputs/out.dat")
        job_directory = os.path.join(directory.temp_directory, "job_working_directory1", "000", "1")
        not_empty = OSError(errno.ENOTEMPTY, "Directory not empty", job_directory)
        with patch("galaxy.objectstore.shutil.rmtree", side_effect=not_empty):
            # Same call as JobWorkingDirectory.delete(); the public delete() always forwards auth.
            assert not object_store.delete(job, base_dir="job_work", entire_dir=True, dir_only=True, obj_dir=True)
        assert os.path.exists(job_directory)


DISK_TEST_CONFIG_BY_UUID_YAML = """
type: disk
files_dir: "${temp_directory}/files1"
store_by: uuid
extra_dirs:
  - type: temp
    path: "${temp_directory}/tmp1"
  - type: job_work
    path: "${temp_directory}/job_working_directory1"
"""


def test_disk_store_by_uuid():
    for config_str in [DISK_TEST_CONFIG_BY_UUID_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            # Test no dataset with id 1 exists.
            absent_dataset = MockDataset(1)
            assert not object_store.exists(absent_dataset)

            # Write empty dataset 2 in second backend, ensure it is empty and
            # exists.
            empty_dataset = MockDataset(2)
            directory.write("", f"files1/{empty_dataset.rel_path_for_uuid_test()}/dataset_{empty_dataset.uuid}.dat")
            assert object_store.exists(empty_dataset)
            assert object_store.empty(empty_dataset)

            # Write non-empty dataset in backend 1, test it is not emtpy & exists.
            hello_world_dataset = MockDataset(3)
            directory.write(
                "Hello World!",
                f"files1/{hello_world_dataset.rel_path_for_uuid_test()}/dataset_{hello_world_dataset.uuid}.dat",
            )
            assert object_store.exists(hello_world_dataset)
            assert not object_store.empty(hello_world_dataset)

            # Test get_data
            data = object_store.get_data(hello_world_dataset)
            assert data == "Hello World!"

            data = object_store.get_data(hello_world_dataset, start=1, count=6)
            assert data == "ello W"

            # Test Size

            # Test absent and empty datasets yield size of 0.
            assert object_store.size(absent_dataset) == 0
            assert object_store.size(empty_dataset) == 0
            # Elsewise
            assert object_store.size(hello_world_dataset) > 0  # Should this always be the number of bytes?

            # Test percent used (to some degree)
            percent_store_used = object_store.get_store_usage_percent()
            assert percent_store_used > 0.0
            assert percent_store_used < 100.0

            # Test update_from_file test
            output_dataset = MockDataset(4)
            output_real_path = os.path.join(
                directory.temp_directory,
                "files1",
                output_dataset.rel_path_for_uuid_test(),
                f"dataset_{output_dataset.uuid}.dat",
            )
            assert not os.path.exists(output_real_path)
            output_working_path = directory.write("NEW CONTENTS", "job_working_directory1/example_output")
            object_store.update_from_file(output_dataset, file_name=output_working_path, create=True)
            assert os.path.exists(output_real_path)

            # Test delete
            to_delete_dataset = MockDataset(5)
            to_delete_real_path = directory.write(
                "content to be deleted!",
                f"files1/{to_delete_dataset.rel_path_for_uuid_test()}/dataset_{to_delete_dataset.uuid}.dat",
            )
            assert object_store.exists(to_delete_dataset)
            assert object_store.delete(to_delete_dataset)
            assert not object_store.exists(to_delete_dataset)
            assert not os.path.exists(to_delete_real_path)


def test_disk_store_alt_name_relpath():
    """Test that alt_name cannot be used to access arbitrary paths using a
    relative path
    """
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        empty_dataset = MockDataset(1)
        directory.write("", "files1/000/dataset_1.dat")
        directory.write("foo", "foo.txt")
        try:
            assert (
                object_store.get_data(empty_dataset, extra_dir="dataset_1_files", alt_name="../../../foo.txt") != "foo"
            )
        except ObjectInvalid:
            pass


def test_disk_store_alt_name_abspath():
    """Test that alt_name cannot be used to access arbitrary paths using a
    absolute path
    """
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        empty_dataset = MockDataset(1)
        directory.write("", "files1/000/dataset_1.dat")
        absfoo = os.path.abspath(os.path.join(directory.temp_directory, "foo.txt"))
        with open(absfoo, "w") as f:
            f.write("foo")
        try:
            assert object_store.get_data(empty_dataset, extra_dir="dataset_1_files", alt_name=absfoo) != "foo"
        except ObjectInvalid:
            pass


HIERARCHICAL_TEST_CONFIG = get_example("hierarchical_simple.xml")
HIERARCHICAL_TEST_CONFIG_YAML = get_example("hierarchical_simple.yml")


def test_hierarchical_store():
    for config_str in [HIERARCHICAL_TEST_CONFIG, HIERARCHICAL_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            # Test no dataset with id 1 exists.
            assert not object_store.exists(MockDataset(1))

            # Write empty dataset 2 in second backend, ensure it is empty and
            # exists.
            directory.write("", "files2/000/dataset_2.dat")
            assert object_store.exists(MockDataset(2))
            assert object_store.empty(MockDataset(2))

            # Write non-empty dataset in backend 1, test it is not empty & exists.
            directory.write("Hello World!", "files1/000/dataset_3.dat")
            assert object_store.exists(MockDataset(3))
            assert not object_store.empty(MockDataset(3))

            # check and description routed correctly
            files1_desc = object_store.get_concrete_store_description_markdown(MockDataset(3))
            files1_name = object_store.get_concrete_store_name(MockDataset(3))
            files2_desc = object_store.get_concrete_store_description_markdown(MockDataset(2))
            files2_name = object_store.get_concrete_store_name(MockDataset(2))
            assert "fancy" in files1_desc
            assert "Newer Cool" in files1_name
            assert "older" in files2_desc
            assert "Legacy" in files2_name

            # Assert creation always happens in first backend.
            for i in range(100):
                dataset = MockDataset(100 + i)
                object_store.create(dataset)
                assert object_store.get_filename(dataset).find("files1") > 0

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["backends", "extra_dirs", "type"])
            _assert_key_has_value(as_dict, "type", "hierarchical")


def test_concrete_name_without_objectstore_id():
    for config_str in [HIERARCHICAL_TEST_CONFIG, HIERARCHICAL_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            files1_desc = object_store.get_concrete_store_description_markdown(MockDataset(3))
            files1_name = object_store.get_concrete_store_name(MockDataset(3))
            assert files1_desc is None
            assert files1_name is None


MIXED_STORE_BY_DISTRIBUTED_TEST_CONFIG = """<?xml version="1.0"?>
<object_store type="distributed">
    <backends>
        <backend id="files1" type="disk" weight="1" order="0" store_by="id">
            <files_dir path="${temp_directory}/files1"/>
            <extra_dir type="temp" path="${temp_directory}/tmp1"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory1"/>
        </backend>
        <backend id="files2" type="disk" weight="1" order="1" store_by="uuid" private="true">
            <files_dir path="${temp_directory}/files2"/>
            <extra_dir type="temp" path="${temp_directory}/tmp2"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory2"/>
        </backend>
    </backends>
</object_store>
"""


MIXED_STORE_BY_HIERARCHICAL_TEST_CONFIG = """<?xml version="1.0"?>
<object_store type="hierarchical" private="true">
    <backends>
        <backend id="files1" type="disk" weight="1" order="0" store_by="id">
            <files_dir path="${temp_directory}/files1"/>
            <extra_dir type="temp" path="${temp_directory}/tmp1"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory1"/>
        </backend>
        <backend id="files2" type="disk" weight="1" order="1" store_by="uuid">
            <files_dir path="${temp_directory}/files2"/>
            <extra_dir type="temp" path="${temp_directory}/tmp2"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory2"/>
        </backend>
    </backends>
</object_store>
"""


def test_mixed_store_by():
    with TestConfig(MIXED_STORE_BY_DISTRIBUTED_TEST_CONFIG) as (directory, object_store):
        as_dict = object_store.to_dict()
        assert as_dict["backends"][0]["store_by"] == "id"
        assert as_dict["backends"][1]["store_by"] == "uuid"

    with TestConfig(MIXED_STORE_BY_HIERARCHICAL_TEST_CONFIG) as (directory, object_store):
        as_dict = object_store.to_dict()
        assert as_dict["backends"][0]["store_by"] == "id"
        assert as_dict["backends"][1]["store_by"] == "uuid"


def test_mixed_private():
    # Distributed object store can combine private and non-private concrete objectstores
    with TestConfig(MIXED_STORE_BY_DISTRIBUTED_TEST_CONFIG) as (directory, object_store):
        ids = object_store.object_store_ids()
        assert len(ids) == 2

        ids = object_store.object_store_ids(private=True)
        assert len(ids) == 1
        assert ids[0] == "files2"

        ids = object_store.object_store_ids(private=False)
        assert len(ids) == 1
        assert ids[0] == "files1"

        as_dict = object_store.to_dict()
        assert not as_dict["backends"][0]["private"]
        assert as_dict["backends"][1]["private"]

    with TestConfig(MIXED_STORE_BY_HIERARCHICAL_TEST_CONFIG) as (directory, object_store):
        as_dict = object_store.to_dict()
        assert as_dict["backends"][0]["private"]
        assert as_dict["backends"][1]["private"]

        assert object_store.private
        assert as_dict["private"] is True


def test_empty_cache_targets_for_disk_nested_stores():
    with TestConfig(MIXED_STORE_BY_DISTRIBUTED_TEST_CONFIG) as (directory, object_store):
        assert len(object_store.cache_targets()) == 0

    with TestConfig(MIXED_STORE_BY_HIERARCHICAL_TEST_CONFIG) as (directory, object_store):
        assert len(object_store.cache_targets()) == 0


BADGES_TEST_1_CONFIG_XML = get_example("disk_badges.xml")
BADGES_TEST_1_CONFIG_YAML = get_example("disk_badges.yml")


def test_badges_parsing():
    for config_str in [BADGES_TEST_1_CONFIG_XML, BADGES_TEST_1_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            badges = object_store.to_dict()["badges"]
            assert len(badges) == 6
            badge_1 = badges[0]
            assert badge_1["type"] == "short_term"
            assert badge_1["message"] is None

            badge_2 = badges[1]
            assert badge_2["type"] == "faster"
            assert badge_2["message"] == "Fast interconnects."

            badge_3 = badges[2]
            assert badge_3["type"] == "less_stable"
            assert badge_3["message"] is None

            badge_4 = badges[3]
            assert badge_4["type"] == "more_secure"
            assert badge_4["message"] is None


BADGES_TEST_CONFLICTS_1_CONFIG_YAML = """
type: disk
files_dir: "${temp_directory}/files1"
badges:
  - type: slower
  - type: faster
"""


BADGES_TEST_CONFLICTS_2_CONFIG_YAML = """
type: disk
files_dir: "${temp_directory}/files1"
badges:
  - type: more_secure
  - type: less_secure
"""


def test_badges_parsing_conflicts():
    for config_str in [BADGES_TEST_CONFLICTS_1_CONFIG_YAML]:
        exception_raised = False
        try:
            with TestConfig(config_str) as (directory, object_store):
                pass
        except Exception as e:
            assert "faster" in str(e)
            assert "slower" in str(e)
            exception_raised = True
        assert exception_raised

    for config_str in [BADGES_TEST_CONFLICTS_2_CONFIG_YAML]:
        exception_raised = False
        try:
            with TestConfig(config_str) as (directory, object_store):
                pass
        except Exception as e:
            assert "more_secure" in str(e)
            assert "less_secure" in str(e)
            exception_raised = True
        assert exception_raised


DISTRIBUTED_TEST_CONFIG = get_example("distributed_disk.xml")
DISTRIBUTED_TEST_CONFIG_YAML = get_example("distributed_disk.yml")


def test_distributed_store():
    # Take the weighted ids in turn instead of at random, so the counts are exact
    turn = count()
    for config_str in [DISTRIBUTED_TEST_CONFIG, DISTRIBUTED_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            persisted_ids = []
            with patch("galaxy.objectstore.random.choice", side_effect=lambda ids: ids[next(turn) % len(ids)]):
                for i in range(99):
                    dataset = MockDataset(100 + i)
                    object_store.create(dataset)
                    persisted_ids.append(dataset.object_store_id)

            # Test distributes datasets between backends according to weights
            backend_1_count = sum(1 for v in persisted_ids if v == "files1")
            backend_2_count = sum(1 for v in persisted_ids if v == "files2")

            assert backend_1_count == 66
            assert backend_2_count == 33

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["backends", "extra_dirs", "type"])
            _assert_key_has_value(as_dict, "type", "distributed")

            backends = as_dict["backends"]
            assert len(backends)
            assert backends[0]["quota"]["source"] == "1files"
            assert backends[1]["quota"]["source"] == "2files"

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2

            device_source_map = object_store.get_device_source_map()
            assert device_source_map
            assert device_source_map.get_device_id("files1") == "primary_disk"
            assert device_source_map.get_device_id("files2") == "primary_disk"


def test_device_source_map_user_object_store():
    """User-defined object stores return their own ID as the device ID."""

    device_map = DeviceSourceMap()
    user_store_id = "user_objects://abc123"
    assert device_map.get_device_id(user_store_id) == user_store_id
    # A non-existent, non-user store still falls back to the default (None).
    assert device_map.get_device_id("does_not_exist") is None


def test_distributed_store_empty_cache_targets():
    for config_str in [DISTRIBUTED_TEST_CONFIG, DISTRIBUTED_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert len(object_store.cache_targets()) == 0


@patch_object_stores_to_skip_initialize
def test_distributed_store_with_cache_targets():
    for config_str in [get_example("distributed_s3.yml")]:
        with TestConfig(config_str) as (_, object_store):
            assert len(object_store.cache_targets()) == 2


def test_distributed_store_start_propagates_to_backends():
    with TestConfig(DISTRIBUTED_TEST_CONFIG) as (_, object_store):
        for backend in object_store.backends.values():
            backend.start = MagicMock()
        object_store.start()
        for backend in object_store.backends.values():
            backend.start.assert_called_once()


def test_distributed_store_get_filename_forwards_auth_to_backend():
    auth = ObjectStoreAuth(user=None)
    dataset = MockDataset(1)
    dataset.object_store_id = "files1"
    with TestConfig(DISTRIBUTED_TEST_CONFIG) as (directory, object_store):
        directory.write("Hello World!", "files1/000/dataset_1.dat")
        backend = object_store.backends["files1"]
        backend._get_filename = MagicMock(wraps=backend._get_filename)

        object_store.get_filename(dataset, auth=auth)

        backend._get_filename.assert_called_once()
        assert backend._get_filename.call_args.kwargs["auth"] is auth


HIERARCHICAL_MUST_HAVE_UNIFIED_QUOTA_SOURCE = """<?xml version="1.0"?>
<object_store type="hierarchical" private="true">
    <backends>
        <backend type="disk" weight="1" order="0" store_by="id">
            <quota source="1files" /> <!-- Cannot do this here, only in distributedobjectstore -->
            <files_dir path="${temp_directory}/files1"/>
            <extra_dir type="temp" path="${temp_directory}/tmp1"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory1"/>
        </backend>
        <backend type="disk" weight="1" order="1" store_by="uuid">
            <files_dir path="${temp_directory}/files2"/>
            <extra_dir type="temp" path="${temp_directory}/tmp2"/>
            <extra_dir type="job_work" path="${temp_directory}/job_working_directory2"/>
        </backend>
    </backends>
</object_store>
"""


def test_hiercachical_backend_must_share_quota_source():
    the_exception = None
    for config_str in [HIERARCHICAL_MUST_HAVE_UNIFIED_QUOTA_SOURCE]:
        try:
            with TestConfig(config_str) as (directory, object_store):
                pass
        except Exception as e:
            the_exception = e
    assert the_exception is not None


PITHOS_TEST_CONFIG = get_example("pithos_simple.xml")
PITHOS_TEST_CONFIG_YAML = get_example("pithos_simple.yml")


@patch_object_stores_to_skip_initialize
def test_pithos_caches_outside_the_dataset_directory():
    # Pithos used to stage into config.file_path - the primary dataset directory -
    # which puts cache files among datasets and points the cache monitor at them.
    for config_str in [PITHOS_TEST_CONFIG, PITHOS_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.staging_path == directory.global_config.object_store_cache_path
            assert object_store.staging_path != directory.global_config.file_path


@patch_object_stores_to_skip_initialize
def test_config_parse_pithos():
    for config_str in [PITHOS_TEST_CONFIG, PITHOS_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            configured_config_dict = object_store.config_dict
            _assert_has_keys(configured_config_dict, ["auth", "container", "extra_dirs"])

            auth_dict = configured_config_dict["auth"]
            _assert_key_has_value(auth_dict, "url", "http://example.org/")
            _assert_key_has_value(auth_dict, "token", "extoken123")

            container_dict = configured_config_dict["container"]

            _assert_key_has_value(container_dict, "name", "foo")
            _assert_key_has_value(container_dict, "project", "cow")

            assert object_store.extra_dirs["job_work"] == "database/working_pithos"
            assert object_store.extra_dirs["temp"] == "database/tmp_pithos"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["auth", "container", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "pithos")

            auth_dict = as_dict["auth"]
            _assert_key_has_value(auth_dict, "url", "http://example.org/")
            _assert_key_has_value(auth_dict, "token", "extoken123")

            container_dict = as_dict["container"]

            _assert_key_has_value(container_dict, "name", "foo")
            _assert_key_has_value(container_dict, "project", "cow")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


S3_TEST_CONFIG = get_example("s3_simple.xml")
S3_TEST_CONFIG_YAML = get_example("s3_simple.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_s3():
    for config_str in [S3_TEST_CONFIG, S3_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.private
            assert object_store.access_key == "access_moo"
            assert object_store.secret_key == "secret_cow"

            assert object_store.bucket == "unique_bucket_name_all_lowercase"
            assert object_store.use_rr is False

            assert object_store.host is None
            assert object_store.port == 6000
            assert object_store.multipart is True
            assert object_store.is_secure is True
            assert object_store.conn_path == "/"

            cache_target = object_store.cache_target
            assert cache_target.size == 1000
            assert cache_target.path == "database/object_store_cache"
            assert object_store.extra_dirs["job_work"] == "database/job_working_directory_s3"
            assert object_store.extra_dirs["temp"] == "database/tmp_s3"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["auth", "bucket", "connection", "cache", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "aws_s3")

            auth_dict = as_dict["auth"]
            bucket_dict = as_dict["bucket"]
            connection_dict = as_dict["connection"]
            cache_dict = as_dict["cache"]

            _assert_key_has_value(auth_dict, "access_key", "access_moo")
            _assert_key_has_value(auth_dict, "secret_key", "secret_cow")

            _assert_key_has_value(bucket_dict, "name", "unique_bucket_name_all_lowercase")
            _assert_key_has_value(bucket_dict, "use_reduced_redundancy", False)

            _assert_key_has_value(connection_dict, "host", None)
            _assert_key_has_value(connection_dict, "port", 6000)
            _assert_key_has_value(connection_dict, "multipart", True)
            _assert_key_has_value(connection_dict, "is_secure", True)

            _assert_key_has_value(cache_dict, "size", 1000)
            _assert_key_has_value(cache_dict, "path", "database/object_store_cache")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


S3_DEFAULT_CACHE_TEST_CONFIG = get_example("s3_global_cache.xml")
S3_DEFAULT_CACHE_TEST_CONFIG_YAML = get_example("s3_global_cache.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_s3_with_default_cache():
    for config_str in [S3_DEFAULT_CACHE_TEST_CONFIG, S3_DEFAULT_CACHE_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.cache_size == -1
            assert object_store.staging_path == directory.global_config.object_store_cache_path


@patch_object_stores_to_skip_initialize
def test_config_parse_boto3():
    for config_str in [get_example("boto3_simple.xml"), get_example("boto3_simple.yml")]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.access_key == "access_moo"
            assert object_store.secret_key == "secret_cow"

            assert object_store.bucket == "unique_bucket_name_all_lowercase"

            # defaults to AWS
            assert object_store.endpoint_url is None

            # direct download (presigned URL redirects) is opt-in
            assert object_store.enable_direct_download is False

            cache_target = object_store.cache_target
            assert cache_target.size == 1000
            assert cache_target.path == "database/object_store_cache"
            assert object_store.extra_dirs["job_work"] == "database/job_working_directory_s3"
            assert object_store.extra_dirs["temp"] == "database/tmp_s3"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["auth", "bucket", "connection", "cache", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "boto3")

            auth_dict = as_dict["auth"]
            bucket_dict = as_dict["bucket"]
            cache_dict = as_dict["cache"]

            _assert_key_has_value(auth_dict, "access_key", "access_moo")
            _assert_key_has_value(auth_dict, "secret_key", "secret_cow")

            _assert_key_has_value(bucket_dict, "name", "unique_bucket_name_all_lowercase")

            _assert_key_has_value(cache_dict, "size", 1000)
            _assert_key_has_value(cache_dict, "path", "database/object_store_cache")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


@patch_object_stores_to_skip_initialize
def test_config_parse_enable_direct_download():
    for config_str in [get_example("boto3_direct_download.xml"), get_example("boto3_direct_download.yml")]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.enable_direct_download is True

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict, "enable_direct_download", True)

            model = object_store.to_model("the_object_store_id")
            assert model.enable_direct_download is True


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_returns_presigned_url_when_enabled():
    with TestConfig(get_example("boto3_direct_download.yml")) as (directory, object_store):
        object_store._client = MagicMock()
        object_store._client.generate_presigned_url.return_value = "https://s3.example.org/signed"
        with patch.object(object_store, "_exists", return_value=True):
            url = object_store.get_direct_download_url(MockDataset(1))
        assert url == "https://s3.example.org/signed"


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_returns_none_when_disabled():
    with TestConfig(get_example("boto3_simple.yml")) as (directory, object_store):
        object_store._client = MagicMock()
        with patch.object(object_store, "_exists", return_value=True):
            url = object_store.get_direct_download_url(MockDataset(1))
        assert url is None
        object_store._client.generate_presigned_url.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_forwards_content_disposition():
    with TestConfig(get_example("boto3_direct_download.yml")) as (directory, object_store):
        object_store._client = MagicMock()
        object_store._client.generate_presigned_url.return_value = "https://s3.example.org/signed"
        with patch.object(object_store, "_exists", return_value=True):
            object_store.get_direct_download_url(
                MockDataset(1),
                content_disposition='attachment; filename="Galaxy1-[data].txt"',
                content_type="application/octet-stream",
            )
        _, call_kwargs = object_store._client.generate_presigned_url.call_args
        params = call_kwargs["Params"]
        assert params["ResponseContentDisposition"] == 'attachment; filename="Galaxy1-[data].txt"'
        assert params["ResponseContentType"] == "application/octet-stream"


def test_get_direct_download_url_disk_store_returns_none():
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        url = object_store.get_direct_download_url(MockDataset(1))
        assert url is None


S3_DIRECT_DOWNLOAD_CONFIG_YAML = get_example("s3_simple.yml").replace(
    "type: s3", "type: s3\nenable_direct_download: true"
)
AZURE_DIRECT_DOWNLOAD_CONFIG_YAML = get_example("azure_simple.yml").replace(
    "type: azure_blob", "type: azure_blob\nenable_direct_download: true"
)


def _boto3_direct_download_expires_in(object_store, get_url: str = "get_direct_download_url") -> int:
    object_store._client = MagicMock()
    object_store._client.generate_presigned_url.return_value = "https://s3.example.org/signed"
    with patch.object(object_store, "_exists", return_value=True):
        assert getattr(object_store, get_url)(MockDataset(1)) == "https://s3.example.org/signed"
    return object_store._client.generate_presigned_url.call_args.kwargs["ExpiresIn"]


def _s3_direct_download_expires_in(object_store, get_url: str = "get_direct_download_url") -> int:
    object_store._bucket = MagicMock()
    with patch("galaxy.objectstore.s3.Key", create=True) as key_class:
        key_class.return_value.generate_url.return_value = "https://s3.example.org/signed"
        with patch.object(object_store, "_exists", return_value=True):
            assert getattr(object_store, get_url)(MockDataset(1)) == "https://s3.example.org/signed"
    return key_class.return_value.generate_url.call_args.kwargs["expires_in"]


def _azure_direct_download_expires_in(object_store, get_url: str = "get_direct_download_url") -> int:
    signed_at = now()
    with (
        patch("galaxy.objectstore.azure_blob.now", return_value=signed_at),
        patch("galaxy.objectstore.azure_blob.generate_blob_sas", return_value="sig", create=True) as generate_blob_sas,
        patch("galaxy.objectstore.azure_blob.BlobSasPermissions", create=True),
        patch.object(object_store, "_blob_client") as blob_client,
        patch.object(object_store, "_exists", return_value=True),
    ):
        blob_client.return_value.url = "https://azure.example.org/blob"
        assert getattr(object_store, get_url)(MockDataset(1)) == "https://azure.example.org/blob?sig"
    return int((generate_blob_sas.call_args.kwargs["expiry"] - signed_at).total_seconds())


@patch_object_stores_to_skip_initialize
def test_boto3_direct_download_url_lifetime():
    with TestConfig(get_example("boto3_direct_download.yml")) as (directory, object_store):
        assert _boto3_direct_download_expires_in(object_store) == 3600


@patch_object_stores_to_skip_initialize
def test_s3_direct_download_url_lifetime():
    with TestConfig(S3_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        assert _s3_direct_download_expires_in(object_store) == 3600


@patch_object_stores_to_skip_initialize
def test_azure_direct_download_url_lifetime():
    with TestConfig(AZURE_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        assert _azure_direct_download_expires_in(object_store) == 3600


@patch_object_stores_to_skip_initialize
def test_config_parse_direct_download_expires_in():
    for config_str in [
        get_example("boto3_direct_download.xml").replace(
            'enable_direct_download="true"', 'enable_direct_download="true" direct_download_expires_in="600"'
        ),
        get_example("boto3_direct_download.yml").replace(
            "enable_direct_download: true", "enable_direct_download: true\ndirect_download_expires_in: 600"
        ),
    ]:
        with TestConfig(config_str) as (directory, object_store):
            _assert_key_has_value(object_store.to_dict(), "direct_download_expires_in", 600)
            assert _boto3_direct_download_expires_in(object_store) == 600


@patch_object_stores_to_skip_initialize
def test_config_parse_direct_download_expires_in_default():
    for config_str in [get_example("boto3_direct_download.xml"), get_example("boto3_direct_download.yml")]:
        with TestConfig(config_str) as (directory, object_store):
            _assert_key_has_value(object_store.to_dict(), "direct_download_expires_in", 3600)


@pytest.mark.parametrize("expires_in", ["0", "1h"])
@patch_object_stores_to_skip_initialize
def test_config_parse_direct_download_expires_in_rejects_invalid(expires_in):
    config_str = get_example("boto3_direct_download.yml").replace(
        "enable_direct_download: true", f"enable_direct_download: true\ndirect_download_expires_in: {expires_in}"
    )
    with pytest.raises(ValueError, match="direct_download_expires_in"):
        with TestConfig(config_str):
            pass


@patch_object_stores_to_skip_initialize
def test_s3_direct_download_url_configured_lifetime():
    config_str = S3_DIRECT_DOWNLOAD_CONFIG_YAML.replace("type: s3", "type: s3\ndirect_download_expires_in: 600")
    with TestConfig(config_str) as (directory, object_store):
        assert _s3_direct_download_expires_in(object_store) == 600


@patch_object_stores_to_skip_initialize
def test_azure_direct_download_url_configured_lifetime():
    config_str = AZURE_DIRECT_DOWNLOAD_CONFIG_YAML.replace(
        "type: azure_blob", "type: azure_blob\ndirect_download_expires_in: 600"
    )
    with TestConfig(config_str) as (directory, object_store):
        assert _azure_direct_download_expires_in(object_store) == 600


@pytest.mark.parametrize(
    "config_str,expires_in_of",
    [
        (get_example("boto3_direct_download.yml"), _boto3_direct_download_expires_in),
        (S3_DIRECT_DOWNLOAD_CONFIG_YAML, _s3_direct_download_expires_in),
        (AZURE_DIRECT_DOWNLOAD_CONFIG_YAML, _azure_direct_download_expires_in),
    ],
    ids=["boto3", "s3", "azure"],
)
@patch_object_stores_to_skip_initialize
def test_object_url_lasts_as_long_as_the_store_direct_downloads(config_str, expires_in_of):
    with TestConfig(config_str) as (directory, object_store):
        assert expires_in_of(object_store, get_url="get_object_url") == 3600


MiB = 1024 * 1024
GiB = 1024 * MiB
BOTO3_DIRECT_UPLOAD_CONFIG_YAML = get_example("boto3_direct_upload.yml")
BOTO3_DIRECT_UPLOAD_LARGE_CHUNK_CONFIG_YAML = BOTO3_DIRECT_UPLOAD_CONFIG_YAML + """
transfer:
  upload_multipart_chunksize: 10737418240
"""
DISTRIBUTED_DIRECT_UPLOAD_CONFIG_YAML = """
type: distributed
backends:
- id: s3
  type: boto3
  weight: 1
  enable_direct_upload: true
  auth:
    access_key: access_moo
    secret_key: secret_cow
  bucket:
    name: unique_bucket_name_all_lowercase
  cache:
    path: ${temp_directory}/object_store_cache
    size: 1000
- id: files
  type: disk
  weight: 1
  files_dir: "${temp_directory}/files"
"""


def _presigned_url(ClientMethod, Params, **kwargs):
    if ClientMethod == "upload_part":
        return f"https://s3.example.org/{Params['Key']}?part={Params['PartNumber']}"
    return f"https://s3.example.org/{Params['Key']}"


def _mock_boto3_client(object_store):
    object_store._client = MagicMock()
    object_store._client.generate_presigned_url.side_effect = _presigned_url
    object_store._client.create_multipart_upload.return_value = {"UploadId": "upload-1"}
    object_store._upload_signing_client = object_store._client
    return object_store._client


def _assert_parts_tile(parts, size):
    offset = 0
    for number, part in enumerate(parts, start=1):
        assert part["part_number"] == number
        assert part["offset"] == offset
        assert part["size"] > 0
        offset += part["size"]
    assert offset == size


@patch_object_stores_to_skip_initialize
def test_config_parse_enable_direct_upload():
    for config_str in [get_example("boto3_direct_upload.xml"), BOTO3_DIRECT_UPLOAD_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.enable_direct_upload is True
            assert object_store.direct_upload_expires_in == 3600

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict, "enable_direct_upload", True)
            _assert_key_has_value(as_dict, "direct_upload_expires_in", 3600)


@patch_object_stores_to_skip_initialize
def test_direct_upload_is_off_by_default():
    with TestConfig(get_example("boto3_simple.yml")) as (directory, object_store):
        client = _mock_boto3_client(object_store)
        assert object_store.direct_upload_expires_in == 24 * 60 * 60
        assert object_store.get_upload_target(MockDataset(1), size=1024) is None
        client.generate_presigned_url.assert_not_called()


DISK_DIRECT_UPLOAD_CONFIG_YAML = """
type: disk
files_dir: "${temp_directory}/files1"
enable_direct_upload: true
"""


def test_disk_store_issues_no_upload_targets():
    with TestConfig(DISK_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        assert object_store.get_upload_target(MockDataset(1), size=1024) is None


def test_store_issuing_no_multipart_uploads_refuses_to_complete_one():
    with TestConfig(DISK_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        with pytest.raises(NotImplementedError):
            object_store.complete_upload(MockDataset(1), "upload-1", [{"part_number": 1, "etag": '"a"', "size": 1}])


@patch_object_stores_to_skip_initialize
def test_upload_target_for_a_small_object_is_a_multipart_upload_of_one_part():
    # Completing the upload retires its part URLs; a presigned PUT could replace the object until it expired.
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)
        dataset = MockDataset(1)
        key = object_store._construct_path(dataset)

        target = object_store.get_upload_target(dataset, size=1024)

        assert target == MultipartUploadTarget(
            upload_id="upload-1",
            parts=[{"part_number": 1, "url": f"https://s3.example.org/{key}?part=1", "offset": 0, "size": 1024}],
            # boto3's default, as for the store's own uploads.
            max_concurrency=10,
        )
        client.generate_presigned_url.assert_called_once_with(
            ClientMethod="upload_part",
            Params={
                "Bucket": "unique_bucket_name_all_lowercase",
                "Key": key,
                "UploadId": "upload-1",
                "PartNumber": 1,
                "ContentLength": 1024,
            },
            ExpiresIn=3600,
            HttpMethod="PUT",
        )


@patch_object_stores_to_skip_initialize
def test_upload_target_lets_the_uploader_put_as_many_parts_at_once_as_the_store_uploads():
    config = BOTO3_DIRECT_UPLOAD_CONFIG_YAML + """
transfer:
  upload_max_concurrency: 3
"""
    with TestConfig(config) as (directory, object_store):
        _mock_boto3_client(object_store)

        target = object_store.get_upload_target(MockDataset(1), size=20 * MiB)

        assert isinstance(target, MultipartUploadTarget)
        assert target.max_concurrency == 3


@patch_object_stores_to_skip_initialize
def test_upload_target_lets_the_uploader_put_one_part_at_a_time_where_the_store_uploads_without_threads():
    # boto3 ignores max_concurrency without threads.
    config = BOTO3_DIRECT_UPLOAD_CONFIG_YAML + """
transfer:
  upload_max_concurrency: 3
  upload_use_threads: false
"""
    with TestConfig(config) as (directory, object_store):
        _mock_boto3_client(object_store)

        target = object_store.get_upload_target(MockDataset(1), size=20 * MiB)

        assert isinstance(target, MultipartUploadTarget)
        assert target.max_concurrency == 1


@patch_object_stores_to_skip_initialize
def test_empty_object_has_no_direct_upload_target():
    # A part can't be empty: Galaxy takes the upload itself.
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)

        assert object_store.get_upload_target(MockDataset(1), size=0) is None
        client.create_multipart_upload.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_upload_target_addresses_a_file_stored_with_the_object():
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        _mock_boto3_client(object_store)
        dataset = MockDataset(1)
        location = {"extra_dir": "dataset_1_files/sub", "alt_name": "part.txt"}

        target = object_store.get_upload_target(dataset, size=3, **location)

        assert isinstance(target, MultipartUploadTarget)
        assert target.parts[0]["url"] == (
            f"https://s3.example.org/{object_store._construct_path(dataset, **location)}?part=1"
        )


@patch_object_stores_to_skip_initialize
def test_upload_target_for_a_large_object_is_a_multipart_upload():
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)
        dataset = MockDataset(1)
        key = object_store._construct_path(dataset)

        # boto3's default 8 MiB multipart threshold and part size apply.
        target = object_store.get_upload_target(dataset, size=20 * MiB)

        assert isinstance(target, MultipartUploadTarget)
        assert target.upload_id == "upload-1"
        client.create_multipart_upload.assert_called_once_with(Bucket="unique_bucket_name_all_lowercase", Key=key)
        assert [(part["offset"], part["size"]) for part in target.parts] == [
            (0, 8 * MiB),
            (8 * MiB, 8 * MiB),
            (16 * MiB, 4 * MiB),
        ]
        _assert_parts_tile(target.parts, 20 * MiB)
        assert [part["url"] for part in target.parts] == [f"https://s3.example.org/{key}?part={n}" for n in (1, 2, 3)]
        part_presigns = [c.kwargs for c in client.generate_presigned_url.call_args_list]
        assert part_presigns[2] == {
            "ClientMethod": "upload_part",
            "Params": {
                "Bucket": "unique_bucket_name_all_lowercase",
                "Key": key,
                "UploadId": "upload-1",
                "PartNumber": 3,
                "ContentLength": 4 * MiB,
            },
            "ExpiresIn": 3600,
            "HttpMethod": "PUT",
        }


@patch_object_stores_to_skip_initialize
def test_multipart_upload_stays_within_the_s3_part_limit():
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        _mock_boto3_client(object_store)
        size = 200 * GiB + 1

        target = object_store.get_upload_target(MockDataset(1), size=size)

        assert isinstance(target, MultipartUploadTarget)
        assert len(target.parts) <= 10000
        _assert_parts_tile(target.parts, size)


@patch_object_stores_to_skip_initialize
def test_parts_never_exceed_the_s3_part_limit():
    with TestConfig(BOTO3_DIRECT_UPLOAD_LARGE_CHUNK_CONFIG_YAML) as (directory, object_store):
        _mock_boto3_client(object_store)

        target = object_store.get_upload_target(MockDataset(1), size=5 * GiB + 1)

        assert isinstance(target, MultipartUploadTarget)
        assert [part["size"] for part in target.parts] == [5 * GiB, 1]


@patch_object_stores_to_skip_initialize
def test_complete_upload_completes_the_multipart_upload_in_part_order():
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)
        dataset = MockDataset(1)
        location = {"extra_dir": "dataset_1_files", "alt_name": "big.bin"}

        object_store.complete_upload(
            dataset,
            "upload-1",
            [{"part_number": 2, "etag": '"b"', "size": 1}, {"part_number": 1, "etag": '"a"', "size": 5 * MiB}],
            **location,
        )

        client.complete_multipart_upload.assert_called_once_with(
            Bucket="unique_bucket_name_all_lowercase",
            Key=object_store._construct_path(dataset, **location),
            UploadId="upload-1",
            MultipartUpload={"Parts": [{"PartNumber": 1, "ETag": '"a"'}, {"PartNumber": 2, "ETag": '"b"'}]},
        )


@patch_object_stores_to_skip_initialize
def test_complete_upload_refuses_a_part_without_an_etag():
    # S3 answers every part's upload with an ETag, and checks it when completing.
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)

        with pytest.raises(RequestParameterInvalidException):
            object_store.complete_upload(MockDataset(1), "upload-1", [{"part_number": 1, "etag": None, "size": 1}])
        client.complete_multipart_upload.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_complete_upload_refuses_parts_s3_does_not_hold_as_reported():
    # S3 compares each part's reported ETag with the part it holds, which may have been replaced since.
    with TestConfig(BOTO3_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store)
        client.complete_multipart_upload.side_effect = ClientError(
            {"Error": {"Code": "InvalidPart", "Message": "The specified entity tag might not have matched."}},
            "CompleteMultipartUpload",
        )

        with pytest.raises(RequestParameterInvalidException):
            object_store.complete_upload(MockDataset(1), "upload-1", [{"part_number": 1, "etag": '"a"', "size": 1}])


@patch_object_stores_to_skip_initialize
def test_distributed_store_issues_upload_targets_from_the_objects_backend():
    with TestConfig(DISTRIBUTED_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        _mock_boto3_client(object_store.backends["s3"])
        in_s3, on_disk = MockDataset(1), MockDataset(2)
        in_s3.object_store_id, on_disk.object_store_id = "s3", "files"

        assert isinstance(object_store.get_upload_target(in_s3, size=1024), MultipartUploadTarget)
        assert object_store.get_upload_target(on_disk, size=1024) is None


@patch_object_stores_to_skip_initialize
def test_distributed_store_completes_uploads_in_the_objects_backend():
    with TestConfig(DISTRIBUTED_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        client = _mock_boto3_client(object_store.backends["s3"])
        in_s3 = MockDataset(1)
        in_s3.object_store_id = "s3"

        object_store.complete_upload(in_s3, "upload-1", [{"part_number": 1, "etag": '"a"', "size": 1}])

        assert client.complete_multipart_upload.call_args.kwargs["UploadId"] == "upload-1"


BOTO3_TEE_STREAMING_TEST_CONFIG_YAML = """
type: boto3
auth:
  access_key: access_moo
  secret_key: secret_cow

bucket:
  name: unique_bucket_name_all_lowercase

cache:
  path: "${temp_directory}/object_store_cache"
  size: 1000

extra_dirs:
- type: job_work
  path: "${temp_directory}/job_working_directory_s3"
- type: temp
  path: "${temp_directory}/tmp_s3"
"""

# A cache of about a byte (its size is in gigabytes), so that any object is bigger than it.
BOTO3_TEE_STREAMING_TINY_CACHE_TEST_CONFIG_YAML = BOTO3_TEE_STREAMING_TEST_CONFIG_YAML.replace(
    "size: 1000", "size: 0.000000001"
)


# The examples cache under a relative ``database/``, shared by every test run from the checkout.
AZURE_TEMP_CACHE_TEST_CONFIG_YAML = get_example("azure_simple.yml").replace("database/", "${temp_directory}/")
CLOUD_AWS_TEMP_CACHE_TEST_CONFIG_YAML = get_example("cloud_aws_simple.yml").replace("database/", "${temp_directory}/")


def _cache_path_for(object_store, dataset):
    rel_path = object_store._construct_path(dataset)
    return object_store._get_cache_path(rel_path, object_store._get_object_id(dataset))


def _write_cached(object_store, dataset, content: bytes):
    cache_path = _cache_path_for(object_store, dataset)
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "wb") as f:
        f.write(content)
    return cache_path


def _stub_s3_client(object_store):
    """Give a boto3 store a real S3 client and stub its responses, checking requests against the S3 API."""
    object_store._client = boto3.client(
        "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    return Stubber(object_store._client)


def _get_object_head_params(object_store, dataset, size):
    return {"Bucket": object_store.bucket, "Key": object_store._construct_path(dataset), "Range": f"bytes=0-{size - 1}"}


def _leftover_temp_files(cache_path):
    cache_dir = os.path.dirname(cache_path)
    if not os.path.exists(cache_dir):
        return []
    return [name for name in os.listdir(cache_dir) if name.endswith(".tmp")]


def _remote_stream(chunks, on_close=None):
    """Build what `_stream_remote` returns: an open read, plus the call that releases it."""
    return RemoteDataStream(iter(chunks), on_close or (lambda: None))


@patch_object_stores_to_skip_initialize
def test_get_data_stream_tees_remote_bytes_into_cache():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1", b"chunk2"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset)
            assert stream is not None
            assert b"".join(stream) == b"chunk1chunk2"

        cache_path = _cache_path_for(object_store, dataset)
        with open(cache_path, "rb") as f:
            assert f.read() == b"chunk1chunk2"
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_get_data_stream_discards_partial_cache_when_client_disconnects():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1", b"chunk2"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset)
            assert stream is not None
            assert next(stream) == b"chunk1"
            # A client disconnecting mid-download closes the generator.
            stream.close()

        cache_path = _cache_path_for(object_store, dataset)
        assert not os.path.exists(cache_path)
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_get_data_stream_discards_partial_cache_when_remote_read_fails():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)

        def failing_chunks():
            yield b"chunk1"
            raise OSError("connection reset by the object store")

        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream(failing_chunks())),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset)
            assert stream is not None
            with pytest.raises(OSError):
                b"".join(stream)

        cache_path = _cache_path_for(object_store, dataset)
        assert not os.path.exists(cache_path)
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_get_data_stream_bypasses_cache_when_object_is_bigger_than_cache():
    with TestConfig(BOTO3_TEE_STREAMING_TINY_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1", b"chunk2"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset)
            assert stream is not None
            assert b"".join(stream) == b"chunk1chunk2"

        cache_path = _cache_path_for(object_store, dataset)
        assert not os.path.exists(cache_path)
        assert _leftover_temp_files(cache_path) == []


METADATA_FILE_PATH = dict(extra_dir="_metadata_files", extra_dir_at_root=True, alt_name="metadata_5.dat")


@patch_object_stores_to_skip_initialize
def test_get_data_stream_can_leave_the_cache_untouched():
    # For a file whose cached copy alone would mislead, such as one of a directory's files.
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1", b"chunk2"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset, write_cache=False)
            assert stream is not None
            assert b"".join(stream) == b"chunk1chunk2"

        cache_path = _cache_path_for(object_store, dataset)
        assert not os.path.exists(cache_path)
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_get_data_stream_reads_an_object_at_a_path_within_the_object():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"meta"])) as stream_remote,
            patch.object(object_store, "_get_remote_size", return_value=4),
        ):
            stream = object_store.get_data_stream(dataset, **METADATA_FILE_PATH)
            assert stream is not None
            assert b"".join(stream) == b"meta"
        stream_remote.assert_called_once_with(object_store._construct_path(dataset, **METADATA_FILE_PATH))


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_for_a_path_within_the_object():
    with TestConfig(get_example("boto3_direct_download.yml")) as (directory, object_store):
        object_store._client = MagicMock()
        object_store._client.generate_presigned_url.return_value = "https://s3.example.org/signed"
        dataset = MockDataset(1)
        with patch.object(object_store, "_exists", return_value=True):
            url = object_store.get_direct_download_url(dataset, **METADATA_FILE_PATH)
        assert url == "https://s3.example.org/signed"
        _, call_kwargs = object_store._client.generate_presigned_url.call_args
        assert call_kwargs["Params"]["Key"] == object_store._construct_path(dataset, **METADATA_FILE_PATH)


# Shorter than any store's default, as for a client that follows the URL at once.
PRESIGN_LIFETIME = 60

DISTRIBUTED_DIRECT_DOWNLOAD_CONFIG_YAML = """
type: distributed
backends:
- id: presigning
  weight: 1
  type: boto3
  enable_direct_download: true
  auth:
    access_key: access_moo
    secret_key: secret_cow
  bucket:
    name: unique_bucket_name_all_lowercase
  cache:
    path: ${temp_directory}/object_store_cache
    size: 1000
  extra_dirs:
  - type: job_work
    path: ${temp_directory}/job_working_directory_boto3
  - type: temp
    path: ${temp_directory}/tmp_boto3
"""


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_lasts_as_long_as_asked():
    with TestConfig(get_example("boto3_direct_download.yml")) as (directory, object_store):
        object_store._client = MagicMock()
        with patch.object(object_store, "_exists", return_value=True):
            object_store.get_direct_download_url(MockDataset(1), expires_in=PRESIGN_LIFETIME)
        _, call_kwargs = object_store._client.generate_presigned_url.call_args
        assert call_kwargs["ExpiresIn"] == PRESIGN_LIFETIME


@patch_object_stores_to_skip_initialize
def test_get_direct_download_url_lasts_no_longer_than_the_store_allows():
    config_str = get_example("boto3_direct_download.yml").replace(
        "enable_direct_download: true", "enable_direct_download: true\ndirect_download_expires_in: 600"
    )
    with TestConfig(config_str) as (directory, object_store):
        object_store._client = MagicMock()
        with patch.object(object_store, "_exists", return_value=True):
            object_store.get_direct_download_url(MockDataset(1), expires_in=900)
        _, call_kwargs = object_store._client.generate_presigned_url.call_args
        assert call_kwargs["ExpiresIn"] == 600


@patch_object_stores_to_skip_initialize
def test_distributed_get_direct_download_url_lasts_as_long_as_asked():
    with TestConfig(DISTRIBUTED_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        backend = object_store.backends["presigning"]
        backend._client = MagicMock()
        dataset = MockDataset(1)
        dataset.object_store_id = "presigning"
        with patch.object(backend, "_exists", return_value=True):
            object_store.get_direct_download_url(dataset, expires_in=PRESIGN_LIFETIME)
        _, call_kwargs = backend._client.generate_presigned_url.call_args
        assert call_kwargs["ExpiresIn"] == PRESIGN_LIFETIME


@patch_object_stores_to_skip_initialize
def test_azure_get_direct_download_url_lasts_as_long_as_asked():
    config = get_example("azure_simple.yml") + "enable_direct_download: true\n"
    with TestConfig(config) as (directory, object_store):
        issued = datetime(2026, 1, 1)
        with (
            patch.object(object_store, "_exists", return_value=True),
            patch.object(object_store, "_blob_client"),
            patch("galaxy.objectstore.azure_blob.now", return_value=issued),
            # create=True: the Azure SDK is optional, so these names may not be bound.
            patch("galaxy.objectstore.azure_blob.BlobSasPermissions", create=True),
            patch("galaxy.objectstore.azure_blob.generate_blob_sas", create=True, return_value="sig=x") as generate_sas,
        ):
            object_store.get_direct_download_url(MockDataset(1), expires_in=PRESIGN_LIFETIME)
        assert generate_sas.call_args.kwargs["expiry"] == issued + timedelta(seconds=PRESIGN_LIFETIME)


@patch_object_stores_to_skip_initialize
def test_s3_get_direct_download_url_lasts_as_long_as_asked():
    with TestConfig(S3_TEST_CONFIG_YAML + "enable_direct_download: true\n") as (directory, object_store):
        object_store._bucket = MagicMock()
        with (
            patch.object(object_store, "_exists", return_value=True),
            # create=True: boto is optional, so Key may not be bound.
            patch("galaxy.objectstore.s3.Key", create=True) as key,
        ):
            object_store.get_direct_download_url(MockDataset(1), expires_in=PRESIGN_LIFETIME)
        assert key.return_value.generate_url.call_args.kwargs["expires_in"] == PRESIGN_LIFETIME


@patch_object_stores_to_skip_initialize
def test_get_data_stream_does_not_cache_a_truncated_object():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        # The store says the object is 12 bytes but the stream ends after 6.
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(dataset)
            assert stream is not None
            with pytest.raises(OSError):
                b"".join(stream)

        cache_path = _cache_path_for(object_store, dataset)
        # Publishing it would poison the cache: every later download would serve half an object.
        assert not os.path.exists(cache_path)
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_get_data_stream_left_out_of_the_cache_rejects_a_truncated_object():
    # A reader given fewer bytes than the store's size, with no error, takes the object as complete.
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        with (
            patch.object(object_store, "_stream_remote", return_value=_remote_stream([b"chunk1"])),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(MockDataset(1), write_cache=False)
            assert stream is not None
            with pytest.raises(OSError, match="returned 6 bytes, expected 12"):
                b"".join(stream)


@patch_object_stores_to_skip_initialize
def test_get_data_stream_returns_none_when_remote_size_is_unknown():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        # Backends report an unknown size as a negative number; without a size there is nothing to
        # check a streamed object against, so fall back to pulling it into the cache.
        with (
            patch.object(object_store, "_stream_remote") as stream_remote,
            patch.object(object_store, "_get_remote_size", return_value=-1),
        ):
            assert object_store.get_data_stream(MockDataset(1)) is None
            # Deciding against streaming after opening the read would strand the connection: nobody
            # owns it once None is returned in its place.
            stream_remote.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_get_data_stream_does_not_open_a_read_it_cannot_hand_over():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        # Same reason, for the other way the decision can go wrong: a size lookup that raises.
        with (
            patch.object(object_store, "_stream_remote") as stream_remote,
            patch.object(object_store, "_get_remote_size", side_effect=OSError("no such key")),
        ):
            assert object_store.get_data_stream(MockDataset(1)) is None
            stream_remote.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_get_data_stream_releases_the_remote_read_when_the_client_disconnects():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        closed = []
        with (
            patch.object(
                object_store,
                "_stream_remote",
                return_value=_remote_stream([b"chunk1", b"chunk2"], on_close=lambda: closed.append(True)),
            ),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(MockDataset(1))
            assert stream is not None
            assert next(stream) == b"chunk1"
            stream.close()
            # An abandoned read has to hand its connection back, or a cancelled download costs one
            # from the pool for as long as the store keeps the response open.
            assert closed == [True]


@patch_object_stores_to_skip_initialize
def test_get_data_stream_releases_the_remote_read_before_the_first_chunk():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        closed = []
        with (
            patch.object(
                object_store,
                "_stream_remote",
                return_value=_remote_stream([b"chunk1", b"chunk2"], on_close=lambda: closed.append(True)),
            ),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(MockDataset(1))
            assert stream is not None
            stream.close()
            # A client can disappear while response headers are being sent, before Starlette asks
            # the iterator for its first chunk. The already-open read must still be released.
            assert closed == [True]


@patch_object_stores_to_skip_initialize
def test_get_data_stream_releases_the_remote_read_when_it_errors():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        closed = []

        def failing_chunks():
            yield b"chunk1"
            raise OSError("connection reset by the object store")

        with (
            patch.object(
                object_store,
                "_stream_remote",
                return_value=_remote_stream(failing_chunks(), on_close=lambda: closed.append(True)),
            ),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(MockDataset(1))
            assert stream is not None
            with pytest.raises(OSError):
                b"".join(stream)
            assert closed == [True]


@patch_object_stores_to_skip_initialize
def test_get_data_stream_releases_the_remote_read_when_it_is_not_cached():
    with TestConfig(BOTO3_TEE_STREAMING_TINY_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        closed = []
        with (
            patch.object(
                object_store,
                "_stream_remote",
                return_value=_remote_stream([b"chunk1", b"chunk2"], on_close=lambda: closed.append(True)),
            ),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            stream = object_store.get_data_stream(MockDataset(1))
            assert stream is not None
            # The bigger-than-cache path skips the tee entirely; it still owns the read.
            assert b"".join(stream) == b"chunk1chunk2"
            assert closed == [True]


@patch_object_stores_to_skip_initialize
def test_get_data_stream_returns_none_when_already_cached():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        cache_path = _cache_path_for(object_store, dataset)
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "wb") as f:
            f.write(b"already cached")

        with patch.object(object_store, "_stream_remote") as stream_remote:
            # Cached objects are served from disk so that ranges and X-Accel still work.
            assert object_store.get_data_stream(dataset) is None
            stream_remote.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_get_data_stream_returns_none_when_backend_cannot_stream():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        with patch.object(object_store, "_stream_remote", return_value=None):
            assert object_store.get_data_stream(MockDataset(1)) is None


@patch_object_stores_to_skip_initialize
def test_get_data_stream_returns_none_when_opening_remote_stream_fails():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        # Failing to open the stream must fall back to the pull path, not raise.
        with patch.object(object_store, "_stream_remote", side_effect=OSError("no such key")):
            assert object_store.get_data_stream(MockDataset(1)) is None


def test_get_data_stream_disk_store_returns_none():
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        assert object_store.get_data_stream(MockDataset(1)) is None


@patch_object_stores_to_skip_initialize
def test_get_data_stream_concurrent_streams_do_not_corrupt_cache():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with (
            patch.object(
                object_store, "_stream_remote", side_effect=lambda rel_path: _remote_stream([b"chunk1", b"chunk2"])
            ),
            patch.object(object_store, "_get_remote_size", return_value=12),
        ):
            first = object_store.get_data_stream(dataset)
            second = object_store.get_data_stream(dataset)
            assert first is not None and second is not None
            # Interleave the two downloads of the same uncached object.
            assert next(first) == b"chunk1"
            assert next(second) == b"chunk1"
            assert b"".join(first) == b"chunk2"
            assert b"".join(second) == b"chunk2"

        cache_path = _cache_path_for(object_store, dataset)
        with open(cache_path, "rb") as f:
            assert f.read() == b"chunk1chunk2"
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_atomic_download_concurrent_downloads_do_not_share_a_temp_file():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        cache_path = _cache_path_for(object_store, dataset)
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)

        # Two downloads of the same uncached object overlap: sharing one temp file lets the second
        # truncate what the first is still writing, publishing a corrupt object into the cache.
        with object_store._atomic_download(cache_path) as first_tmp:
            with object_store._atomic_download(cache_path) as second_tmp:
                assert first_tmp != second_tmp
                with open(second_tmp, "wb") as f:
                    f.write(b"a complete object")
            with open(first_tmp, "wb") as f:
                f.write(b"a complete object")

        with open(cache_path, "rb") as f:
            assert f.read() == b"a complete object"
        assert _leftover_temp_files(cache_path) == []


@patch_object_stores_to_skip_initialize
def test_stream_remote_boto3_reads_object_body_in_chunks():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        body = MagicMock()
        body.iter_chunks.return_value = iter([b"chunk1", b"chunk2"])
        object_store._client = MagicMock()
        object_store._client.get_object.return_value = {"Body": body}

        with object_store._stream_remote("000/dataset_1.dat") as chunks:
            assert list(chunks) == [b"chunk1", b"chunk2"]

        _, call_kwargs = object_store._client.get_object.call_args
        assert call_kwargs["Bucket"] == object_store.bucket
        assert call_kwargs["Key"] == "000/dataset_1.dat"


@patch_object_stores_to_skip_initialize
def test_stream_remote_boto3_closes_the_response_body_not_just_the_chunk_iterator():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        body = MagicMock()
        # botocore builds iter_chunks as a plain generator over StreamingBody.read, so closing it
        # ends the loop and leaves the response -- and its pooled connection -- open.
        body.iter_chunks.return_value = iter([b"chunk1", b"chunk2"])
        object_store._client = MagicMock()
        object_store._client.get_object.return_value = {"Body": body}

        with object_store._stream_remote("000/dataset_1.dat") as chunks:
            assert next(chunks) == b"chunk1"
            body.close.assert_not_called()

        body.close.assert_called_once_with()


@patch_object_stores_to_skip_initialize
def test_stream_remote_azure_reads_blob_in_chunks():
    with TestConfig(get_example("azure_simple.yml")) as (directory, object_store):
        blob_client = MagicMock()
        blob_client.download_blob.return_value.chunks.return_value = iter([b"chunk1", b"chunk2"])
        with patch.object(object_store, "_blob_client", return_value=blob_client) as blob_client_for:
            with object_store._stream_remote("000/dataset_1.dat") as chunks:
                assert list(chunks) == [b"chunk1", b"chunk2"]

            blob_client_for.assert_called_once_with("000/dataset_1.dat")


@patch_object_stores_to_skip_initialize
def test_stream_remote_cloud_reads_object_content_in_chunks():
    with TestConfig(get_example("cloud_aws_simple.yml")) as (directory, object_store):
        key = MagicMock()
        content = MagicMock()
        content.__iter__.return_value = iter([b"chunk1", b"chunk2"])
        key.iter_content.return_value = content
        object_store.bucket = MagicMock()
        object_store.bucket.objects.get.return_value = key

        with object_store._stream_remote("000/dataset_1.dat") as chunks:
            assert list(chunks) == [b"chunk1", b"chunk2"]

        object_store.bucket.objects.get.assert_called_once_with("000/dataset_1.dat")
        # Chunk size is the caller's to set (cloudbridge >= 4.4.0); left to the provider it was
        # 4 KiB on AWS, which costs a threadpool hop per 4 KiB of a multi-GB download.
        key.iter_content.assert_called_once_with(chunk_size=STREAM_CHUNK_SIZE)
        content.close.assert_called_once_with()


@patch_object_stores_to_skip_initialize
def test_stream_remote_s3_reads_key_in_chunks():
    # boto2 backs both aws_s3 and generic_s3; #19255 reports generic_s3 truncating 4GB downloads to
    # 3GB, which the tee's size check turns into a failure instead of a corrupt file.
    with TestConfig(S3_TEST_CONFIG_YAML) as (directory, object_store):
        key = MagicMock()
        key.read.side_effect = [b"chunk1", b"chunk2", b""]
        object_store._bucket = MagicMock()
        object_store._bucket.get_key.return_value = key

        with object_store._stream_remote("000/dataset_1.dat") as chunks:
            assert list(chunks) == [b"chunk1", b"chunk2"]

        object_store._bucket.get_key.assert_called_once_with("000/dataset_1.dat")
        assert key.read.call_args_list == [call(STREAM_CHUNK_SIZE)] * 3
        # fast=True, or releasing an abandoned key would first read the rest of the object.
        key.close.assert_called_once_with(fast=True)


@patch_object_stores_to_skip_initialize
def test_stream_remote_s3_returns_none_for_a_missing_key():
    with TestConfig(S3_TEST_CONFIG_YAML) as (directory, object_store):
        object_store._bucket = MagicMock()
        object_store._bucket.get_key.return_value = None

        assert object_store._stream_remote("000/dataset_1.dat") is None


def test_get_data_head_disk_store_reads_the_start_of_the_file():
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        directory.write("the stored data", "files1/000/dataset_1.dat")
        assert object_store.get_data_head(MockDataset(1), 10) == b"the stored"
        assert object_store.get_data_head(MockDataset(1), 100) == b"the stored data"


def test_get_data_head_disk_store_fails_for_a_missing_object():
    with TestConfig(DISK_TEST_CONFIG) as (directory, object_store):
        with pytest.raises(ObjectNotFound):
            object_store.get_data_head(MockDataset(1), 10)


def test_get_data_head_distributed_store_reads_from_the_backend_holding_the_object():
    with TestConfig(DISTRIBUTED_TEST_CONFIG) as (directory, object_store):
        dataset = MockDataset(1)
        working_path = directory.write("the stored data", "job_working_directory/example_output")
        object_store.update_from_file(dataset, file_name=working_path, create=True)
        assert object_store.get_data_head(dataset, 10) == b"the stored"


@patch_object_stores_to_skip_initialize
def test_get_data_head_boto3_reads_a_byte_range_instead_of_a_stale_cached_copy():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        # Left by creating the object, while the data was written to the bucket from another host.
        cache_path = _write_cached(object_store, dataset, b"")
        # More than the range, as from an endpoint that ignores it: only the requested bytes are read.
        body = StreamingBody(io.BytesIO(b"the stored data"), len(b"the stored data"))
        # Any request but the ranged GetObject, like pulling the object into the cache, fails the stubber.
        with _stub_s3_client(object_store) as stubber:
            stubber.add_response("get_object", {"Body": body}, _get_object_head_params(object_store, dataset, 10))
            assert object_store.get_data_head(dataset, 10) == b"the stored"
            stubber.assert_no_pending_responses()
        assert os.path.getsize(cache_path) == 0


@patch_object_stores_to_skip_initialize
def test_get_data_head_boto3_reads_nothing_from_an_empty_object():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with _stub_s3_client(object_store) as stubber:
            stubber.add_client_error(
                "get_object",
                service_error_code="InvalidRange",
                http_status_code=416,
                expected_params=_get_object_head_params(object_store, dataset, 10),
            )
            assert object_store.get_data_head(dataset, 10) == b""


@patch_object_stores_to_skip_initialize
def test_get_data_head_reads_nothing_for_zero_bytes():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        # No response is stubbed: any request fails the test.
        with _stub_s3_client(object_store):
            assert object_store.get_data_head(MockDataset(1), 0) == b""


@patch_object_stores_to_skip_initialize
def test_get_data_head_boto3_fails_for_a_missing_object():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        with _stub_s3_client(object_store) as stubber:
            stubber.add_client_error(
                "get_object",
                service_error_code="NoSuchKey",
                http_status_code=404,
                expected_params=_get_object_head_params(object_store, dataset, 10),
            )
            with pytest.raises(ObjectNotFound):
                object_store.get_data_head(dataset, 10)


@patch_object_stores_to_skip_initialize
def test_get_data_head_boto3_fails_for_a_missing_object_with_an_empty_cached_copy():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        # Created along with the object, so it doesn't show the object was ever written.
        _write_cached(object_store, dataset, b"")
        with _stub_s3_client(object_store) as stubber:
            stubber.add_client_error(
                "get_object",
                service_error_code="NoSuchKey",
                http_status_code=404,
                expected_params=_get_object_head_params(object_store, dataset, 10),
            )
            with pytest.raises(ObjectNotFound):
                object_store.get_data_head(dataset, 10)


@patch_object_stores_to_skip_initialize
def test_get_data_head_azure_reads_a_byte_range_instead_of_a_stale_cached_copy():
    with TestConfig(AZURE_TEMP_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        cache_path = _write_cached(object_store, dataset, b"")
        blob_client = MagicMock()
        blob_client.download_blob.return_value.readall.return_value = b"the stored"
        with patch.object(object_store, "_blob_client", return_value=blob_client) as blob_client_for:
            assert object_store.get_data_head(dataset, 10) == b"the stored"

        blob_client_for.assert_called_once_with(object_store._construct_path(dataset))
        blob_client.download_blob.assert_called_once_with(offset=0, length=10)
        assert os.path.getsize(cache_path) == 0


@patch_object_stores_to_skip_initialize
def test_get_data_head_azure_reads_nothing_from_an_empty_blob():
    azure_exceptions = pytest.importorskip("azure.core.exceptions")
    with TestConfig(AZURE_TEMP_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        blob_client = MagicMock()
        blob_client.download_blob.side_effect = azure_exceptions.HttpResponseError(
            response=SimpleNamespace(status_code=416, reason="Range Not Satisfiable")
        )
        with patch.object(object_store, "_blob_client", return_value=blob_client):
            assert object_store.get_data_head(MockDataset(1), 10) == b""


@patch_object_stores_to_skip_initialize
def test_get_data_head_azure_fails_for_a_missing_blob():
    azure_exceptions = pytest.importorskip("azure.core.exceptions")
    with TestConfig(AZURE_TEMP_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        blob_client = MagicMock()
        blob_client.download_blob.side_effect = azure_exceptions.ResourceNotFoundError(
            response=SimpleNamespace(status_code=404, reason="The specified blob does not exist.")
        )
        with patch.object(object_store, "_blob_client", return_value=blob_client):
            with pytest.raises(ObjectNotFound):
                object_store.get_data_head(MockDataset(1), 10)


@patch_object_stores_to_skip_initialize
def test_exists_remotely_azure_reports_a_directory_without_blobs_as_missing():
    with TestConfig(get_example("azure_simple.yml")) as (directory, object_store):
        # Like the SDK's pager, an empty iterator is truthy.
        with patch.object(object_store, "_blobs_from", return_value=iter([])):
            assert object_store._exists_remotely("000/dataset_1_files/") is False


@patch_object_stores_to_skip_initialize
def test_get_data_head_boto3_reads_the_cached_copy_of_an_object_missing_from_the_bucket():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        # As left by a failed push.
        _write_cached(object_store, dataset, b"the cached data")
        with _stub_s3_client(object_store) as stubber:
            stubber.add_client_error(
                "get_object",
                service_error_code="NoSuchKey",
                http_status_code=404,
                expected_params=_get_object_head_params(object_store, dataset, 10),
            )
            assert object_store.get_data_head(dataset, 10) == b"the cached"


@patch_object_stores_to_skip_initialize
def test_get_data_head_stops_streaming_once_it_has_enough_bytes():
    with TestConfig(CLOUD_AWS_TEMP_CACHE_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        _write_cached(object_store, dataset, b"")
        closed = []
        chunks = iter([b"the ", b"stored", b" data"])
        with patch.object(
            object_store, "_stream_remote", return_value=_remote_stream(chunks, lambda: closed.append(True))
        ):
            assert object_store.get_data_head(dataset, 7) == b"the sto"
        assert closed == [True]
        assert next(chunks) == b" data"


@patch_object_stores_to_skip_initialize
def test_get_data_head_reads_the_cached_copy_when_the_backend_cannot_stream():
    with TestConfig(PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        _write_cached(object_store, dataset, b"the cached data")
        assert object_store.get_data_head(dataset, 10) == b"the cached"


@patch_object_stores_to_skip_initialize
def test_get_data_head_refreshes_an_empty_cached_copy_when_the_backend_cannot_stream():
    with TestConfig(PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        _write_cached(object_store, dataset, b"")

        def download(rel_path, *, cache_path, cache_target):
            with open(cache_path, "wb") as f:
                f.write(b"the stored data")
            return True

        with (
            patch.object(object_store, "_exists", return_value=True),
            patch.object(object_store, "_download", side_effect=download),
        ):
            assert object_store.get_data_head(dataset, 10) == b"the stored"


EXTRA_FILES_DIR = "dataset_1_files"
EXTRA_FILES = ["Sequences", "sub/deep.txt"]
# Remote keys around dataset 1's extra files: its primary file, a directory marker, and a
# neighbouring dataset whose directory name shares dataset 1's as a prefix.
REMOTE_KEYS = [
    "000/dataset_1.dat",
    "000/dataset_1_files/",
    "000/dataset_1_files/Sequences",
    "000/dataset_1_files/sub/deep.txt",
    "000/dataset_10_files/Other",
]


def test_disk_store_lists_the_files_in_a_directory_of_the_object():
    with TestConfig(DISK_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        for name in EXTRA_FILES:
            source = directory.write(name, f"job_working_directory1/{name}")
            object_store.update_from_file(
                dataset, extra_dir=EXTRA_FILES_DIR, alt_name=name, file_name=source, create=True
            )
        directory.write("other", "files1/000/dataset_10_files/Other")

        assert object_store.list_files(dataset, extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


def test_disk_store_lists_no_files_for_a_missing_directory():
    with TestConfig(DISK_TEST_CONFIG_YAML) as (directory, object_store):
        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == []


def test_distributed_store_lists_the_files_from_the_backend_holding_the_object():
    with TestConfig(DISTRIBUTED_TEST_CONFIG_YAML) as (directory, object_store):
        dataset = MockDataset(1)
        object_store.create(dataset)
        for name in EXTRA_FILES:
            source = directory.write(name, f"tmp/{name}")
            object_store.update_from_file(
                dataset, extra_dir=EXTRA_FILES_DIR, alt_name=name, file_name=source, create=True
            )

        assert object_store.list_files(dataset, extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


def test_hierarchical_store_lists_the_files_from_the_backend_holding_the_directory():
    with TestConfig(HIERARCHICAL_TEST_CONFIG_YAML) as (directory, object_store):
        for name in EXTRA_FILES:
            directory.write(name, f"files2/000/{EXTRA_FILES_DIR}/{name}")

        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_boto3_store_lists_the_files_in_a_directory_of_the_object():
    with TestConfig(BOTO3_TEE_STREAMING_TEST_CONFIG_YAML) as (directory, object_store):

        def paginate(Bucket, Prefix, **kwargs):
            return [{"Contents": [{"Key": key, "Size": 1} for key in REMOTE_KEYS if key.startswith(Prefix)]}]

        object_store._client = MagicMock()
        object_store._client.get_paginator.return_value.paginate.side_effect = paginate

        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_s3_store_lists_the_files_in_a_directory_of_the_object():
    with TestConfig(S3_TEST_CONFIG_YAML) as (directory, object_store):
        object_store._bucket = MagicMock()
        object_store._bucket.list.side_effect = lambda prefix: [
            SimpleNamespace(key=key, size=1) for key in REMOTE_KEYS if key.startswith(prefix)
        ]

        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_cloud_store_lists_the_files_in_a_directory_of_the_object():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        bucket = _cloud_bucket()
        bucket.objects = _FakePagedObjectContainer([_fake_remote_key(key) for key in REMOTE_KEYS], page_size=2)
        object_store.bucket = bucket

        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_azure_store_lists_the_files_in_a_directory_of_the_object():
    with TestConfig(AZURE_BLOB_TEST_CONFIG_YAML) as (directory, object_store):
        object_store.service = MagicMock()
        object_store.service.get_container_client.return_value.list_blobs.side_effect = lambda name_starts_with: [
            SimpleNamespace(name=key) for key in REMOTE_KEYS if key.startswith(name_starts_with)
        ]

        assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_store_that_cannot_list_says_so_rather_than_listing_nothing():
    # An empty listing would stage a composite input without its files.
    with TestConfig(PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        with pytest.raises(NotImplementedError):
            object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR)


# The backend that cannot list comes first, so the hierarchical store asks it before the disk backend.
HIERARCHICAL_WITH_PITHOS_TEST_CONFIG_YAML = """
type: hierarchical
backends:
   - id: pithos
     type: pithos
     auth:
       url: http://example.org/
       token: extoken123
     container:
       name: foo
       project: cow
     extra_dirs:
     - type: temp
       path: "${temp_directory}/tmp_pithos"
     - type: job_work
       path: "${temp_directory}/working_pithos"
   - id: files1
     type: disk
     files_dir: "${temp_directory}/files1"
     extra_dirs:
     - type: temp
       path: "${temp_directory}/tmp1"
     - type: job_work
       path: "${temp_directory}/job_working_directory1"
"""


def _pithos_backend(object_store):
    (pithos,) = [backend for backend in object_store.backends.values() if backend.store_type == "pithos"]
    return pithos


def _pithos_backend_seeing_no_directories(object_store):
    # As iRODS and Rucio do for a directory that is only in the store.
    return patch.object(_pithos_backend(object_store), "_exists", return_value=False)


def _pithos_backend_holding_the_dataset(object_store):
    # iRODS and Rucio see a data object they hold, but not a directory that is only in the store.
    return patch.object(
        _pithos_backend(object_store), "_exists", side_effect=lambda obj, **kwargs: not kwargs.get("dir_only")
    )


@patch_object_stores_to_skip_initialize
def test_hierarchical_store_with_a_backend_that_cannot_list_says_so_rather_than_listing_nothing():
    with TestConfig(HIERARCHICAL_WITH_PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        with _pithos_backend_seeing_no_directories(object_store), pytest.raises(NotImplementedError):
            object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR)


@patch_object_stores_to_skip_initialize
def test_hierarchical_store_lists_the_files_a_backend_holds_beside_one_that_cannot_list():
    with TestConfig(HIERARCHICAL_WITH_PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        for name in EXTRA_FILES:
            directory.write(name, f"files1/000/{EXTRA_FILES_DIR}/{name}")

        with _pithos_backend_seeing_no_directories(object_store):
            assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == EXTRA_FILES


@patch_object_stores_to_skip_initialize
def test_hierarchical_store_lists_no_files_where_the_backend_holding_the_dataset_has_none():
    # A dataset without extra files on the disk backend, beside a backend that cannot list.
    with TestConfig(HIERARCHICAL_WITH_PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        directory.write("primary", "files1/000/dataset_1.dat")

        with _pithos_backend_seeing_no_directories(object_store):
            assert object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR) == []


@patch_object_stores_to_skip_initialize
def test_hierarchical_store_says_so_when_the_backend_holding_the_dataset_cannot_list():
    with TestConfig(HIERARCHICAL_WITH_PITHOS_TEST_CONFIG_YAML) as (directory, object_store):
        with _pithos_backend_holding_the_dataset(object_store), pytest.raises(NotImplementedError):
            object_store.list_files(MockDataset(1), extra_dir=EXTRA_FILES_DIR)


@patch_object_stores_to_skip_initialize
def test_config_parse_boto3_custom_connection():
    for config_str in [get_example("boto3_custom_connection.xml"), get_example("boto3_custom_connection.yml")]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.endpoint_url == "https://s3.example.org/"
            assert object_store.region == "the_example_region"


@patch_object_stores_to_skip_initialize
def test_config_parse_boto3_merged_transfer_options():
    for config_str in [
        get_example("boto3_merged_transfer_options.xml"),
        get_example("boto3_merged_transfer_options.yml"),
    ]:
        with TestConfig(config_str) as (directory, object_store):
            as_dict = object_store.to_dict()
            transfer_dict = as_dict["transfer"]
            assert transfer_dict["multipart_threshold"] == 13
            assert transfer_dict["max_concurrency"] == 13
            assert transfer_dict["multipart_chunksize"] == 13
            assert transfer_dict["num_download_attempts"] == 13
            assert transfer_dict["max_io_queue"] == 13
            assert transfer_dict["io_chunksize"] == 13
            assert transfer_dict["use_threads"] is False
            assert transfer_dict["max_bandwidth"] == 13

            for transfer_type in ["upload", "download"]:
                transfer_config = object_store._transfer_config(transfer_type)
                assert transfer_config.multipart_threshold == 13
                assert transfer_config.max_concurrency == 13
                assert transfer_config.multipart_chunksize == 13
                assert transfer_config.num_download_attempts == 13
                assert transfer_config.max_io_queue == 13
                assert transfer_config.io_chunksize == 13
                assert transfer_config.use_threads is False
                assert transfer_config.max_bandwidth == 13


@patch_object_stores_to_skip_initialize
def test_config_parse_boto3_separated_transfer_options():
    for config_str in [
        get_example("boto3_separated_transfer_options.xml"),
        get_example("boto3_separated_transfer_options.yml"),
    ]:
        with TestConfig(config_str) as (directory, object_store):
            transfer_config = object_store._transfer_config("upload")
            assert transfer_config.multipart_threshold == 13
            assert transfer_config.max_concurrency == 13
            assert transfer_config.multipart_chunksize == 13
            assert transfer_config.num_download_attempts == 13
            assert transfer_config.max_io_queue == 13
            assert transfer_config.io_chunksize == 13
            assert transfer_config.use_threads is False
            assert transfer_config.max_bandwidth == 13

            transfer_config = object_store._transfer_config("download")
            assert transfer_config.multipart_threshold == 14
            assert transfer_config.max_concurrency == 14
            assert transfer_config.multipart_chunksize == 14
            assert transfer_config.num_download_attempts == 14
            assert transfer_config.max_io_queue == 14
            assert transfer_config.io_chunksize == 14
            assert transfer_config.use_threads is True
            assert transfer_config.max_bandwidth == 14


CLOUD_AWS_TEST_CONFIG = get_example("cloud_aws_simple.xml")
CLOUD_AWS_TEST_CONFIG_YAML = get_example("cloud_aws_simple.yml")
CLOUD_AWS_CUSTOM_ENDPOINT = "http://127.0.0.1:9000"
CLOUD_AWS_CUSTOM_ENDPOINT_TEST_CONFIG = CLOUD_AWS_TEST_CONFIG.replace(
    "<bucket ", f'<connection endpoint_url="{CLOUD_AWS_CUSTOM_ENDPOINT}" />\n     <bucket ', 1
)
CLOUD_AWS_CUSTOM_ENDPOINT_TEST_CONFIG_YAML = CLOUD_AWS_TEST_CONFIG_YAML.replace(
    "\nbucket:\n", f"\nconnection:\n  endpoint_url: {CLOUD_AWS_CUSTOM_ENDPOINT}\n\nbucket:\n", 1
)

CLOUD_AZURE_TEST_CONFIG = get_example("cloud_azure_simple.xml")
CLOUD_AZURE_TEST_CONFIG_YAML = get_example("cloud_azure_simple.yml")

CLOUD_GOOGLE_TEST_CONFIG = get_example("cloud_gcp_simple.xml")
CLOUD_GOOGLE_TEST_CONFIG_YAML = get_example("cloud_gcp_simple.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud():
    for config_str in [
        CLOUD_AWS_TEST_CONFIG,
        CLOUD_AWS_TEST_CONFIG_YAML,
        CLOUD_AZURE_TEST_CONFIG,
        CLOUD_AZURE_TEST_CONFIG_YAML,
        CLOUD_GOOGLE_TEST_CONFIG,
        CLOUD_GOOGLE_TEST_CONFIG_YAML,
    ]:
        if "google" in config_str:
            tmpdir = mkdtemp()
            if not os.path.exists(tmpdir):
                os.makedirs(tmpdir)
            path = os.path.join(tmpdir, "gcp.config")
            open(path, "w").write("some_gcp_config")
            config_str = config_str.replace("gcp.config", path)
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.bucket_name == "unique_bucket_name_all_lowercase"
            assert object_store.use_rr is False

            cache_target = object_store.cache_target
            assert cache_target.size == 1000.0
            assert cache_target.path == "database/object_store_cache"
            assert object_store.extra_dirs["job_work"] == "database/job_working_directory_cloud"
            assert object_store.extra_dirs["temp"] == "database/tmp_cloud"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["provider", "auth", "bucket", "cache", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "cloud")

            auth_dict = as_dict["auth"]
            bucket_dict = as_dict["bucket"]
            cache_dict = as_dict["cache"]

            provider = as_dict["provider"]
            if provider == "aws":
                _assert_key_has_value(auth_dict, "access_key", "access_moo")
                _assert_key_has_value(auth_dict, "secret_key", "secret_cow")
            elif provider == "azure":
                _assert_key_has_value(auth_dict, "subscription_id", "a_sub_id")
                _assert_key_has_value(auth_dict, "client_id", "and_a_client_id")
                _assert_key_has_value(auth_dict, "secret", "and_a_secret_key")
                _assert_key_has_value(auth_dict, "tenant", "and_some_tenant_info")
            elif provider == "google":
                _assert_key_has_value(auth_dict, "credentials_file", path)

            _assert_key_has_value(bucket_dict, "name", "unique_bucket_name_all_lowercase")
            _assert_key_has_value(bucket_dict, "use_reduced_redundancy", False)

            _assert_key_has_value(cache_dict, "size", 1000.0)
            _assert_key_has_value(cache_dict, "path", "database/object_store_cache")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_aws_custom_endpoint():
    for config_str in [CLOUD_AWS_CUSTOM_ENDPOINT_TEST_CONFIG, CLOUD_AWS_CUSTOM_ENDPOINT_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (_, object_store):
            assert object_store.connection_dict["endpoint_url"] == CLOUD_AWS_CUSTOM_ENDPOINT
            assert object_store.to_dict()["connection"]["endpoint_url"] == CLOUD_AWS_CUSTOM_ENDPOINT

            with (
                patch("galaxy.objectstore.cloud.CloudProviderFactory") as provider_factory,
                patch("galaxy.objectstore.cloud.ProviderList") as providers,
            ):
                connection = object_store._get_connection(
                    object_store.provider, object_store.credentials, object_store.connection_dict
                )

            assert connection is provider_factory.return_value.create_provider.return_value
            provider_factory.return_value.create_provider.assert_called_once_with(
                providers.AWS,
                {
                    "aws_access_key": "access_moo",
                    "aws_secret_key": "secret_cow",
                    "s3_endpoint_url": CLOUD_AWS_CUSTOM_ENDPOINT,
                },
            )


CLOUD_AWS_NO_AUTH_TEST_CONFIG = get_example("cloud_aws_no_auth.xml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_noauth_for_aws():
    for config_str in [CLOUD_AWS_NO_AUTH_TEST_CONFIG]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.bucket_name == "unique_bucket_name_all_lowercase"
            assert object_store.use_rr is False

            cache_target = object_store.cache_target
            assert cache_target.size == 1000.0
            assert cache_target.path == "database/object_store_cache"
            assert object_store.extra_dirs["job_work"] == "database/job_working_directory_cloud"
            assert object_store.extra_dirs["temp"] == "database/tmp_cloud"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["provider", "auth", "bucket", "cache", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "cloud")

            auth_dict = as_dict["auth"]
            bucket_dict = as_dict["bucket"]
            cache_dict = as_dict["cache"]

            provider = as_dict["provider"]
            assert provider == "aws"
            _assert_key_has_value(auth_dict, "access_key", None)
            _assert_key_has_value(auth_dict, "secret_key", None)

            _assert_key_has_value(bucket_dict, "name", "unique_bucket_name_all_lowercase")
            _assert_key_has_value(bucket_dict, "use_reduced_redundancy", False)

            _assert_key_has_value(cache_dict, "size", 1000.0)
            _assert_key_has_value(cache_dict, "path", "database/object_store_cache")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


CLOUD_AWS_NO_CACHE_TEST_CONFIG = get_example("cloud_aws_default_cache.xml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_no_cache_for_aws():
    for config_str in [CLOUD_AWS_NO_CACHE_TEST_CONFIG]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.staging_path == directory.global_config.object_store_cache_path
            assert object_store.cache_size == -1


CLOUD_AWS_REGION_TEST_CONFIG = get_example("cloud_aws_region.xml")
CLOUD_AWS_REGION_TEST_CONFIG_YAML = get_example("cloud_aws_region.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_aws_region():
    for config_str in [CLOUD_AWS_REGION_TEST_CONFIG, CLOUD_AWS_REGION_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.credentials["region"] == "us-east-2"

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict["auth"], "region", "us-east-2")


CLOUD_GOOGLE_MISSING_CREDENTIALS_FILE_CONFIG = """<object_store type="cloud" provider="google">
    <auth />
    <bucket name="unique_bucket_name_all_lowercase" use_reduced_redundancy="False" />
    <cache path="database/object_store_cache" size="1000" />
    <extra_dir type="job_work" path="database/job_working_directory_cloud"/>
    <extra_dir type="temp" path="database/tmp_cloud"/>
</object_store>
"""


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_google_missing_credentials_file():
    # A missing credentials_file must produce the missing-configuration error,
    # not a TypeError from checking a None path on disk.
    with pytest.raises(Exception, match="credentials_file"):
        with TestConfig(CLOUD_GOOGLE_MISSING_CREDENTIALS_FILE_CONFIG):
            pass


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_is_cloud():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        assert object_store.cloud is True


CLOUD_TRANSFER_TEST_CONFIG = get_example("cloud_transfer.xml")
CLOUD_TRANSFER_TEST_CONFIG_YAML = get_example("cloud_transfer.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_transfer_options():
    for config_str in [CLOUD_TRANSFER_TEST_CONFIG, CLOUD_TRANSFER_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.transfer_dict == {
                "multipart_threshold": 5242880,
                "multipart_chunksize": 5242880,
                "max_concurrency": 2,
            }

            as_dict = object_store.to_dict()
            _assert_key_has_value(
                as_dict,
                "transfer",
                {
                    "multipart_threshold": 5242880,
                    "multipart_chunksize": 5242880,
                    "max_concurrency": 2,
                },
            )

            # Bare keys apply to both directions.
            for direction in ("upload", "download"):
                transfer_config = object_store._transfer_config(direction)
                assert transfer_config is not None
                assert transfer_config.threshold == 5242880
                assert transfer_config.part_size == 5242880
                assert transfer_config.max_concurrency == 2


CLOUD_SEPARATED_TRANSFER_TEST_CONFIG_YAML = CLOUD_TRANSFER_TEST_CONFIG_YAML.replace(
    """transfer:
  multipart_threshold: 5242880
  multipart_chunksize: 5242880
  max_concurrency: 2""",
    """transfer:
  multipart_threshold: 10485760
  upload_multipart_threshold: 20971520
  download_multipart_threshold: 31457280
  multipart_chunksize: 5242880
  download_multipart_chunksize: 1048576
  max_concurrency: 2
  upload_max_concurrency: 4""",
)


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_separated_transfer_options():
    with TestConfig(CLOUD_SEPARATED_TRANSFER_TEST_CONFIG_YAML) as (directory, object_store):
        # Direction-prefixed keys override the bare key for that direction.
        upload_config = object_store._transfer_config("upload")
        assert upload_config.threshold == 20971520
        assert upload_config.part_size == 5242880
        assert upload_config.max_concurrency == 4

        download_config = object_store._transfer_config("download")
        assert download_config.threshold == 31457280
        assert download_config.part_size == 1048576
        assert download_config.max_concurrency == 2


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_no_transfer_options():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        assert object_store.transfer_dict == {}
        # With nothing configured, transfers fall back to cloudbridge's own
        # defaults rather than passing a hollow config.
        assert object_store._transfer_config("upload") is None
        assert object_store._transfer_config("download") is None


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_transfer_chunksize_below_provider_minimum():
    config_str = CLOUD_TRANSFER_TEST_CONFIG.replace('multipart_chunksize="5242880"', 'multipart_chunksize="1048576"')
    with pytest.raises(Exception, match="multipart_chunksize"):
        with TestConfig(config_str):
            pass

    # The 5 MiB floor is an upload constraint (non-final part minimum);
    # ranged downloads have no minimum part size.
    config_str = CLOUD_TRANSFER_TEST_CONFIG.replace(
        'multipart_chunksize="5242880"', 'download_multipart_chunksize="1048576"'
    )
    with TestConfig(config_str) as (directory, object_store):
        assert object_store._transfer_config("download").part_size == 1048576

    config_str = CLOUD_TRANSFER_TEST_CONFIG.replace(
        'multipart_chunksize="5242880"', 'upload_multipart_chunksize="1048576"'
    )
    with pytest.raises(Exception, match="multipart_chunksize"):
        with TestConfig(config_str):
            pass


class _FakePagedObjectContainer:
    """A bucket.objects fake speaking cloudbridge's real paging protocol.

    list() returns one page at a time (via ClientPagedResultList, the same
    class the AWS provider uses), so code that only consumes the first page
    misses objects; cloudbridge's BasePageableObjectMixin.iter() yields all.
    """

    def __init__(self, keys, page_size=1):
        self._keys = keys
        # Duck-typed stand-in for a cloudbridge provider; only the result-limit
        # config is consulted by ClientPagedResultList.
        provider = cast(Any, SimpleNamespace(config=SimpleNamespace(default_result_limit=page_size)))

        class _Container(BasePageableObjectMixin):
            def list(self, limit=None, marker=None, prefix=None):
                matching = [key for key in keys if prefix is None or key.name.startswith(prefix)]
                return ClientPagedResultList(provider, matching, limit=limit, marker=marker)

        self._container = _Container()

    def __getattr__(self, item):
        return getattr(self._container, item)


def _cloud_object(name=None):
    """A BucketObject double that rejects calls the real interface would."""
    obj = create_autospec(BucketObject, instance=True)
    if name is not None:
        obj.id = name
        obj.name = name
    return obj


def _cloud_bucket():
    bucket = create_autospec(Bucket, instance=True)
    bucket.objects = create_autospec(BucketObjectSubService, instance=True)
    return bucket


def _fake_remote_key(name):
    return _cloud_object(name)


@patch_object_stores_to_skip_initialize
def test_cloud_store_delete_all_paginates():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        keys = [_fake_remote_key(f"files/dir/dataset_{i}.dat") for i in range(3)]
        bucket = _cloud_bucket()
        bucket.objects = _FakePagedObjectContainer(keys, page_size=1)
        object_store.bucket = bucket

        assert object_store._delete_remote_all("files/dir")
        for key in keys:
            key.delete.assert_called_once()


@patch_object_stores_to_skip_initialize
def test_cloud_store_download_directory_paginates(tmp_path):
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        keys = [_fake_remote_key(f"files/dir/part_{i}.dat") for i in range(3)]
        for key in keys:
            key.size = 0  # matches the empty files fake_download_to writes
        bucket = _cloud_bucket()
        bucket.objects = _FakePagedObjectContainer(keys, page_size=1)
        object_store.bucket = bucket

        downloaded = []

        def fake_download_to(key, destination):
            downloaded.append(key.name)
            open(destination, "wb").close()

        object_store._download_to = fake_download_to
        object_store._download_directory_into_cache("files/dir", str(tmp_path / "cache"))
        assert downloaded == [key.name for key in keys]


@patch_object_stores_to_skip_initialize
def test_cloud_store_download_passes_transfer_config():
    with TestConfig(CLOUD_TRANSFER_TEST_CONFIG) as (directory, object_store):
        key = _cloud_object()
        object_store._download_to(key, "/tmp/dataset_1.dat")
        assert key.download_to_file.call_count == 1
        assert key.download_to_file.call_args.args == ("/tmp/dataset_1.dat",)
        transfer_config = key.download_to_file.call_args.kwargs["config"]
        assert transfer_config.threshold == 5242880
        assert transfer_config.part_size == 5242880
        assert transfer_config.max_concurrency == 2

    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        key = _cloud_object()
        object_store._download_to(key, "/tmp/dataset_1.dat")
        assert key.download_to_file.call_args.kwargs["config"] is None


@patch_object_stores_to_skip_initialize
def test_cloud_store_push_file_single_remote_lookup():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        existing = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = existing
        object_store.bucket = bucket
        assert object_store._push_file_to_path("files/dataset_1.dat", "/tmp/dataset_1.dat")
        bucket.objects.get.assert_called_once_with("files/dataset_1.dat")
        bucket.objects.create.assert_not_called()
        assert existing.upload_from_file.call_count == 1
        assert existing.upload_from_file.call_args.args == ("/tmp/dataset_1.dat",)

        created = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = None
        bucket.objects.create.return_value = created
        object_store.bucket = bucket
        assert object_store._push_file_to_path("files/dataset_2.dat", "/tmp/dataset_2.dat")
        bucket.objects.get.assert_called_once_with("files/dataset_2.dat")
        bucket.objects.create.assert_called_once_with("files/dataset_2.dat")
        assert created.upload_from_file.call_count == 1
        assert created.upload_from_file.call_args.args == ("/tmp/dataset_2.dat",)


@patch_object_stores_to_skip_initialize
def test_cloud_store_push_string_single_remote_lookup():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        existing = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = existing
        object_store.bucket = bucket
        assert object_store._push_string_to_path("files/dataset_1.dat", "some content")
        bucket.objects.get.assert_called_once_with("files/dataset_1.dat")
        bucket.objects.create.assert_not_called()
        assert existing.upload.call_count == 1
        assert existing.upload.call_args.args == ("some content",)

        created = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = None
        bucket.objects.create.return_value = created
        object_store.bucket = bucket
        assert object_store._push_string_to_path("files/dataset_2.dat", "other content")
        bucket.objects.get.assert_called_once_with("files/dataset_2.dat")
        bucket.objects.create.assert_called_once_with("files/dataset_2.dat")
        assert created.upload.call_count == 1
        assert created.upload.call_args.args == ("other content",)


CLOUD_AWS_CUSTOM_CONNECTION_CONFIG = get_example("cloud_aws_custom_connection.xml")
CLOUD_AWS_CUSTOM_CONNECTION_CONFIG_YAML = get_example("cloud_aws_custom_connection.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_aws_custom_connection():
    for config_str in [CLOUD_AWS_CUSTOM_CONNECTION_CONFIG, CLOUD_AWS_CUSTOM_CONNECTION_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.credentials["session_token"] == "session_token_moo"
            assert object_store.credentials["region"] == "us-east-2"
            assert object_store.connection_dict == {
                "endpoint_url": "https://s3.example.org/",
                "validate_certs": False,
                "signature_version": "s3v4",
            }

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict["auth"], "session_token", "session_token_moo")
            _assert_key_has_value(as_dict["connection"], "endpoint_url", "https://s3.example.org/")
            _assert_key_has_value(as_dict["connection"], "validate_certs", False)
            _assert_key_has_value(as_dict["connection"], "signature_version", "s3v4")


@patch_object_stores_to_skip_initialize
def test_cloud_connection_aws_maps_full_options():
    with TestConfig(CLOUD_AWS_CUSTOM_CONNECTION_CONFIG_YAML) as (directory, object_store):
        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config == {
            "aws_access_key": "access_moo",
            "aws_secret_key": "secret_cow",
            "aws_session_token": "session_token_moo",
            "aws_region_name": "us-east-2",
            "s3_endpoint_url": "https://s3.example.org/",
            "s3_validate_certs": False,
            "s3_signature_version": "s3v4",
        }


CLOUD_AZURE_FULL_CONFIG = get_example("cloud_azure_full.xml")
CLOUD_AZURE_FULL_CONFIG_YAML = get_example("cloud_azure_full.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_azure_full():
    for config_str in [CLOUD_AZURE_FULL_CONFIG, CLOUD_AZURE_FULL_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.credentials["storage_account"] == "galaxystorage"
            assert object_store.credentials["resource_group"] == "galaxy_rg"
            assert object_store.credentials["region"] == "eastus2"

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict["auth"], "storage_account", "galaxystorage")
            _assert_key_has_value(as_dict["auth"], "resource_group", "galaxy_rg")


@patch_object_stores_to_skip_initialize
def test_cloud_connection_azure_maps_full_options():
    with TestConfig(CLOUD_AZURE_FULL_CONFIG_YAML) as (directory, object_store):
        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config == {
            "azure_subscription_id": "a_sub_id",
            "azure_client_id": "and_a_client_id",
            "azure_secret": "and_a_secret_key",
            "azure_tenant": "and_some_tenant_info",
            "azure_storage_account": "galaxystorage",
            "azure_resource_group": "galaxy_rg",
            "azure_region_name": "eastus2",
        }


CLOUD_AZURE_ACCESS_TOKEN_ONLY_CONFIG = """<object_store type="cloud" provider="azure">
    <auth access_token="a_token" storage_account="galaxystorage" resource_group="galaxy_rg" />
    <bucket name="unique_container_name" use_reduced_redundancy="False" />
    <cache path="database/object_store_cache" size="1000" />
    <extra_dir type="job_work" path="database/job_working_directory_cloud"/>
    <extra_dir type="temp" path="database/tmp_cloud"/>
</object_store>
"""


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_azure_access_token_only():
    # With an access token the service-principal quartet is optional.
    with TestConfig(CLOUD_AZURE_ACCESS_TOKEN_ONLY_CONFIG) as (directory, object_store):
        assert object_store.credentials["access_token"] == "a_token"
        assert "subscription_id" not in object_store.credentials

        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config == {
            "azure_access_token": "a_token",
            "azure_storage_account": "galaxystorage",
            "azure_resource_group": "galaxy_rg",
        }


CLOUD_GCP_INLINE_CREDS_CONFIG_YAML = get_example("cloud_gcp_inline_creds.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_gcp_inline_credentials():
    with TestConfig(CLOUD_GCP_INLINE_CREDS_CONFIG_YAML) as (directory, object_store):
        assert object_store.credentials["credentials_dict"]["project_id"] == "my_project"

        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config["gcp_service_creds_dict"]["project_id"] == "my_project"
        assert provider_config["gcp_region_name"] == "us-central1"
        assert "gcp_service_creds_file" not in provider_config


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_gcp_requires_exactly_one_credential_source():
    no_creds = CLOUD_GCP_INLINE_CREDS_CONFIG_YAML.replace("credentials_dict:", "ignored_dict:")
    with pytest.raises(Exception, match="exactly one"):
        with TestConfig(no_creds):
            pass

    both_creds = CLOUD_GCP_INLINE_CREDS_CONFIG_YAML.replace(
        "  credentials_dict:", "  credentials_file: gcp.config\n  credentials_dict:"
    )
    with pytest.raises(Exception, match="exactly one"):
        with TestConfig(both_creds):
            pass


CLOUD_GOOGLE_XML_DICT_CONFIG = """<object_store type="cloud" provider="google">
    <auth credentials_dict="not-a-dict" />
    <bucket name="unique_bucket_name_all_lowercase" use_reduced_redundancy="False" />
    <cache path="database/object_store_cache" size="1000" />
    <extra_dir type="job_work" path="database/job_working_directory_cloud"/>
    <extra_dir type="temp" path="database/tmp_cloud"/>
</object_store>
"""


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_google_ignores_credentials_dict_from_xml():
    # An XML attribute is a string, and the provider needs a mapping, so the
    # option is YAML-only and the store must report the credentials as missing.
    with pytest.raises(Exception, match="exactly one"):
        with TestConfig(CLOUD_GOOGLE_XML_DICT_CONFIG):
            pass


CLOUD_OPENSTACK_HALF_APP_CREDENTIAL_CONFIG = """<object_store type="cloud" provider="openstack">
    <auth auth_url="https://keystone.example.org:5000/v3" application_credential_id="an_app_cred_id" />
    <bucket name="unique_container_name" use_reduced_redundancy="False" />
    <cache path="database/object_store_cache" size="1000" />
    <extra_dir type="job_work" path="database/job_working_directory_cloud"/>
    <extra_dir type="temp" path="database/tmp_cloud"/>
</object_store>
"""


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_openstack_rejects_half_an_application_credential():
    with pytest.raises(Exception, match="application_credential_secret"):
        with TestConfig(CLOUD_OPENSTACK_HALF_APP_CREDENTIAL_CONFIG):
            pass


CLOUD_OPENSTACK_TEST_CONFIG = get_example("cloud_openstack_simple.xml")
CLOUD_OPENSTACK_TEST_CONFIG_YAML = get_example("cloud_openstack_simple.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_openstack():
    for config_str in [CLOUD_OPENSTACK_TEST_CONFIG, CLOUD_OPENSTACK_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.provider == "openstack"
            assert object_store.credentials["username"] == "os_user"
            assert object_store.credentials["password"] == "os_pass"
            assert object_store.credentials["project_name"] == "os_project"
            assert object_store.credentials["auth_url"] == "https://keystone.example.org:5000/v3"
            assert object_store.credentials["region"] == "RegionOne"

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict, "provider", "openstack")
            _assert_key_has_value(as_dict["auth"], "auth_url", "https://keystone.example.org:5000/v3")
            _assert_key_has_value(as_dict["bucket"], "name", "unique_container_name")


@patch_object_stores_to_skip_initialize
def test_cloud_connection_openstack_maps_options():
    with TestConfig(CLOUD_OPENSTACK_TEST_CONFIG_YAML) as (directory, object_store):
        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config == {
            "os_username": "os_user",
            "os_password": "os_pass",
            "os_project_name": "os_project",
            "os_auth_url": "https://keystone.example.org:5000/v3",
            "os_region_name": "RegionOne",
            "os_user_domain_name": "Default",
            "os_project_domain_name": "Default",
        }


CLOUD_OPENSTACK_APP_CREDENTIAL_CONFIG = """<object_store type="cloud" provider="openstack">
    <auth auth_url="https://keystone.example.org:5000/v3" application_credential_id="an_app_cred_id" application_credential_secret="an_app_cred_secret" />
    <bucket name="unique_container_name" use_reduced_redundancy="False" />
    <cache path="database/object_store_cache" size="1000" />
    <extra_dir type="job_work" path="database/job_working_directory_cloud"/>
    <extra_dir type="temp" path="database/tmp_cloud"/>
</object_store>
"""


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_openstack_app_credentials():
    # With an application credential, username/password/project_name are optional.
    with TestConfig(CLOUD_OPENSTACK_APP_CREDENTIAL_CONFIG) as (directory, object_store):
        assert object_store.credentials["application_credential_id"] == "an_app_cred_id"
        assert "username" not in object_store.credentials

        with patch("galaxy.objectstore.cloud.CloudProviderFactory") as factory_class:
            object_store._get_connection(object_store.provider, object_store.credentials, object_store.connection_dict)
        _, provider_config = factory_class.return_value.create_provider.call_args.args
        assert provider_config == {
            "os_auth_url": "https://keystone.example.org:5000/v3",
            "os_application_credential_id": "an_app_cred_id",
            "os_application_credential_secret": "an_app_cred_secret",
        }


CLOUD_DIRECT_DOWNLOAD_CONFIG = get_example("cloud_direct_download.xml")
CLOUD_DIRECT_DOWNLOAD_CONFIG_YAML = get_example("cloud_direct_download.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_direct_download():
    for config_str in [CLOUD_DIRECT_DOWNLOAD_CONFIG, CLOUD_DIRECT_DOWNLOAD_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.enable_direct_download is True

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict, "enable_direct_download", True)

            model = object_store.to_model("the_object_store_id")
            assert model.enable_direct_download is True


CLOUD_DIRECT_UPLOAD_CONFIG_YAML = get_example("cloud_direct_upload.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_cloud_direct_upload():
    for config_str in [get_example("cloud_direct_upload.xml"), CLOUD_DIRECT_UPLOAD_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.enable_direct_upload is True
            assert object_store.direct_upload_expires_in == 3600

            as_dict = object_store.to_dict()
            _assert_key_has_value(as_dict, "enable_direct_upload", True)
            _assert_key_has_value(as_dict, "direct_upload_expires_in", 3600)


class _CloudUpload:
    """A cloudbridge multipart upload: signs each part's PUT, lists the parts the provider holds, and completes
    from reported parts, refusing one the provider doesn't hold at the size it was reported at."""

    def __init__(self, held_sizes=None, headers=None, listing_lags=False):
        self.id = "upload-1"
        self.held_sizes = held_sizes or {}
        self.headers = headers or {}
        # Swift's container listing can omit a segment uploaded moments earlier.
        self.listing_lags = listing_lags
        self.completed = None
        self.complete_error = None

    def generate_part_url(self, part_number, expires_in, size=None):
        url = f"https://bucket.example/part-{part_number}?expires={expires_in}&size={size}"
        return BasePresignedRequest("PUT", url, headers=self.headers)

    def list_parts(self):
        if self.listing_lags:
            return []
        return [SimpleNamespace(part_number=n, size=size) for n, size in sorted(self.held_sizes.items())]

    def reported_part(self, part_number, etag, size=None):
        return (part_number, etag, size)

    def complete(self, parts):
        if self.complete_error:
            raise self.complete_error
        for part_number, _, size in parts:
            if part_number not in self.held_sizes or size not in (None, self.held_sizes[part_number]):
                raise InvalidPartException(f"part {part_number} isn't held as reported")
        self.completed = parts


def _cloud_store_with_upload(object_store, upload):
    object_store.bucket = MagicMock()
    object_store.bucket.objects.create_multipart_upload.return_value = upload
    object_store.bucket.objects.get_multipart_upload.return_value = upload
    return object_store.bucket


@patch_object_stores_to_skip_initialize
def test_cloud_upload_target_passes_on_each_parts_signed_request():
    # GCS signs a header binding the part's size, which the uploader must send.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        upload = _CloudUpload(headers={"x-goog-content-length-range": "1024,1024"})
        bucket = _cloud_store_with_upload(object_store, upload)
        dataset = MockDataset(1)

        target = object_store.get_upload_target(dataset, size=1024)

        bucket.objects.create_multipart_upload.assert_called_once_with(object_store._construct_path(dataset))
        assert target == MultipartUploadTarget(
            upload_id="upload-1",
            parts=[
                {
                    "part_number": 1,
                    "url": "https://bucket.example/part-1?expires=3600&size=1024",
                    "offset": 0,
                    "size": 1024,
                    "headers": {"x-goog-content-length-range": "1024,1024"},
                }
            ],
            # cloudbridge's default, as for the store's own uploads.
            max_concurrency=5,
        )


@patch_object_stores_to_skip_initialize
def test_cloud_upload_target_lets_the_uploader_put_as_many_parts_at_once_as_the_store_uploads():
    config = CLOUD_DIRECT_UPLOAD_CONFIG_YAML + """
transfer:
  upload_max_concurrency: 3
"""
    with TestConfig(config) as (directory, object_store):
        _cloud_store_with_upload(object_store, _CloudUpload())

        target = object_store.get_upload_target(MockDataset(1), size=120 * MiB)

        assert isinstance(target, MultipartUploadTarget)
        assert target.max_concurrency == 3


@pytest.mark.parametrize("installed", ["4.4.2", "4.5.0"])
@patch_object_stores_to_skip_initialize
def test_cloud_store_refuses_to_start_with_too_old_a_cloudbridge(installed):
    # 4.4 can't import what the store needs, and 4.5 can't check a part's size when completing an upload.
    real_version = importlib.metadata.version
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        with patch(
            "importlib.metadata.version", lambda name: installed if name == "cloudbridge" else real_version(name)
        ):
            with pytest.raises(Exception, match=f"CloudBridge 4.6.1 or newer, {installed} is installed"):
                Cloud._initialize(object_store)


@patch_object_stores_to_skip_initialize
def test_cloud_upload_target_takes_cloudbridges_settings_where_the_store_sets_none():
    # As cloudbridge uploads itself, after its CB_MULTIPART_PART_SIZE and CB_MULTIPART_MAX_CONCURRENCY variables.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        _cloud_store_with_upload(object_store, _CloudUpload())
        with patch.multiple(BaseBucketObject, CB_MULTIPART_PART_SIZE=8 * MiB, CB_MULTIPART_MAX_CONCURRENCY=3):
            target = object_store.get_upload_target(MockDataset(1), size=20 * MiB)

        assert isinstance(target, MultipartUploadTarget)
        assert target.max_concurrency == 3
        assert [part["size"] for part in target.parts] == [8 * MiB, 8 * MiB, 4 * MiB]


@patch_object_stores_to_skip_initialize
def test_cloud_upload_parts_stay_within_every_providers_limits():
    # Swift holds 1,000 segments in a large object by default, and Azure 4,000 MiB in a block.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        _cloud_store_with_upload(object_store, _CloudUpload())
        size = 100 * GiB + 1

        target = object_store.get_upload_target(MockDataset(1), size=size)

        assert isinstance(target, MultipartUploadTarget)
        assert len(target.parts) <= 1000
        assert max(part["size"] for part in target.parts) <= 4000 * MiB
        _assert_parts_tile(target.parts, size)
        assert object_store.get_upload_target(MockDataset(2), size=1000 * 4000 * MiB + 1) is None


@patch_object_stores_to_skip_initialize
def test_cloud_store_issues_no_upload_target_for_an_empty_object():
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        bucket = _cloud_store_with_upload(object_store, _CloudUpload())

        assert object_store.get_upload_target(MockDataset(1), size=0) is None
        bucket.objects.create_multipart_upload.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_cloud_complete_upload_completes_from_the_reported_parts():
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        # Two parts: one of the default 50 MiB, and the last 2 bytes.
        upload = _CloudUpload(held_sizes={1: 50 * MiB, 2: 2})
        bucket = _cloud_store_with_upload(object_store, upload)
        dataset = MockDataset(1)

        # Azure answers a block's upload without an ETag.
        object_store.complete_upload(
            dataset,
            "upload-1",
            [{"part_number": 2, "etag": None, "size": 2}, {"part_number": 1, "etag": '"a"', "size": 50 * MiB}],
        )

        bucket.objects.get_multipart_upload.assert_called_once_with(object_store._construct_path(dataset), "upload-1")
        # Each part is reported at the size Galaxy signed it for.
        assert upload.completed == [(1, '"a"', 50 * MiB), (2, None, 2)]


@patch_object_stores_to_skip_initialize
def test_cloud_complete_upload_does_not_depend_on_the_providers_listing():
    # Swift lists a segment only once its container listing catches up, which can be after the upload returned.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        upload = _CloudUpload(held_sizes={1: 10}, listing_lags=True)
        _cloud_store_with_upload(object_store, upload)

        object_store.complete_upload(MockDataset(1), "upload-1", [{"part_number": 1, "etag": '"a"', "size": 10}])

        assert upload.completed == [(1, '"a"', 10)]


@patch_object_stores_to_skip_initialize
def test_cloud_complete_upload_refuses_parts_of_another_size_than_galaxy_signed():
    # Azure and Swift part URLs can't bind a size, so the store checks each part's when completing.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        upload = _CloudUpload(held_sizes={1: 50 * MiB, 2: 2000})
        _cloud_store_with_upload(object_store, upload)

        with pytest.raises(RequestParameterInvalidException):
            object_store.complete_upload(
                MockDataset(1),
                "upload-1",
                [{"part_number": 1, "etag": '"a"', "size": 50 * MiB}, {"part_number": 2, "etag": '"b"', "size": 2}],
            )
        assert upload.completed is None


@patch_object_stores_to_skip_initialize
def test_cloud_upload_completes_at_the_part_size_it_was_issued_with():
    # The part size may be reconfigured while an upload is in flight.
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        upload = _CloudUpload(held_sizes={1: 50 * MiB, 2: 10 * MiB})
        _cloud_store_with_upload(object_store, upload)
        target = object_store.get_upload_target(MockDataset(1), size=60 * MiB)
        assert isinstance(target, MultipartUploadTarget)

        object_store.transfer_dict["upload_multipart_chunksize"] = 64 * MiB
        object_store.complete_upload(
            MockDataset(1),
            "upload-1",
            [{"part_number": part["part_number"], "etag": None, "size": part["size"]} for part in target.parts],
        )

        assert upload.completed == [(1, None, 50 * MiB), (2, None, 10 * MiB)]


@patch_object_stores_to_skip_initialize
def test_cloud_complete_upload_refuses_parts_the_provider_does_not_hold_as_reported():
    with TestConfig(CLOUD_DIRECT_UPLOAD_CONFIG_YAML) as (directory, object_store):
        upload = _CloudUpload(held_sizes={1: 10})
        upload.complete_error = InvalidPartException("replaced since its upload")
        _cloud_store_with_upload(object_store, upload)

        with pytest.raises(RequestParameterInvalidException):
            object_store.complete_upload(MockDataset(1), "upload-1", [{"part_number": 1, "etag": '"a"', "size": 10}])


@patch_object_stores_to_skip_initialize
def test_cloud_get_direct_download_url_forwards_response_headers():
    with TestConfig(CLOUD_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        key = _cloud_object()
        key.generate_url.return_value = "https://cloud.example.org/signed"
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = key
        object_store.bucket = bucket
        with patch.object(object_store, "_exists", return_value=True):
            url = object_store.get_direct_download_url(
                MockDataset(1),
                content_disposition='attachment; filename="Galaxy1-[data].txt"',
                content_type="application/octet-stream",
            )
        assert url == "https://cloud.example.org/signed"
        key.generate_url.assert_called_once_with(
            expires_in=3600,
            content_disposition='attachment; filename="Galaxy1-[data].txt"',
            content_type="application/octet-stream",
        )


@patch_object_stores_to_skip_initialize
def test_cloud_get_direct_download_url_configured_lifetime():
    config_str = CLOUD_DIRECT_DOWNLOAD_CONFIG.replace(
        'enable_direct_download="true"', 'enable_direct_download="true" direct_download_expires_in="600"'
    )
    with TestConfig(config_str) as (directory, object_store):
        key = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = key
        object_store.bucket = bucket
        with patch.object(object_store, "_exists", return_value=True):
            object_store.get_direct_download_url(MockDataset(1))
        assert key.generate_url.call_args.kwargs["expires_in"] == 600


@patch_object_stores_to_skip_initialize
def test_cloud_get_direct_download_url_lasts_as_long_as_asked():
    with TestConfig(CLOUD_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        key = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = key
        object_store.bucket = bucket
        with patch.object(object_store, "_exists", return_value=True):
            object_store.get_direct_download_url(MockDataset(1), expires_in=PRESIGN_LIFETIME)
        assert key.generate_url.call_args.kwargs["expires_in"] == PRESIGN_LIFETIME


@patch_object_stores_to_skip_initialize
def test_cloud_object_url_lasts_as_long_as_the_store_direct_downloads():
    with TestConfig(CLOUD_DIRECT_DOWNLOAD_CONFIG_YAML) as (directory, object_store):
        key = _cloud_object()
        key.generate_url.return_value = "https://cloud.example.org/signed"
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = key
        object_store.bucket = bucket
        with patch.object(object_store, "_exists", return_value=True):
            assert object_store.get_object_url(MockDataset(1)) == "https://cloud.example.org/signed"
        assert key.generate_url.call_args.kwargs["expires_in"] == 3600


@patch_object_stores_to_skip_initialize
def test_cloud_get_direct_download_url_returns_none_when_disabled():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        key = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = key
        object_store.bucket = bucket
        with patch.object(object_store, "_exists", return_value=True):
            url = object_store.get_direct_download_url(MockDataset(1))
        assert url is None
        key.generate_url.assert_not_called()


@patch_object_stores_to_skip_initialize
def test_cloud_store_uploads_pass_transfer_config():
    with TestConfig(CLOUD_TRANSFER_TEST_CONFIG) as (directory, object_store):
        obj = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = obj
        object_store.bucket = bucket

        assert object_store._push_file_to_path("files/dataset_1.dat", "/tmp/dataset_1.dat")
        upload_config = obj.upload_from_file.call_args.kwargs["config"]
        assert upload_config.threshold == 5242880
        assert upload_config.part_size == 5242880
        assert upload_config.max_concurrency == 2

        assert object_store._push_string_to_path("files/dataset_1.dat", "some content")
        upload_config = obj.upload.call_args.kwargs["config"]
        assert upload_config.threshold == 5242880
        assert upload_config.part_size == 5242880
        assert upload_config.max_concurrency == 2


@patch_object_stores_to_skip_initialize
def test_cloud_store_uploads_pass_no_config_when_unconfigured():
    with TestConfig(CLOUD_AWS_TEST_CONFIG) as (directory, object_store):
        obj = _cloud_object()
        bucket = _cloud_bucket()
        bucket.objects.get.return_value = obj
        object_store.bucket = bucket

        assert object_store._push_file_to_path("files/dataset_1.dat", "/tmp/dataset_1.dat")
        assert obj.upload_from_file.call_args.kwargs["config"] is None

        assert object_store._push_string_to_path("files/dataset_1.dat", "some content")
        assert obj.upload.call_args.kwargs["config"] is None


AZURE_BLOB_TEST_CONFIG = get_example("azure_simple.xml")
AZURE_BLOB_TEST_CONFIG_YAML = get_example("azure_simple.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_azure():
    for config_str in [AZURE_BLOB_TEST_CONFIG, AZURE_BLOB_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.account_name == "azureact"
            assert object_store.account_key == "password123"

            assert object_store.container_name == "unique_container_name"

            cache_target = object_store.cache_target
            assert cache_target.size == 100
            assert cache_target.path == "database/object_store_cache"
            assert object_store.extra_dirs["job_work"] == "database/job_working_directory_azure"
            assert object_store.extra_dirs["temp"] == "database/tmp_azure"

            as_dict = object_store.to_dict()
            _assert_has_keys(as_dict, ["auth", "container", "cache", "extra_dirs", "type"])

            _assert_key_has_value(as_dict, "type", "azure_blob")

            auth_dict = as_dict["auth"]
            container_dict = as_dict["container"]
            cache_dict = as_dict["cache"]

            _assert_key_has_value(auth_dict, "account_name", "azureact")
            _assert_key_has_value(auth_dict, "account_key", "password123")

            _assert_key_has_value(container_dict, "name", "unique_container_name")

            _assert_key_has_value(cache_dict, "size", 100)
            _assert_key_has_value(cache_dict, "path", "database/object_store_cache")

            extra_dirs = as_dict["extra_dirs"]
            assert len(extra_dirs) == 2


@patch_object_stores_to_skip_initialize
def test_config_parse_azure_transfer():
    for config_str in [get_example("azure_transfer.xml"), get_example("azure_transfer.yml")]:
        with TestConfig(config_str) as (directory, object_store):
            as_dict = object_store.to_dict()["transfer"]
            assert as_dict["download_max_concurrency"] == 1
            assert as_dict["upload_max_concurrency"] == 2
            assert as_dict["max_single_put_size"] == 10
            assert as_dict["max_single_get_size"] == 20
            assert as_dict["max_block_size"] == 3


def test_cache_monitor_thread(tmp_path):
    cache_dir = tmp_path
    path = cache_dir / "a_file_0"
    path.write_text("this is an example file")

    cache_target = CacheTarget(cache_dir, 1, 0.000000001)
    monitor = InProcessCacheMonitor([cache_target], 30, 0)

    path_cleaned = False
    for _ in range(100):
        time.sleep(0.1)
        path_cleaned = not path.exists()
        if path_cleaned:
            break
    monitor.shutdown()
    assert path_cleaned

    # just verify things cleaned up okay also
    assert not monitor.cache_monitor_thread.is_alive()
    assert monitor.stop_cache_monitor_event.is_set()


def test_check_cache_sanity(tmp_path):
    # sanity check the caching code - create a 1 gig cache with a single file.
    # when the cache is allowed to be 20% full the file will exist but when the
    # cache is only allowed to be a very small fraction full headed toward zero
    # the file will be deleted
    cache_dir = tmp_path
    path = cache_dir / "a_file_0"
    path.write_text("this is an example file")
    big_cache_target = CacheTarget(cache_dir, 1, 0.2)
    check_cache(big_cache_target)
    assert path.exists()
    small_cache_target = CacheTarget(cache_dir, 1, 0.000000001)
    check_cache(small_cache_target)
    assert not path.exists()


def test_check_cache_treats_non_positive_size_as_unbounded(tmp_path):
    # A non-positive cache size means "unbounded" everywhere else in this module
    # (see CacheTarget.fits_in_cache), so the monitor must not treat it as a
    # zero-byte budget and reap the whole directory.
    cache_dir = tmp_path
    path = cache_dir / "a_file_0"
    path.write_text("this is an example file")

    check_cache(CacheTarget(cache_dir, -1, 0.2))
    assert path.exists()

    check_cache(CacheTarget(cache_dir, 0, 0.2))
    assert path.exists()


def test_fits_in_cache_check(tmp_path):
    cache_dir = tmp_path
    big_cache_target = CacheTarget(cache_dir, 1, 0.2)
    assert not big_cache_target.fits_in_cache(int(1024 * 1024 * 1024 * 0.3))
    assert big_cache_target.fits_in_cache(int(1024 * 1024 * 1024 * 0.1))

    noop_cache_target = CacheTarget(cache_dir, -1, 0.2)
    assert noop_cache_target.fits_in_cache(1024 * 1024 * 1024 * 100)


AZURE_BLOB_NO_CACHE_TEST_CONFIG = get_example("azure_default_cache.xml")
AZURE_BLOB_NO_CACHE_TEST_CONFIG_YAML = get_example("azure_default_cache.yml")


@patch_object_stores_to_skip_initialize
def test_config_parse_azure_no_cache():
    for config_str in [AZURE_BLOB_NO_CACHE_TEST_CONFIG, AZURE_BLOB_NO_CACHE_TEST_CONFIG_YAML]:
        with TestConfig(config_str) as (directory, object_store):
            assert object_store.cache_size == -1
            assert object_store.staging_path == directory.global_config.object_store_cache_path


def verify_caching_object_store_functionality(tmp_path, object_store, check_get_url=True):
    # Test no dataset with id 1 exists.
    absent_dataset = MockDataset(1)
    assert not object_store.exists(absent_dataset)

    # Write empty dataset 2 in second backend, ensure it is empty and
    # exists.
    empty_dataset = MockDataset(2)
    object_store.create(empty_dataset)
    assert object_store.exists(empty_dataset)
    assert object_store.empty(empty_dataset)

    # Write non-empty dataset in backend 1, test it is not emtpy & exists.
    # with cache...
    hello_world_dataset = MockDataset(3)
    hello_path = tmp_path / "hello.txt"
    hello_path.write_text("Hello World!")
    object_store.update_from_file(hello_world_dataset, file_name=hello_path, create=True)
    assert object_store.exists(hello_world_dataset)
    assert not object_store.empty(hello_world_dataset)

    # Test get_data
    data = object_store.get_data(hello_world_dataset)
    assert data == "Hello World!"

    data = object_store.get_data(hello_world_dataset, start=1, count=6)
    assert data == "ello W"
    path = object_store.get_filename(hello_world_dataset)
    assert open(path).read() == "Hello World!"

    # Test get_data_head reads the stored data, even over a stale (empty) cached copy
    assert object_store.get_data_head(hello_world_dataset, 5) == b"Hello"
    assert object_store.get_data_head(hello_world_dataset, 100) == b"Hello World!"
    assert object_store.get_data_head(empty_dataset, 5) == b""
    with pytest.raises(ObjectNotFound):
        object_store.get_data_head(absent_dataset, 5)
    _write_cached(object_store, hello_world_dataset, b"")
    assert object_store.get_data_head(hello_world_dataset, 5) == b"Hello"

    # Write non-empty dataset in backend 1, test it is not emtpy & exists.
    # without cache...
    hello_world_dataset_2 = MockDataset(10)
    object_store.update_from_file(hello_world_dataset_2, file_name=hello_path, create=True)
    reset_cache(object_store.cache_target)
    assert object_store.exists(hello_world_dataset_2)
    reset_cache(object_store.cache_target)
    assert not object_store.empty(hello_world_dataset_2)
    reset_cache(object_store.cache_target)

    data = object_store.get_data(hello_world_dataset_2)
    assert data == "Hello World!"
    reset_cache(object_store.cache_target)
    data = object_store.get_data(hello_world_dataset_2, start=1, count=6)
    assert data == "ello W"
    reset_cache(object_store.cache_target)
    path = object_store.get_filename(hello_world_dataset_2)
    assert open(path).read() == "Hello World!"

    # Test Size

    # Test absent and empty datasets yield size of 0.
    assert object_store.size(absent_dataset) == 0
    assert object_store.size(empty_dataset) == 0
    # Elsewise
    assert object_store.size(hello_world_dataset) == 12

    # Test percent used (to some degree)
    percent_store_used = object_store.get_store_usage_percent()
    assert percent_store_used >= 0.0
    assert percent_store_used < 100.0

    # Test delete
    to_delete_dataset = MockDataset(5)
    object_store.create(to_delete_dataset)
    assert object_store.exists(to_delete_dataset)
    assert object_store.delete(to_delete_dataset)
    assert not object_store.exists(to_delete_dataset)

    # Test delete no cache
    to_delete_dataset = MockDataset(5)
    object_store.create(to_delete_dataset)
    assert object_store.exists(to_delete_dataset)
    reset_cache(object_store.cache_target)
    assert object_store.delete(to_delete_dataset)
    reset_cache(object_store.cache_target)
    assert not object_store.exists(to_delete_dataset)

    big_file_dataset = MockDataset(6)
    size = 1024
    path = tmp_path / "big_file.bytes"
    with path.open("wb") as f:
        f.write(os.urandom(size))
    object_store.update_from_file(big_file_dataset, file_name=path, create=True)
    assert object_store.exists(big_file_dataset)
    assert object_store.size(big_file_dataset) == size

    extra_files_dataset = MockDataset(7)
    object_store.create(extra_files_dataset)
    extra = tmp_path / "extra"
    extra.mkdir()
    extra_file = extra / "new_value.txt"
    extra_file.write_text("My new value")

    persist_extra_files_for_dataset(
        object_store,
        extra,
        extra_files_dataset,  # type: ignore[arg-type,unused-ignore]
        extra_files_dataset._extra_files_rel_path,
    )

    # The following checks used to exhibit different behavior depending
    # on how the cache was cleaned - removing the whole directory vs
    # just cleaning up files the way Galaxy's internal caching works with
    # reset_cache. So we test both here.

    # hard reset
    shutil.rmtree(object_store.cache_target.path)
    os.makedirs(object_store.cache_target.path)

    extra_path = _extra_file_path(object_store, extra_files_dataset)
    assert os.path.exists(extra_path)
    expected_extra_file = os.path.join(extra_path, "new_value.txt")
    assert os.path.exists(expected_extra_file)
    assert open(expected_extra_file).read() == "My new value"

    # Redo the above test with Galaxy's reset_cache which leaves empty directories
    # around.
    reset_cache(object_store.cache_target)
    extra_path = _extra_file_path(object_store, extra_files_dataset)
    assert os.path.exists(extra_path)
    expected_extra_file = os.path.join(extra_path, "new_value.txt")
    assert os.path.exists(expected_extra_file)
    assert open(expected_extra_file).read() == "My new value"

    # Test get_object_url returns a read-only URL
    url = object_store.get_object_url(hello_world_dataset)
    if check_get_url:
        response = get(url)
        response.raise_for_status()
        assert response.text == "Hello World!"


def verify_big_file_storage_roundtrip(tmp_path, object_store, size_bytes):
    big_file_dataset = MockDataset(11)
    path = tmp_path / "big_file_roundtrip.bytes"
    content = os.urandom(size_bytes)
    with path.open("wb") as f:
        f.write(content)
    expected_sha256 = hashlib.sha256(content).hexdigest()

    object_store.update_from_file(big_file_dataset, file_name=path, create=True)
    reset_cache(object_store.cache_target)
    assert object_store.exists(big_file_dataset)
    reset_cache(object_store.cache_target)
    assert object_store.size(big_file_dataset) == size_bytes

    reset_cache(object_store.cache_target)
    stored_path = object_store.get_filename(big_file_dataset)
    with open(stored_path, "rb") as f:
        stored_sha256 = hashlib.sha256(f.read()).hexdigest()
    assert stored_sha256 == expected_sha256


def _extra_file_path(object_store, dataset):
    # invoke the magic calls the model layer would invoke here...
    if object_store.exists(dataset, dir_only=True, extra_dir=dataset._extra_files_rel_path):
        return object_store.get_filename(dataset, dir_only=True, extra_dir=dataset._extra_files_rel_path)
    return object_store.construct_path(dataset, dir_only=True, extra_dir=dataset._extra_files_rel_path, in_cache=True)


def verify_object_store_functionality(tmp_path, object_store, check_get_url=True):
    # Test no dataset with id 1 exists.
    absent_dataset = MockDataset(1)
    assert not object_store.exists(absent_dataset)

    # Write empty dataset 2 in second backend, ensure it is empty and
    # exists.
    empty_dataset = MockDataset(2)
    object_store.create(empty_dataset)
    assert object_store.exists(empty_dataset)
    assert object_store.empty(empty_dataset)

    # Write non-empty dataset in backend 1, test it is not emtpy & exists.
    # with cache...
    hello_world_dataset = MockDataset(3)
    hello_path = tmp_path / "hello.txt"
    hello_path.write_text("Hello World!")
    object_store.update_from_file(hello_world_dataset, file_name=hello_path, create=True)
    assert object_store.exists(hello_world_dataset)
    assert not object_store.empty(hello_world_dataset)

    # Test get_data
    data = object_store.get_data(hello_world_dataset)
    assert data == "Hello World!"

    data = object_store.get_data(hello_world_dataset, start=1, count=6)
    assert data == "ello W"
    path = object_store.get_filename(hello_world_dataset)
    assert open(path).read() == "Hello World!"

    # Test get_data_head
    assert object_store.get_data_head(hello_world_dataset, 5) == b"Hello"
    assert object_store.get_data_head(empty_dataset, 5) == b""

    # Test Size

    # Test absent and empty datasets yield size of 0.
    assert object_store.size(absent_dataset) == 0
    assert object_store.size(empty_dataset) == 0
    # Elsewise
    assert object_store.size(hello_world_dataset) == 12

    # Test delete
    to_delete_dataset = MockDataset(5)
    object_store.create(to_delete_dataset)
    assert object_store.exists(to_delete_dataset)
    assert object_store.delete(to_delete_dataset)
    assert not object_store.exists(to_delete_dataset)

    # Test get_object_url returns a read-only URL
    url = object_store.get_object_url(hello_world_dataset)
    if check_get_url:
        response = get(url)
        response.raise_for_status()
        assert response.text == "Hello World!"


def integration_test_config(example_filename: str):
    return TestConfig(get_example(example_filename), inject_galaxy_test_env=True)


@skip_unless_environ("GALAXY_TEST_AZURE_CONTAINER_NAME")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_KEY")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_NAME")
def test_real_azure_blob_store(tmp_path):
    with integration_test_config("azure_integration_test.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AZURE_CONTAINER_NAME")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_KEY")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_NAME")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_URL")
def test_real_azure_blob_store_with_account_url(tmp_path):
    with integration_test_config("azure_integration_test_with_account_url.yml") as (
        _,
        object_store,
    ):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AZURE_CONTAINER_NAME")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_KEY")
@skip_unless_environ("GALAXY_TEST_AZURE_ACCOUNT_NAME")
def test_real_azure_blob_store_in_hierarchical(tmp_path):
    with integration_test_config("azure_integration_test_distributed.yml") as (_, object_store):
        verify_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
@skip_unless_environ("GALAXY_TEST_AWS_REGION")
def test_real_aws_s3_store(tmp_path):
    with integration_test_config("aws_s3_integration_test.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
def test_real_aws_s3_store_boto3(tmp_path):
    with integration_test_config("boto3_integration_test_aws.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
def test_real_aws_s3_store_boto3_multipart(tmp_path):
    with integration_test_config("boto3_integration_test_multithreaded.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
def test_real_aws_s3_store_boto3_new_bucket(tmp_path):
    with integration_test_config("boto3_integration_test_aws_new_bucket.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


# this test fails if you have axel installed because axel requires URLs to work and that requires
# setting a region with the cloudbridge store.
@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
def test_aws_via_cloudbridge_store(tmp_path):
    with integration_test_config("cloud_integration_test_aws.yml") as (_, object_store):
        # disabling get_object_url check - cloudbridge in this config assumes the region
        # is us-east-1 and generates a URL for that region. This functionality works and can
        # be tested if a region is specified in the configuration (see next config and test case).
        verify_caching_object_store_functionality(tmp_path, object_store, check_get_url=False)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
@skip_unless_environ("GALAXY_TEST_AWS_REGION")
def test_aws_via_cloudbridge_store_with_region(tmp_path):
    with integration_test_config("cloud_integration_test_aws_with_region.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_AWS_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_AWS_BUCKET")
@skip_unless_environ("GALAXY_TEST_AWS_REGION")
def test_aws_via_cloudbridge_store_multipart(tmp_path):
    # 12 MiB crosses the configured 5 MiB threshold -> 3 parts, exercising
    # cloudbridge's multipart upload path end to end.
    with integration_test_config("cloud_integration_test_aws_multipart.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)
        verify_big_file_storage_roundtrip(tmp_path, object_store, 12 * 1024 * 1024)


@skip_unless_environ("GALAXY_TEST_OS_USERNAME")
@skip_unless_environ("GALAXY_TEST_OS_PASSWORD")
@skip_unless_environ("GALAXY_TEST_OS_PROJECT_NAME")
@skip_unless_environ("GALAXY_TEST_OS_AUTH_URL")
@skip_unless_environ("GALAXY_TEST_OS_REGION_NAME")
@skip_unless_environ("GALAXY_TEST_OS_CONTAINER")
def test_openstack_via_cloudbridge_store(tmp_path):
    # Exercises cloudbridge's generic clone-pool multipart driver on Swift
    # (static large objects) with the big-file roundtrip.
    with integration_test_config("cloud_integration_test_openstack.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)
        verify_big_file_storage_roundtrip(tmp_path, object_store, 12 * 1024 * 1024)


@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_BUCKET")
def test_gcp_via_s3_interop(tmp_path):
    with integration_test_config("gcp_s3_integration_test.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_BUCKET")
def test_gcp_via_s3_interop_and_boto3(tmp_path):
    with integration_test_config("gcp_boto3_integration_test.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


# Ensure's boto3 will use legacy connection parameters that the generic_s3 object store
# would consume.
@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_ACCESS_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_INTEROP_SECRET_KEY")
@skip_unless_environ("GALAXY_TEST_GOOGLE_BUCKET")
def test_gcp_via_s3_interop_and_boto3_with_legacy_params(tmp_path):
    with integration_test_config("gcp_boto3_integration_test_legacy_params.yml") as (_, object_store):
        verify_caching_object_store_functionality(tmp_path, object_store)


class MockDataset:
    def __init__(self, id):
        self.id = id
        self.object_store_id = None
        self.uuid = uuid4()
        self.tags = []

    def rel_path_for_uuid_test(self):
        rel_path = os.path.join(*directory_hash_id(self.uuid))
        return rel_path

    @property
    def _extra_files_rel_path(self):
        return f"dataset_{self.uuid}_files"


def _assert_has_keys(the_dict, keys):
    for key in keys:
        assert key in the_dict, f"key [{key}] not in [{the_dict}]"


def _assert_key_has_value(the_dict, key, value):
    assert key in the_dict, f"dict [{key}] doesn't container expected key [{the_dict}]"
    assert the_dict[key] == value, f"{the_dict[key]} != {value}"
