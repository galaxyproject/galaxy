"""Integration tests running jobs on Crypt4GH-encrypted datasets against a mock recryptor service."""

import io
import os
from datetime import (
    datetime,
    timedelta,
    UTC,
)
from typing import Any

from galaxy.job_execution.setup import JobWorkingDirectory
from galaxy.model import (
    HistoryDatasetAssociation,
    Job,
)
from galaxy.util import galaxy_directory
from galaxy_test.base.crypt4gh import (
    decrypt,
    encrypt,
    generate_keypair,
    Keypair,
    MockRecryptorService,
)
from galaxy_test.base.populators import (
    DatasetCollectionPopulator,
    DatasetPopulator,
    WorkflowPopulator,
)
from galaxy_test.driver import integration_util

PLAINTEXT_1 = b"@read1\nACGT\n+\nIIII\n"
PLAINTEXT_2 = b"@read2\nTTTT\n+\nIIII\n"
SORTED_BAM = os.path.join(galaxy_directory(), "test-data", "1.bam")
BAI_MAGIC = b"BAI\x01"
BGZF_MAGIC = b"\x1f\x8b\x08\x04"
OUTPUTS_FROM_BAM_INPUT_EXT = ["described", "described_by_template", "described_by_type", "only_for_bam"]


class BaseCrypt4GHExecutionIntegrationTestCase(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator
    workflow_populator: WorkflowPopulator
    framework_tool_and_types = True
    service: MockRecryptorService

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls.service = MockRecryptorService().start()
        config["crypt4gh_enabled"] = True
        config["metadata_strategy"] = "extended"
        config["outputs_to_working_directory"] = True
        config["retry_metadata_internally"] = False
        config["job_config"] = cls._job_config()

    @staticmethod
    def _run_in_docker(job_config: dict[str, Any], environment_id: str, *tool_ids: str) -> None:
        """Run ``tool_ids`` in Docker containers, on the destination of ``environment_id`` otherwise."""
        environments = job_config["execution"]["environments"]
        environments[f"{environment_id}_docker"] = {
            **environments[environment_id],
            "docker_enabled": True,
            "require_container": True,
            "container_resolvers": [{"type": "fallback", "identifier": "quay.io/biocontainers/bwa:0.7.15--0"}],
            # Otherwise the container mounts the host's $TMPDIR, which holds the test's job directories.
            "tmp_dir": True,
        }
        job_config["tools"] = [
            *job_config.get("tools", []),
            *({"id": tool_id, "environment": f"{environment_id}_docker"} for tool_id in tool_ids),
        ]

    def _check_tool_can_not_read_the_protection_plan(self, history_id: str) -> None:
        """The plan holds the compute headers of the inputs, for jobs whose tool runs in a container."""
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_read_job_configs", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, readable_plans = self._wait_for_job(history_id, response)
        # The steps after the tool still found the plan.
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, readable_plans) == b"checked\n"

    @classmethod
    def _job_config(cls, limits: list[dict[str, Any]] | None = None, **environment: Any) -> dict[str, Any]:
        """A local destination set up for protected jobs."""
        return {
            "runners": {
                "local": {"load": "galaxy.jobs.runners.local:LocalJobRunner", "workers": 2},
                # Used when splitting jobs into tasks (use_tasked_jobs).
                "tasks": {"load": "galaxy.jobs.runners.tasks:TaskedJobRunner"},
            },
            "execution": {
                "default": "local",
                "environments": {
                    "local": {"runner": "local", "crypt4gh_recryptor_url": cls.service.url, **environment}
                },
            },
            "limits": limits or [],
        }

    @classmethod
    def tearDownClass(cls):
        cls.service.stop()
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.workflow_populator = WorkflowPopulator(self.galaxy_interactor)
        self.service.requests.clear()
        self.service.failures.clear()
        self.service.min_remaining = MockRecryptorService.min_remaining
        self.user = generate_keypair()

    def _upload_encrypted(
        self,
        history_id: str,
        plaintext: bytes,
        user: Keypair | None = None,
        name: str = "reads.fastqsanger.c4gh",
    ) -> tuple[dict, bytes]:
        encrypted = encrypt(plaintext, (user or self.user).public)
        dataset = self.dataset_populator.new_dataset(
            history_id,
            content=io.BytesIO(encrypted),
            name=name,
            file_type="auto",
            wait=True,
        )
        assert dataset["extension"] == name.split(".", 1)[1]
        return dataset, encrypted

    def _authorize(
        self,
        dataset_id: str,
        encrypted: bytes,
        expires_in: timedelta = timedelta(days=7),
        user: Keypair | None = None,
        status_code: int = 200,
    ):
        """Do what the browser does with the user-side recryptor service."""
        user = user or self.user
        key_ref = self.service.get_compute_key_info(user.public, expires_in=expires_in)
        recrypted = self.service.user_recrypt(encrypted, user, key_ref)
        payload = {
            "scheme": "crypt4gh",
            "crypt4gh_compute_header": recrypted["crypt4gh_header"],
            "crypt4gh_compute_keypair_id": recrypted["crypt4gh_compute_keypair_id"],
            "crypt4gh_compute_keypair_expiration_date": recrypted["crypt4gh_compute_keypair_expiration_date"],
            "crypt4gh_compute_keypair_min_remaining_secs": recrypted["crypt4gh_compute_keypair_min_remaining_secs"],
        }
        response = self._put(f"datasets/{dataset_id}/protection", payload, json=True)
        self._assert_status_code_is(response, status_code)
        return response

    def _upload_authorized(self, history_id: str, plaintext: bytes, name: str = "reads.fastqsanger.c4gh") -> dict:
        dataset, encrypted = self._upload_encrypted(history_id, plaintext, name=name)
        self._authorize(dataset["id"], encrypted)
        return dataset

    def _run_cat(self, history_id: str, input1: dict, *others: dict):
        inputs: dict[str, Any] = {"input1": {"src": "hda", "id": input1["id"]}}
        for i, other in enumerate(others):
            inputs[f"queries_{i}|input2"] = {"src": "hda", "id": other["id"]}
        return self.dataset_populator.run_tool_raw("cat", inputs, history_id)

    def _map_cat_over_list(self, history_id: str, *datasets: dict) -> list[tuple[dict, dict]]:
        """Run cat on each element of a list of ``datasets``, return each job with its output."""
        hdca = self._create_list(history_id, *datasets)
        response = self.dataset_populator.run_tool_raw(
            "cat", {"input1": {"batch": True, "values": [{"src": "hdca", "id": hdca["id"]}]}}, history_id
        )
        self._assert_status_code_is(response, 200)
        results = []
        for job_summary in response.json()["jobs"]:
            self.dataset_populator.wait_for_job(job_summary["id"], assert_ok=False)
            job = self.dataset_populator.get_job_details(job_summary["id"], full=True).json()
            output = self.dataset_populator.get_history_dataset_details(
                history_id=history_id, content_id=job["outputs"]["out_file1"]["id"], assert_ok=False
            )
            results.append((job, output))
        return results

    def _create_list(self, history_id: str, *datasets: dict) -> dict:
        identifiers = [{"name": f"element{i}", "src": "hda", "id": d["id"]} for i, d in enumerate(datasets)]
        return (
            DatasetCollectionPopulator(self.galaxy_interactor)
            .create_list_in_history(history_id, direct_upload=False, element_identifiers=identifiers)
            .json()
        )

    def _run_explicit_conversion(self, history_id: str, input1: dict):
        return self.dataset_populator.run_tool_raw(
            "explicit_conversion", {"input1": {"src": "hda", "id": input1["id"]}}, history_id
        )

    def _wait_for_job(self, history_id: str, response) -> tuple[dict, dict]:
        self._assert_status_code_is(response, 200)
        job_id = response.json()["jobs"][0]["id"]
        self.dataset_populator.wait_for_job(job_id, assert_ok=False)
        job = self.dataset_populator.get_job_details(job_id, full=True).json()
        output = self.dataset_populator.get_history_dataset_details(
            history_id=history_id, content_id=response.json()["outputs"][0]["id"], assert_ok=False
        )
        return job, output

    def _decrypted_content(self, history_id: str, dataset: dict, filename: str | None = None) -> bytes:
        """Download a dataset and decrypt it with the user's key, failing if it isn't encrypted for them."""
        content = self.dataset_populator.get_history_dataset_content(
            history_id, dataset_id=dataset["id"], filename=filename, type="bytes"
        )
        assert content.startswith(b"crypt4gh"), f"{dataset['name']} is not encrypted"
        return decrypt(content, self.user.secret)

    def _ready(self, dataset_id: str) -> bool:
        return self._get(f"datasets/{dataset_id}/protection").json()["ready"]

    def _expire_grants(self, dataset_id: str) -> None:
        hda = self._app.model.session.get(HistoryDatasetAssociation, self._app.security.decode_id(dataset_id))
        assert hda and hda.dataset
        for grant in hda.dataset.protection_grants:
            grant.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        self._app.model.session.commit()

    def _check_tools_read_bam_indexes(self, history_id: str) -> None:
        with open(SORTED_BAM, "rb") as f:
            dataset = self._upload_authorized(history_id, f.read(), name="reads.bam.c4gh")

        # Uploaded encrypted, the BAM has no index: the job creates one from the decrypted BAM.
        job, outputs = self._run_bam_index(history_id, dataset)
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, outputs["index"])[: len(BAI_MAGIC)] == BAI_MAGIC
        assert outputs["output"]["extension"] == "bam.c4gh"

        # The BAM output keeps an encrypted index, the next job decrypts it with the BAM.
        self.service.requests.clear()
        job, outputs = self._run_bam_index(history_id, outputs["output"])
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, outputs["index"])[: len(BAI_MAGIC)] == BAI_MAGIC
        # Decrypting the BAM and its index, which share a header, then encrypting both outputs: the BAM output
        # and its index share one too.
        assert self.service.routes_called() == ["recrypt_header_to_job_key"] + ["recrypt_header_to_user_key"] * 2

    def _run_bam_index(self, history_id: str, input1: dict) -> tuple[dict, dict[str, dict]]:
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_bam_index", {"input1": {"src": "hda", "id": input1["id"]}}, history_id
        )
        job, _ = self._wait_for_job(history_id, response)
        outputs = {
            output["output_name"]: self.dataset_populator.get_history_dataset_details(
                history_id=history_id, content_id=output["id"], assert_ok=False
            )
            for output in response.json()["outputs"]
        }
        return job, outputs

    def _job_directory_exists(self, encoded_job_id: str) -> bool:
        job = self._app.model.session.get(Job, self._app.security.decode_id(encoded_job_id))
        assert job
        return JobWorkingDirectory(job, self._app.object_store).exists()


class TestCrypt4GHExecutionIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # Protected jobs must remove their working directory anyway.
        config["cleanup_job"] = "never"
        # Only applies to grants of key services not reporting their minimum.
        config["job_config"] = cls._job_config(limits=[{"type": "walltime", "value": "48:00:00"}])

    def test_authorized_job_outputs_are_encrypted_for_the_user(self, history_id):
        encrypted_1 = self._upload_authorized(history_id, PLAINTEXT_1)
        encrypted_2 = self._upload_authorized(history_id, PLAINTEXT_2)
        plain = self.dataset_populator.new_dataset(history_id, content="plain\n", file_type="txt", wait=True)

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, encrypted_1, encrypted_2, plain))

        assert job["state"] == "ok", job
        assert output["extension"] == "fastqsanger.c4gh"
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1 + PLAINTEXT_2 + b"plain\n"
        assert self.service.routes_called() == ["recrypt_header_to_job_key"] * 2 + ["recrypt_header_to_user_key"]
        # The user can use the output in further jobs right away.
        assert self._ready(output["id"])
        # Protected jobs never keep their working directory, whatever cleanup_job says.
        assert not self._job_directory_exists(job["id"])

    def test_every_kind_of_output_is_encrypted(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_output_kinds", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, _ = self._wait_for_job(history_id, response)
        assert job["state"] == "ok", job

        results: dict[str, Any] = {}
        for output_name, output in job["outputs"].items():
            details = self.dataset_populator.get_history_dataset_details(
                history_id, content_id=output["id"], assert_ok=False
            )
            try:
                content: Any = self._decrypted_content(history_id, details)
            except Exception as e:
                content = f"not decryptable: {e}"
            results[output_name] = (details["state"], details["extension"], self._ready(output["id"]), content)

        protected_outputs = {
            "declared": PLAINTEXT_1,
            # Linked to the decrypted input.
            "linked": PLAINTEXT_1,
            "work_dir": PLAINTEXT_1,
            "assigned": PLAINTEXT_1,
            # Outputs only used to discover others are empty.
            "discovered": b"",
            "__new_primary_file_discovered|disc1__": PLAINTEXT_1,
            "__new_primary_file_discovered|disc2__": PLAINTEXT_1,
            "reports": b"",
            "__new_primary_file_reports|with_metadata__": PLAINTEXT_1,
            "composite": b"<html/>\n",
            "__new_primary_file_split|element1__": PLAINTEXT_1,
            "__new_primary_file_split|element2__": PLAINTEXT_1,
        }
        for output_name, expected_content in protected_outputs.items():
            state, extension, ready, content = results.pop(output_name)
            assert (state, extension.endswith("c4gh"), ready, content) == ("ok", True, True, expected_content), (
                output_name,
                results,
            )
        assert not results, f"unexpected outputs {results}"

        with_metadata = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["__new_primary_file_reports|with_metadata__"]["id"]
        )
        # Tool provided metadata and info may come from decrypted data, they are ignored.
        assert with_metadata["extension"] == "tabular.c4gh"
        assert with_metadata.get("metadata_columns") != 99
        assert "decrypted content" not in (with_metadata["misc_info"] or "")
        declared = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["declared"]["id"]
        )
        assert "decrypted content" not in (declared["misc_info"] or "")
        composite = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["composite"]["id"]
        )
        assert self._decrypted_content(history_id, composite, filename="part.txt") == PLAINTEXT_1
        assigned = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["assigned"]["id"]
        )
        assert self._decrypted_content(history_id, assigned, filename="part.txt") == PLAINTEXT_1

    def test_authorizing_an_output_again_renews_its_extra_files(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_output_kinds", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, _ = self._wait_for_job(history_id, response)
        composite = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["composite"]["id"]
        )
        # The keypair of the job expired, the user authorizes the output again with a new one.
        self._expire_grants(composite["id"])
        encrypted = self.dataset_populator.get_history_dataset_content(
            history_id, dataset_id=composite["id"], type="bytes"
        )
        self._authorize(composite["id"], encrypted)

        job, output = self._wait_for_job(
            history_id,
            self.dataset_populator.run_tool_raw(
                "crypt4gh_echo_input", {"input1": {"src": "hda", "id": composite["id"]}}, history_id
            ),
        )

        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, output) == b"<html/>\n"

    def test_outputs_encrypted_by_the_tool_are_not_encrypted_again(self, history_id):
        decrypted = self._upload_authorized(history_id, PLAINTEXT_1)
        passed, encrypted = self._upload_encrypted(history_id, PLAINTEXT_2)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_pass_through",
            {"input1": {"src": "hda", "id": decrypted["id"]}, "input2": {"src": "hda", "id": passed["id"]}},
            history_id,
        )
        job, _ = self._wait_for_job(history_id, response)
        assert job["state"] == "ok", job

        output = self.dataset_populator.get_history_dataset_details(
            history_id, content_id=job["outputs"]["passed"]["id"]
        )
        assert output["extension"] == "c4gh"
        content = self.dataset_populator.get_history_dataset_content(history_id, dataset=output, type="bytes")
        assert content == encrypted
        # Galaxy can't authorize it for the user, they do like for uploads.
        assert not self._ready(output["id"])

    def test_tools_read_the_indexes_of_decrypted_bam_inputs(self, history_id):
        self._check_tools_read_bam_indexes(history_id)

    def test_jobs_mapped_over_a_list_encrypt_every_element(self, history_id):
        datasets = [self._upload_authorized(history_id, plaintext) for plaintext in (PLAINTEXT_1, PLAINTEXT_2)]

        results = self._map_cat_over_list(history_id, *datasets)

        assert [job["state"] for job, _ in results] == ["ok", "ok"], results
        assert sorted(self._decrypted_content(history_id, output) for _, output in results) == sorted(
            [PLAINTEXT_1, PLAINTEXT_2]
        )

    def test_failing_to_encrypt_an_element_keeps_the_other_elements(self, history_id):
        datasets = [self._upload_authorized(history_id, plaintext) for plaintext in (PLAINTEXT_1, PLAINTEXT_2)]
        # Whichever job encrypts its output first fails.
        self.service.failures["recrypt_header_to_user_key"] = [422]

        results = self._map_cat_over_list(history_id, *datasets)

        outputs = {job["state"]: output for job, output in results}
        assert sorted(outputs) == ["error", "ok"], results
        assert outputs["error"]["purged"], outputs["error"]
        assert self._decrypted_content(history_id, outputs["ok"]) in (PLAINTEXT_1, PLAINTEXT_2)

    def test_tools_staging_collections_read_decrypted_elements_and_indexes(self, history_id):
        with open(SORTED_BAM, "rb") as f:
            bam = f.read()
        uploaded = [self._upload_authorized(history_id, bam, name=f"reads{i}.bam.c4gh") for i in range(2)]
        # Uploaded encrypted, the first BAM has no index; the output of a job keeps an encrypted one.
        job, outputs = self._run_bam_index(history_id, uploaded[1])
        assert job["state"] == "ok", job
        hdca = self._create_list(history_id, uploaded[0], outputs["output"])

        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_bam_collection_staging", {"input1": {"src": "hdca", "id": hdca["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)

        assert job["state"] == "ok", job
        bgzf, bai = BGZF_MAGIC.hex(), BAI_MAGIC.hex()
        assert self._decrypted_content(history_id, output).decode().splitlines() == [
            "element0.bam bam",
            "element1.bam bam",
            f"all_paths {bgzf}",
            f"all_paths {bgzf}",
            f"element0.bam {bgzf}",
            f"element1.bam {bgzf}",
            f"element0.bam.bai {bai}",
            f"element1.bam.bai {bai}",
            # Created by the job when the BAM needs one, the tool can't tell which index it gets.
            "element0.bam.bam.csi missing",
        ]

    def test_outputs_chosen_from_the_input_extension_match_the_command(self, history_id):
        with open(SORTED_BAM, "rb") as f:
            dataset = self._upload_authorized(history_id, f.read(), name="reads.bam.c4gh")
        response = self._run_outputs_from_input_ext(history_id, {"src": "hda", "id": dataset["id"]})
        self._assert_status_code_is(response, 200)
        # Created with the job, like the command they see the decrypted input as a BAM.
        outputs = {output["output_name"]: output for output in response.json()["outputs"]}
        assert sorted(outputs) == OUTPUTS_FROM_BAM_INPUT_EXT
        job, _ = self._wait_for_job(history_id, response)
        assert job["state"] == "ok", job
        for name in ("described", "described_by_template", "described_by_type"):
            described = self.dataset_populator.get_history_dataset_details(history_id, content_id=outputs[name]["id"])
            assert described["extension"] == "tabular.c4gh", name
            assert self._decrypted_content(history_id, described) == b"bam\n"

        # A reused job gets the outputs of the job it reuses.
        response = self._run_outputs_from_input_ext(
            history_id, {"src": "hda", "id": dataset["id"]}, use_cached_job=True
        )
        self._assert_status_code_is(response, 200)
        assert sorted(output["output_name"] for output in response.json()["outputs"]) == OUTPUTS_FROM_BAM_INPUT_EXT
        reused, _ = self._wait_for_job(history_id, response)
        assert reused["copied_from_job_id"] == job["id"]

    def test_outputs_chosen_from_the_input_extension_are_collected_when_mapping_over_a_list(self, history_id):
        with open(SORTED_BAM, "rb") as f:
            bam = f.read()
        datasets = [self._upload_authorized(history_id, bam, name=f"reads{i}.bam.c4gh") for i in range(2)]
        hdca = self._create_list(history_id, *datasets)
        response = self._run_outputs_from_input_ext(
            history_id, {"batch": True, "values": [{"src": "hdca", "id": hdca["id"]}]}
        )
        self._assert_status_code_is(response, 200)
        implicit_collections = {c["output_name"]: c for c in response.json()["implicit_collections"]}
        assert sorted(implicit_collections) == OUTPUTS_FROM_BAM_INPUT_EXT
        for job in response.json()["jobs"]:
            self.dataset_populator.wait_for_job(job["id"], assert_ok=True)
        # Labels see the element identifiers, like for inputs the jobs don't decrypt.
        described = self.dataset_populator.get_history_collection_details(
            history_id, content_id=implicit_collections["described"]["id"]
        )
        assert [element["object"]["name"] for element in described["elements"]] == [
            "element0 described",
            "element1 described",
        ]

    def _run_outputs_from_input_ext(self, history_id: str, input1: dict, **kwds):
        return self.dataset_populator.run_tool_raw(
            "crypt4gh_outputs_from_input_ext", {"input1": input1}, history_id, **kwds
        )

    def test_tools_writing_unnamed_outputs_are_refused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_unnamed_outputs", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)
        assert job["state"] == "error"
        assert "Tools writing unnamed outputs can't be used with encrypted datasets." in output["misc_info"]
        response = self._get(f"datasets/{output['id']}/display")
        assert PLAINTEXT_1.decode() not in response.text

    def test_outputs_can_be_used_in_further_jobs(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        first = self._run_cat(history_id, dataset)
        self._assert_status_code_is(first, 200)
        # Requested before the first job finished, like a workflow step: its input isn't ready (nor
        # authorized) yet, the job has to wait for the grant recorded when the first job finishes.
        second = self._run_cat(history_id, first.json()["outputs"][0])
        job, second_output = self._wait_for_job(history_id, second)
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, second_output) == PLAINTEXT_1

    def test_own_jobs_decrypting_inputs_are_reused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        first, _ = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert first["state"] == "ok", first

        response = self.dataset_populator.run_tool_raw(
            "cat", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id, use_cached_job=True
        )
        second, output = self._wait_for_job(history_id, response)

        assert second["state"] == "ok", second
        assert second["copied_from_job_id"] == first["id"]
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1
        assert self.service.routes_called().count("recrypt_header_to_job_key") == 1

    def test_own_jobs_are_reused_once_the_authorization_expired(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        first, _ = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert first["state"] == "ok", first
        self._expire_grants(dataset["id"])

        # Reusing the job decrypts nothing, its outputs are encrypted for the user already.
        response = self.dataset_populator.run_tool_raw(
            "cat", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id, use_cached_job=True
        )
        second, output = self._wait_for_job(history_id, response)

        assert second["state"] == "ok", second
        assert second["copied_from_job_id"] == first["id"]
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1

    def test_skipped_workflow_steps_need_no_authorization(self, history_id):
        dataset, _ = self._upload_encrypted(history_id, PLAINTEXT_1)
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  should_run:
    type: boolean
  reads:
    type: data
steps:
  cat:
    tool_id: cat
    in:
      input1: reads
      should_run: should_run
    when: $(inputs.should_run)
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id,
            history_id=history_id,
            inputs={"should_run": False, "reads": {"src": "hda", "id": dataset["id"]}},
            inputs_by="name",
        )
        self.workflow_populator.wait_for_invocation_and_completion(invocation_id)

        jobs = self.workflow_populator.get_invocation(invocation_id, step_details=True)["steps"][-1]["jobs"]
        assert [job["state"] for job in jobs] == ["skipped"]
        assert self.service.requests == []

    def test_implicitly_converted_inputs_are_decrypted(self, history_id):
        dataset = self._upload_authorized(history_id, b">read1\nACGT\n", name="reads.fasta.c4gh")
        response = self.dataset_populator.run_tool_raw(
            "implicit_conversion", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)

        assert job["state"] == "ok", job
        # The tool read the decrypted conversion to tabular, not the encrypted FASTA.
        assert job["inputs"]["input1"]["id"] != dataset["id"]
        assert self._decrypted_content(history_id, output) == b"read1\n"

    def test_explicitly_converted_inputs_are_decrypted(self, history_id):
        dataset = self._upload_authorized(history_id, b">read1\nACGT\n", name="reads.fasta.c4gh")
        job, output = self._wait_for_job(history_id, self._run_explicit_conversion(history_id, dataset))

        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, output) == b"read1\n"

    def test_conversions_are_converted_again_once_their_authorization_expired(self, history_id):
        dataset, encrypted = self._upload_encrypted(history_id, b">read1\nACGT\n", name="reads.fasta.c4gh")
        self._authorize(dataset["id"], encrypted)
        first, _ = self._wait_for_job(history_id, self._run_explicit_conversion(history_id, dataset))
        assert first["state"] == "ok", first
        # The user can renew the authorization of the dataset, not the one of its hidden conversion.
        self._expire_grants(first["inputs"]["input1_table"]["id"])

        second, output = self._wait_for_job(history_id, self._run_explicit_conversion(history_id, dataset))

        assert second["state"] == "ok", second
        assert second["inputs"]["input1_table"]["id"] != first["inputs"]["input1_table"]["id"]
        assert self._decrypted_content(history_id, output) == b"read1\n"

    def test_workflows_on_authorized_inputs_run_every_step(self, history_id):
        dataset = self._upload_authorized(history_id, b">read1\nACGT\n", name="reads.fasta.c4gh")
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  reads:
    type: data
outputs:
  result:
    outputSource: concatenated/out_file1
steps:
  copied:
    tool_id: cat
    in:
      input1: reads
  converted:
    tool_id: explicit_conversion
    in:
      input1: copied/out_file1
  concatenated:
    tool_id: cat
    in:
      input1: converted/output1
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id, history_id=history_id, inputs={"reads": {"src": "hda", "id": dataset["id"]}}, inputs_by="name"
        )
        invocation = self.workflow_populator.wait_for_invocation_and_completion(invocation_id)

        for step in self.workflow_populator.get_invocation(invocation_id, step_details=True)["steps"][1:]:
            assert [job["state"] for job in step["jobs"]] == ["ok"], step
        result = invocation["outputs"]["result"]
        # Only the uploaded dataset was authorized, every step decrypted its inputs.
        assert self._decrypted_content(history_id, result) == b"read1\n"

    def test_other_users_jobs_decrypting_inputs_are_not_reused(self, history_id):
        recipient = generate_keypair()
        encrypted = encrypt(PLAINTEXT_1, self.user.public, recipient.public)
        dataset = self.dataset_populator.new_dataset(
            history_id, content=io.BytesIO(encrypted), name="reads.fastqsanger.c4gh", file_type="auto", wait=True
        )
        self._authorize(dataset["id"], encrypted)
        first, _ = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert first["state"] == "ok", first
        self.dataset_populator.make_public(history_id)

        with self._different_user("crypt4gh_cache_recipient@bx.psu.edu"):
            # The file is encrypted for the recipient too, who authorizes it with their own key.
            self._authorize(dataset["id"], encrypted, user=recipient)
            recipient_history_id = self.dataset_populator.new_history()
            response = self.dataset_populator.run_tool_raw(
                "cat", {"input1": {"src": "hda", "id": dataset["id"]}}, recipient_history_id, use_cached_job=True
            )
            second, output = self._wait_for_job(recipient_history_id, response)
            content = self.dataset_populator.get_history_dataset_content(
                recipient_history_id, dataset_id=output["id"], type="bytes"
            )

        assert second["state"] == "ok", second
        assert second.get("copied_from_job_id") is None
        # Outputs reused from the first job would be encrypted for its user only.
        assert decrypt(content, recipient.secret) == PLAINTEXT_1

    def test_outputs_failing_to_be_encrypted_are_purged(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        self.service.failures["recrypt_header_to_user_key"] = [422]

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))

        assert job["state"] == "error"
        assert output["purged"], output
        assert "could not be protected" in output["misc_info"], output["misc_info"]
        assert self.service.routes_called()[-1] == "recrypt_header_to_user_key"

    def test_outputs_missing_after_the_job_fail_the_job(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_missing_output", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)
        assert job["state"] == "error"
        assert "were not found after the job ran." in output["misc_info"], output["misc_info"]

    def test_tool_output_is_kept_out_of_dataset_info(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_echo_input", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)
        assert job["state"] == "ok", job
        assert "ACGT" not in (output["misc_info"] or "")
        for stream in ("stdout", "stderr", "tool_stdout", "tool_stderr"):
            assert "ACGT" not in (job[stream] or ""), stream
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1

    def test_outputs_are_not_validated(self, history_id):
        # Validating intervals fails on this start, and the error would quote it.
        plaintext = b"chr1\tsecret\t200\t+\n"
        dataset = self._upload_authorized(history_id, plaintext, name="regions.txt.c4gh")
        workflow_id = self.workflow_populator.upload_yaml_workflow("""
class: GalaxyWorkflow
inputs:
  regions:
    type: data
outputs:
  result:
    outputSource: copied/output1
steps:
  copied:
    tool_id: crypt4gh_copy_as_interval
    in:
      input1: regions
    post_job_actions:
      ValidateOutputsAction:
        action_type: ValidateOutputsAction
""")
        invocation_id = self.workflow_populator.invoke_workflow_and_assert_ok(
            workflow_id,
            history_id=history_id,
            inputs={"regions": {"src": "hda", "id": dataset["id"]}},
            inputs_by="name",
        )
        invocation = self.workflow_populator.wait_for_invocation_and_completion(invocation_id)

        output = self.dataset_populator.get_history_dataset_details(
            history_id, dataset_id=invocation["outputs"]["result"]["id"]
        )
        assert output["extension"] == "interval.c4gh"
        # Validation would read the decrypted data, encrypted outputs can't be validated.
        assert (output["validated_state"], output["validated_state_message"]) == ("unknown", None)
        assert self._decrypted_content(history_id, output) == plaintext

    def test_unauthorized_input_is_refused_before_any_service_call(self, history_id):
        dataset, _ = self._upload_encrypted(history_id, PLAINTEXT_1)
        response = self._run_cat(history_id, dataset)
        self._assert_status_code_is(response, 400)
        assert "not authorized to decrypt" in response.json()["err_msg"]
        assert self.service.requests == []

    def test_unauthorized_input_is_refused_through_tool_requests(self, history_id):
        # The tool form submits through tool requests, which create jobs asynchronously.
        dataset, _ = self._upload_encrypted(history_id, PLAINTEXT_1)
        response = self.dataset_populator.tool_request_raw(
            "cat", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        self._assert_status_code_is(response, 200)
        tool_request_id = response.json()["tool_request_id"]
        assert not self.dataset_populator.wait_on_tool_request(tool_request_id)
        tool_request = self.dataset_populator.get_tool_request(tool_request_id)
        assert tool_request["state"] == "failed", tool_request
        assert "not authorized to decrypt" in tool_request["state_message"]["err_msg"]
        assert self.service.requests == []

    def test_shared_copy_is_refused_before_any_service_call(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        self.dataset_populator.make_public(history_id)
        with self._different_user("crypt4gh_recipient@bx.psu.edu"):
            recipient_history_id = self.dataset_populator.new_history()
            copy = self._post(
                f"histories/{recipient_history_id}/contents",
                {"source": "hda", "content": dataset["id"], "type": "dataset"},
                json=True,
            ).json()
            # Running on the shared dataset directly or on a copy is refused alike.
            for target in (dataset, copy):
                response = self._run_cat(recipient_history_id, target)
                self._assert_status_code_is(response, 400)
        assert self.service.requests == []

    def test_keypair_meeting_the_key_service_minimum_is_used_whatever_the_walltime(self, history_id):
        dataset, encrypted = self._upload_encrypted(history_id, PLAINTEXT_1)
        # Expires before a job hitting the 48h walltime would end, the key service recrypts outputs until it expires.
        self._authorize(dataset["id"], encrypted, expires_in=timedelta(hours=30))

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))

        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1
        assert self._ready(output["id"])

    def test_jobs_fail_before_the_tool_runs_once_less_than_the_key_service_minimum_is_left(self, history_id):
        dataset, encrypted = self._upload_encrypted(history_id, PLAINTEXT_1)
        self._authorize(dataset["id"], encrypted, expires_in=timedelta(hours=30))
        # E.g. the administrator raised it after the user authorized the dataset.
        self.service.min_remaining = timedelta(days=2)

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))

        assert job["state"] == "error"
        assert "The compute key of this dataset has expired or expires too soon" in output["misc_info"]
        assert self.service.routes_called() == ["recrypt_header_to_job_key"]

    def test_keypair_of_a_key_service_without_minimum_expiring_before_a_job_could_finish_is_refused(self, history_id):
        self.service.min_remaining = None
        dataset, encrypted = self._upload_encrypted(history_id, PLAINTEXT_1)
        # Accepted by the key service right now, but expires before a job hitting the 48h walltime would be done.
        response = self._authorize(dataset["id"], encrypted, expires_in=timedelta(hours=30), status_code=400)

        assert "expires too soon for jobs to use it" in response.json()["err_msg"]
        response = self._run_cat(history_id, dataset)
        self._assert_status_code_is(response, 400)
        assert "not authorized to decrypt" in response.json()["err_msg"]
        assert self.service.requests == []

    def test_failed_decryption_fails_the_job_before_the_tool_runs(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        self.service.failures["recrypt_header_to_job_key"] = [422]

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))

        assert job["state"] == "error"
        assert (
            "Galaxy failed to prepare this job, so the tool was not run: Could not decrypt the protected inputs"
            in output["misc_info"]
        )
        assert "could not open the header" in output["misc_info"]
        assert self.service.routes_called() == ["recrypt_header_to_job_key"]

    def test_explicitly_encrypted_inputs_are_not_decrypted(self, history_id):
        # No authorization needed, the tool reads the encrypted file.
        dataset, _ = self._upload_encrypted(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_encrypted_input", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)
        assert job["state"] == "ok", job
        content = self.dataset_populator.get_history_dataset_content(history_id, dataset=output)
        assert content == "crypt4gh"
        assert self.service.requests == []
        # Not a protected job, regular cleanup rules apply.
        assert self._job_directory_exists(job["id"])


class TestCrypt4GHRemoteToolEvaluationIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["tool_evaluation_strategy"] = "remote"

    def test_authorized_job_outputs_are_encrypted_for_the_user(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1

    def test_tools_read_the_indexes_of_decrypted_bam_inputs(self, history_id):
        self._check_tools_read_bam_indexes(history_id)


@integration_util.skip_unless_docker()
class TestCrypt4GHContainerizedToolIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        job_config = cls._job_config()
        # Uploads stay on the host, only the tools run in a container.
        cls._run_in_docker(job_config, "local", "cat", "crypt4gh_read_job_configs")
        config["job_config"] = job_config

    def test_containerized_tool_reads_decrypted_inputs(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert job["state"] == "ok", job
        assert self._decrypted_content(history_id, output) == PLAINTEXT_1

    def test_containerized_tool_can_not_read_the_protection_plan(self, history_id):
        self._check_tool_can_not_read_the_protection_plan(history_id)


class TestCrypt4GHUnsafeDestinationIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["outputs_to_working_directory"] = False

    def test_destination_that_cannot_protect_outputs_is_refused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert job["state"] == "error"
        assert "tools must write outputs into the job directory" in output["misc_info"]
        assert self.service.requests == []


class TestCrypt4GHExternalMetadataDestinationIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # Metadata, and so output encryption, would run on the Galaxy server after the job.
        config["job_config"] = cls._job_config(embed_metadata_in_job=False)

    def test_destination_collecting_metadata_after_the_job_is_refused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert job["state"] == "error"
        assert "metadata must be collected within the job" in output["misc_info"]
        assert self.service.requests == []


class TestCrypt4GHLiveToolOutputDestinationIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # The API would serve the tool's output while it runs.
        config["job_config"] = cls._job_config(live_tool_output_reporting=True)

    def test_destination_reporting_live_tool_output_is_refused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))
        assert job["state"] == "error"
        assert "live_tool_output_reporting must be disabled" in output["misc_info"]
        assert self.service.requests == []


class TestCrypt4GHMetadataRetryIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        # Galaxy's default: failed metadata is collected again on the Galaxy server.
        config["retry_metadata_internally"] = True

    def test_outputs_failing_to_be_encrypted_are_purged(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        self.service.failures["recrypt_header_to_user_key"] = [422]

        job, output = self._wait_for_job(history_id, self._run_cat(history_id, dataset))

        assert job["state"] == "error"
        assert output["purged"], output
        response = self._get(f"datasets/{output['id']}/display")
        assert PLAINTEXT_1.decode() not in response.text


class TestCrypt4GHJobLimitsIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["job_config"] = cls._job_config(limits=[{"type": "output_size", "value": "10"}])

    def test_outputs_of_jobs_failed_while_running_are_not_stored(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "crypt4gh_write_and_wait", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )

        job, output = self._wait_for_job(history_id, response)

        assert job["state"] == "error"
        assert "grew too large" in output["misc_info"]
        response = self._get(f"datasets/{output['id']}/display")
        assert PLAINTEXT_1.decode() not in response.text


class TestCrypt4GHTaskSplittingIntegration(BaseCrypt4GHExecutionIntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["use_tasked_jobs"] = True

    def test_jobs_that_would_be_split_into_tasks_are_refused(self, history_id):
        dataset = self._upload_authorized(history_id, PLAINTEXT_1)
        response = self.dataset_populator.run_tool_raw(
            "parallelism", {"input1": {"src": "hda", "id": dataset["id"]}}, history_id
        )
        job, output = self._wait_for_job(history_id, response)
        assert job["state"] == "error"
        assert "jobs can't be split into tasks" in output["misc_info"]
        assert self.service.requests == []
