"""Integration tests for outputs_to_working_directory with extended metadata set in a Celery task."""

from galaxy_test.driver import integration_util


class TestExtendedCeleryMetadataOutputsToWorkingDirIntegration(integration_util.IntegrationTestCase):
    """Extra files are written to the job directory and the metadata task has to collect them from there."""

    framework_tool_and_types = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["metadata_strategy"] = "extended_celery"
        config["object_store_store_by"] = "uuid"
        config["outputs_to_working_directory"] = True
        config["retry_metadata_internally"] = False

    def test_precreate_directory_from_work_dir(self):
        self._run_tool_test("create_directory_index")

    def test_zarr_store_in_wrapper_folder(self):
        self._run_tool_test("zarr_store_in_wrapper_folder")

    def test_composite_output(self):
        self._run_tool_test("composite_output")

    def test_composite_output_tests(self):
        self._run_tool_test("composite_output_tests")

    def test_output_without_extra_files(self):
        self._run_tool_test("output_format")

    def test_version_command(self):
        self._run_tool_test("version_command_plain")


class TestExtendedCeleryMetadataOutputsToWorkingDirStoreByIdIntegration(
    TestExtendedCeleryMetadataOutputsToWorkingDirIntegration
):
    """The job directory names extra files by uuid, the object store by id."""

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["object_store_store_by"] = "id"
