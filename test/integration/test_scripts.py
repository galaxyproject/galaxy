"""Integration tests for various scripts in scripts/."""

import json
import os
import subprocess
import tempfile

import yaml

from galaxy.util import (
    galaxy_directory,
    unicodify,
)
from galaxy_test.base.populators import (
    DatasetPopulator,
    LibraryPopulator,
)
from galaxy_test.driver import integration_util


class BaseScriptsIntegrationTestCase(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)
        self.config_dir = tempfile.mkdtemp()

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        cls._raw_config = config

    def _scripts_check_argparse_help(self, script):
        # Test imports and argparse response to --help with 0 exit code.
        output = self._scripts_check_output(script, ["--help"])
        # Test -h, --help in printed output message.
        assert "-h, --help" in output

    def _scripts_check_output(self, script, args):
        cwd = galaxy_directory()
        cmd = ["python", os.path.join(cwd, "scripts", script)] + args
        clean_env = {
            "PATH": os.environ.get("PATH", None),
        }  # Don't let testing environment variables interfere with config.
        try:
            return unicodify(subprocess.check_output(cmd, cwd=cwd, env=clean_env))
        except Exception as e:
            if isinstance(e, subprocess.CalledProcessError):
                raise Exception(f"{unicodify(e)}\nOutput was:\n{unicodify(e.output)}")
            raise

    def write_config_file(self):
        config_dir = self.config_dir
        path = os.path.join(config_dir, "galaxy.yml")
        self._test_driver.temp_directories.extend([config_dir])
        config = self._raw_config
        # Update config dict with database_connection, which might be set through env variables
        config["database_connection"] = self._app.config.database_connection
        with open(path, "w") as f:
            yaml.dump({"galaxy": config}, f)

        return path

    def _pgcleanup_check_output(self, extra_args: list[str]) -> str:
        config_file = self.write_config_file()
        output = self._scripts_check_output("cleanup_datasets/pgcleanup.py", ["-c", config_file] + extra_args)
        print(output)
        return output

    def is_purged(self, history_id: str, dataset) -> bool:
        # set wait=False to prevent errored dataset from erroring out
        if isinstance(dataset, str):
            details_response = self.dataset_populator.get_history_dataset_details(
                history_id, dataset_id=dataset, wait=False
            )
        else:
            details_response = self.dataset_populator.get_history_dataset_details(
                history_id, dataset=dataset, wait=False
            )
        return details_response["purged"]


class TestScriptsIntegration(BaseScriptsIntegrationTestCase):
    def test_helper(self):
        script = "helper.py"
        self._scripts_check_argparse_help(script)

        history_id = self.dataset_populator.new_history()
        dataset = self.dataset_populator.new_dataset(history_id, wait=True)
        dataset_id = dataset["id"]
        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file, "--decode-id", dataset_id])
        assert "Decoded " in output

    def test_cleanup(self):
        script = "cleanup_datasets/cleanup_datasets.py"
        self._scripts_check_argparse_help(script)

        history_id = self.dataset_populator.new_history()
        delete_response = self.dataset_populator._delete(f"histories/{history_id}")
        assert delete_response.status_code == 200
        assert delete_response.json()["purged"] is False
        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file, "--days", "0", "--purge_histories"])
        print(output)
        history_response = self.dataset_populator._get(f"histories/{history_id}")
        assert history_response.status_code == 200
        assert history_response.json()["purged"] is True, history_response.json()

    def test_cleanup_purged_folder_dataset_cannot_be_undeleted(self):
        script = "cleanup_datasets/cleanup_datasets.py"
        library_populator = LibraryPopulator(self.galaxy_interactor)
        library, folder_id = library_populator.new_folder_with_item_permissions("CleanupPurgedFolder")
        item = {"src": "pasted", "paste_content": "1 2 3", "ext": "txt", "name": "a.txt"}
        library_populator.fetch_to_folder(folder_id, [item])
        library_dataset = library_populator.get_library_contents_with_path(library["id"], "/New Folder/a.txt")
        delete_response = self.dataset_populator._delete(f"folders/{folder_id}")
        assert delete_response.status_code == 200
        config_file = self.write_config_file()
        for option in ("--purge_folders", "--purge_datasets"):
            self._scripts_check_output(script, ["-c", config_file, "--days", "0", "-r", option])

        undelete_response = self.dataset_populator._delete(f"libraries/datasets/{library_dataset['id']}?undelete=true")
        assert undelete_response.status_code == 400, undelete_response.text
        assert "permanently deleted" in undelete_response.json()["err_msg"]

    def test_admin_cleanup_datasets(self):
        script = "cleanup_datasets/admin_cleanup_datasets.py"
        self._scripts_check_argparse_help(script)

    def test_set_user_disk_usage(self):
        script = "set_user_disk_usage.py"
        self._scripts_check_argparse_help(script)

        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, wait=True)
        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file])
        # verify the script runs to completion without crashing
        assert "100% complete" in output, output

    def test_set_dataset_sizes(self):
        script = "set_dataset_sizes.py"
        self._scripts_check_argparse_help(script)

        # TODO: change the size of the dataset and verify this works.
        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, wait=True)
        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file])
        # verify the script runs to completion without crashing
        assert "Completed 100%" in output, output

    def test_populate_uuid(self):
        script = "cleanup_datasets/populate_uuid.py"
        self._scripts_check_argparse_help(script)

        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, wait=True)
        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file])
        assert "Complete" in output

    def test_grt_export(self):
        script = "grt/export.py"
        self._scripts_check_argparse_help(script)

        history_id = self.dataset_populator.new_history()
        self.dataset_populator.new_dataset(history_id, wait=True)
        config_file = self.write_config_file()
        grt_config_file = os.path.join(self.config_dir, "grt.yml")
        with open(grt_config_file, "w") as f:
            yaml.dump({"grt": {"share_toolbox": True}, "sanitization": {"tools": []}, "tool_params": {}}, f)
        self._scripts_check_output(script, ["-c", config_file, "-g", grt_config_file, "-r", self.config_dir])
        report_files = os.listdir(self.config_dir)
        json_files = [j for j in report_files if j.endswith(".json")]
        assert len(json_files) == 1, f"Expected one json report file in [{json_files}]"
        json_file = os.path.join(self.config_dir, json_files[0])
        with open(json_file) as f:
            export = json.load(f)
        assert export["version"] == 3

    def test_secret_decoder_ring(self):
        script = "secret_decoder_ring.py"
        self._scripts_check_argparse_help(script)

        config_file = self.write_config_file()
        output = self._scripts_check_output(script, ["-c", config_file, "encode", "1"])
        encoded_id = output.strip()

        output = self._scripts_check_output(script, ["-c", config_file, "decode", encoded_id])
        assert output.strip() == "1"

    def test_galaxy_main(self):
        self._scripts_check_argparse_help("galaxy-main")

    def test_runtime_stats(self):
        self._skip_unless_postgres()
        self._scripts_check_argparse_help("runtime_stats.py")
