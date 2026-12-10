"""Pulsar stages job inputs by object store identity (``object_store_staging``).

A job runs through embedded Pulsar with ``remote_transfer`` staging against a
boto3 object store backed by a disposable SeaweedFS container. The object store
cache is emptied after upload, so an input Galaxy streams, rather than serves
from its cache, shows that job preparation did not pull it back first.
"""

import base64
import os
import string
import time
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
import requests
from sqlalchemy import select

from galaxy import model
from galaxy.managers import job_object_staging
from galaxy.managers.job_object_staging import input_url
from galaxy.model.base import ensure_object_added_to_session
from galaxy.model.unittest_utils.zarr_fixtures import write_zarr_v3_store
from galaxy.util.unittest_utils.test_http_server import serve_directory
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util
from galaxy_test.driver.integration_util import docker_rm
from ._base import (
    BaseObjectStoreIntegrationTestCase,
    OBJECT_STORE_ACCESS_KEY,
    OBJECT_STORE_HOST,
    OBJECT_STORE_PORT,
    OBJECT_STORE_SECRET_KEY,
    start_seaweedfs,
)
from .test_direct_download_redirect import BOTO3_DIRECT_DOWNLOAD_CONFIG

JOB_CONF = string.Template("""
runners:
  local:
    load: galaxy.jobs.runners.local:LocalJobRunner
  pulsar_embed:
    load: galaxy.jobs.runners.pulsar:PulsarEmbeddedJobRunner
    pulsar_app_config:
      tool_dependency_dir: none
      conda_auto_init: false
      conda_auto_install: false

execution:
  default: pulsar_staged
  environments:
    local:
      runner: local
    pulsar_staged:
      runner: pulsar_embed
      default_file_action: remote_transfer
      rewrite_parameters: true
      remote_metadata: false
      object_store_staging: ${mode}

tools:
- class: local
  environment: local
""")

INPUT_CONTENT = "staged input\n"
SEQUENCES_CONTENT = "sequences content\n"
VELVET_UPLOAD = {
    "src": "composite",
    "ext": "velvet",
    "composite": {
        "items": [
            {"src": "pasted", "paste_content": SEQUENCES_CONTENT},
            {"src": "pasted", "paste_content": "roadmaps content\n"},
            {"src": "pasted", "paste_content": "log content\n"},
        ]
    },
}


@pytest.fixture
def zarr_store_url(tmp_path: Path) -> Iterator[str]:
    """A consolidated Zarr v3 store served over plain HTTP, to be read as a deferred directory dataset."""
    write_zarr_v3_store(tmp_path / "store.zarr")
    with serve_directory(tmp_path) as base_url:
        yield f"{base_url}/store.zarr"


@integration_util.skip_unless_docker()
class TestPulsarObjectStagingStream(BaseObjectStoreIntegrationTestCase):
    object_store_config = BOTO3_DIRECT_DOWNLOAD_CONFIG
    staging_mode = "stream"
    # Inputs streamed through Galaxy are cached on the way, as downloads are; redirected ones never pass through.
    caches_staged_inputs = True
    container_name: str
    object_store_cache_path: str
    dataset_populator: DatasetPopulator

    @classmethod
    def setUpClass(cls):
        cls.container_name = f"{cls.__name__}_container"
        # The store refuses unsigned and expired requests, as a real one does.
        start_seaweedfs(cls.container_name, require_auth=True)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        docker_rm(cls.container_name)
        super().tearDownClass()

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        temp_directory = cls._test_driver.mkdtemp()
        cls.object_store_cache_path = os.path.join(temp_directory, "object_store_cache")
        object_store_config_path = os.path.join(temp_directory, "object_store_conf.xml")
        with open(object_store_config_path, "w") as f:
            f.write(
                cls.object_store_config.safe_substitute(
                    temp_directory=temp_directory,
                    host=OBJECT_STORE_HOST,
                    port=OBJECT_STORE_PORT,
                    access_key=OBJECT_STORE_ACCESS_KEY,
                    secret_key=OBJECT_STORE_SECRET_KEY,
                )
            )
        config["object_store_config_file"] = object_store_config_path
        config["object_store_store_by"] = "uuid"
        job_config_path = os.path.join(temp_directory, "job_conf.yml")
        with open(job_config_path, "w") as f:
            f.write(JOB_CONF.substitute(mode=cls.staging_mode))
        config["job_config_file"] = job_config_path
        config["galaxy_infrastructure_url"] = "http://localhost:$GALAXY_WEB_PORT"

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    @pytest.fixture(autouse=True)
    def record_staged_inputs(self, monkeypatch):
        """How the staging endpoint answers, to check that inputs are transferred as the mode says."""
        self.staged_inputs: list[job_object_staging.StagedInput] = []
        staged_input = job_object_staging.JobObjectStagingManager.staged_input

        def record(manager, *args, **kwds):
            staged = staged_input(manager, *args, **kwds)
            self.staged_inputs.append(staged)
            return staged

        monkeypatch.setattr(job_object_staging.JobObjectStagingManager, "staged_input", record)

    def test_tool_input_is_staged_from_the_object_store(self):
        history_id = self.dataset_populator.new_history()
        hda = self.dataset_populator.new_dataset(history_id, content=INPUT_CONTENT, wait=True)
        self._reset_cache()

        run = self.dataset_populator.run_tool("cat1", {"input1": {"src": "hda", "id": hda["id"]}}, history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)

        output = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
        assert output == INPUT_CONTENT
        self._assert_transferred_as_the_mode_says()
        assert os.path.exists(self._cache_path(hda)) is self.caches_staged_inputs

    def test_bam_input_and_its_index_are_staged(self):
        # metadata_bam touches $input_bam.metadata.bam_index, so the index is staged as a metadata file.
        history_id = self.dataset_populator.new_history()
        with open(self.test_data_resolver.get_filename("3.bam"), "rb") as bam:
            hda = self.dataset_populator.new_dataset(history_id, content=bam, file_type="bam", wait=True)
        self._reset_cache()

        inputs = {"input_bam": {"src": "hda", "id": hda["id"]}, "ref_names": "chrM"}
        run = self.dataset_populator.run_tool("metadata_bam", inputs, history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)

        output = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
        assert output.strip() == "chrM"
        self._assert_transferred_as_the_mode_says()
        assert os.path.exists(self._cache_path(hda)) is self.caches_staged_inputs
        # The index is stored under its own uuid. Metadata holds its dataset only weakly, so keep a reference.
        input_bam = self._hda(hda)
        index_path = input_bam.metadata.bam_index.get_file_name(sync_cache=False)
        assert os.path.exists(index_path) is self.caches_staged_inputs

    def test_deferred_input_is_materialized_for_the_job_and_staged(self):
        # The deferred dataset has no bytes in the object store; Galaxy materializes it into the
        # job directory, and Pulsar fetches that copy by path.
        history_id = self.dataset_populator.new_history()
        uri = f"base64://{base64.b64encode(INPUT_CONTENT.encode()).decode()}"
        hda = self.dataset_populator.create_deferred_hda(history_id, uri, ext="txt")

        run = self.dataset_populator.run_tool("cat1", {"input1": {"src": "hda", "id": hda["id"]}}, history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)

        output = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
        assert output == INPUT_CONTENT
        assert self.dataset_populator.get_history_dataset_details(history_id, dataset=hda)["state"] == "deferred"

    def test_deferred_directory_input_is_materialized_for_the_job_and_staged(self, zarr_store_url):
        # As for a deferred dataset, its extra files are materialized into the job directory.
        history_id = self.dataset_populator.new_history()
        hda = self.dataset_populator.create_deferred_hda(history_id, zarr_store_url, ext="zarr")

        inputs = {"input": {"src": "hda", "id": hda["id"]}}
        run = self.dataset_populator.run_tool("directory_listing", inputs, history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)

        listing = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
        assert listing.splitlines() == ["./arr/c/0", "./arr/zarr.json", "./zarr.json"]

    def test_composite_input_extra_files_are_staged(self):
        # The composite tool reads $input.extra_files_path/Sequences.
        history_id = self.dataset_populator.new_history()
        hda = self.dataset_populator.fetch_hda(history_id, VELVET_UPLOAD, wait=True)
        self._reset_cache()

        run = self.dataset_populator.run_tool("composite", {"input": {"src": "hda", "id": hda["id"]}}, history_id)
        self.dataset_populator.wait_for_job(run["jobs"][0]["id"], assert_ok=True)

        output = self.dataset_populator.get_history_dataset_content(history_id, dataset=run["outputs"][0])
        assert output == SEQUENCES_CONTENT
        self._assert_transferred_as_the_mode_says()
        assert os.path.exists(self._cache_path(hda)) is self.caches_staged_inputs
        # Never cached one at a time: a partly cached directory would look complete to later readers.
        assert self._cached_extra_files_of(hda) == []

    def _assert_transferred_as_the_mode_says(self):
        """Inputs were transferred by redirect in redirect mode, and streamed from the store in stream mode."""
        transfers = [staged for staged in self.staged_inputs if staged.redirect_url or staged.stream or staged.path]
        assert transfers
        if self.staging_mode == "redirect":
            assert all(staged.redirect_url for staged in transfers)
        else:
            # Not served from the cache: job preparation left the inputs in the store.
            assert all(staged.stream for staged in transfers)

    def _hda(self, hda_dict) -> model.HistoryDatasetAssociation:
        hda = self._app.model.session.get(model.HistoryDatasetAssociation, self._app.security.decode_id(hda_dict["id"]))
        assert hda is not None and hda.dataset is not None
        return hda

    def _cache_path(self, hda_dict):
        return self._app.object_store.get_filename(self._hda(hda_dict).dataset, sync_cache=False)

    def _cached_extra_files_of(self, hda_dict):
        """Cached files in the dataset's extra files directory."""
        dataset = self._hda(hda_dict).dataset
        assert dataset is not None
        directory = f"{os.sep}{dataset.extra_files_path_name}{os.sep}"
        cached = (os.path.join(root, f) for root, _, files in os.walk(self.object_store_cache_path) for f in files)
        return [path for path in cached if directory in path]

    def _reset_cache(self):
        for root, _, files in os.walk(self.object_store_cache_path):
            for file_ in files:
                os.remove(os.path.join(root, file_))


@integration_util.skip_unless_docker()
class TestPulsarObjectStagingRedirect(TestPulsarObjectStagingStream):
    staging_mode = "redirect"
    caches_staged_inputs = False

    def test_staging_url_redirects_to_the_object_store(self):
        history_id = self.dataset_populator.new_history()
        hda_dict = self.dataset_populator.new_dataset(history_id, content=INPUT_CONTENT, wait=True)
        self._reset_cache()
        hda = self._hda(hda_dict)
        assert hda.dataset is not None
        job = self._running_job_with_input(hda)
        expires = int(time.time()) + 3600
        url = input_url(
            self._app.security, self.url.rstrip("/"), job.id, "dataset", hda.dataset.id, expires, redirect=True
        )

        response = requests.get(url, allow_redirects=False)
        assert response.status_code == 302
        location = response.headers["Location"]
        assert OBJECT_STORE_HOST in location
        assert requests.get(location).text == INPUT_CONTENT
        assert not os.path.exists(self._cache_path(hda_dict))

    def test_presigned_url_soon_expires_but_the_staging_url_keeps_working(self):
        history_id = self.dataset_populator.new_history()
        hda_dict = self.dataset_populator.new_dataset(history_id, content=INPUT_CONTENT, wait=True)
        hda = self._hda(hda_dict)
        assert hda.dataset is not None
        job = self._running_job_with_input(hda)
        expires = int(time.time()) + 3600
        url = input_url(
            self._app.security, self.url.rstrip("/"), job.id, "dataset", hda.dataset.id, expires, redirect=True
        )

        with mock.patch.object(job_object_staging, "REDIRECT_URL_LIFETIME_SECONDS", 1):
            location = requests.get(url, allow_redirects=False).headers["Location"]
            time.sleep(2)
            assert requests.get(location).status_code == 403
            # A retry or resume asks Galaxy again, which presigns a new URL.
            assert requests.get(url).text == INPUT_CONTENT

    def test_input_missing_from_the_object_store_is_not_found(self):
        history_id = self.dataset_populator.new_history()
        hda = self._hda(self.dataset_populator.new_dataset(history_id, content=INPUT_CONTENT, wait=True))
        assert hda.dataset is not None
        job = self._running_job_with_input(hda)
        self._app.object_store.delete(hda.dataset)
        expires = int(time.time()) + 3600

        for redirect in (False, True):
            url = input_url(
                self._app.security, self.url.rstrip("/"), job.id, "dataset", hda.dataset.id, expires, redirect=redirect
            )
            # Neither an empty stream nor a presigned URL for a missing key.
            assert requests.get(url, allow_redirects=False).status_code == 404
            assert requests.head(url).status_code == 404

    def _running_job_with_input(self, hda):
        """A job whose handler is unknown, so its state stays as set here."""
        sa_session = self._app.model.session
        job = model.Job()
        job.history = hda.history
        ensure_object_added_to_session(job, object_in_session=hda.history)
        job.user = sa_session.scalars(select(model.User)).first()
        job.handler = "unknown-handler"
        job.state = model.Job.states.RUNNING
        job.add_input_dataset("input1", hda)
        sa_session.add(job)
        sa_session.commit()
        return job
