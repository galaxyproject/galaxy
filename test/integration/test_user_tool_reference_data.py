"""Integration tests for reference data on a Galaxy that restricts which tables user-defined tools read."""

from galaxy.tool_util_models import UserToolSource
from galaxy_test.base.api_asserts import (
    assert_error_message_contains,
    assert_status_code_is,
)
from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver import integration_util

# testalpha isn't marked user_accessible, so denying it in galaxy.yml closes it.
TOOL_READING_TESTALPHA = {
    "class": "GalaxyUserTool",
    "id": "reference_data_tool",
    "version": "1.0.0",
    "name": "reference_data_tool",
    "container": "busybox",
    "shell_command": "echo '$(inputs.reference.basename) $(inputs.reference.metadata.name)' > output.txt",
    "inputs": [{"name": "reference", "type": "reference_data", "table": "testalpha"}],
    "outputs": [{"name": "output", "type": "data", "format": "txt", "from_work_dir": "output.txt"}],
}


# Neither denied nor marked user_accessible, so it stays open.
TOOL_READING_TESTBETA = {
    **TOOL_READING_TESTALPHA,
    "id": "testbeta_reference_data_tool",
    "shell_command": "echo '$(inputs.reference.basename) $(inputs.reference.source.value)' > output.txt",
    "inputs": [{"name": "reference", "type": "reference_data", "table": "testbeta"}],
}

# test_fasta_indexes is marked user_accessible, so no deny list closes it.
TOOL_READING_TEST_FASTA_INDEXES = {
    **TOOL_READING_TESTALPHA,
    "id": "fasta_indexes_reference_data_tool",
    "inputs": [{"name": "reference", "type": "reference_data", "table": "test_fasta_indexes"}],
}


def _offered_values(dataset_populator: DatasetPopulator, representation, history_id: str) -> list[str]:
    build = dataset_populator.build_unprivileged_tool(UserToolSource(**representation), history_id=history_id)
    return [option[1] for option in build["inputs"][0]["options"]]


class TestUserToolReferenceDataRestrictedTables(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_defined_tool_denied_data_tables"] = ["testalpha"]

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_user_tool_is_offered_nothing_from_a_closed_table(self):
        with (
            self.dataset_populator.test_history() as history_id,
            self.dataset_populator.user_tool_execute_permissions(),
        ):
            build = self.dataset_populator.build_unprivileged_tool(
                UserToolSource(**TOOL_READING_TESTALPHA), history_id=history_id
            )
            assert build["inputs"][0]["options"] == []
            dynamic_tool = self.dataset_populator.create_unprivileged_tool(UserToolSource(**TOOL_READING_TESTALPHA))
            response = self.dataset_populator.run_tool_raw(
                None, {"reference": "data1"}, history_id, tool_uuid=dynamic_tool["uuid"]
            )
            assert_status_code_is(response, 400)
            assert_error_message_contains(response, "Parameter 'reference'")

    def test_user_tool_reads_a_table_the_deny_list_does_not_name(self):
        with (
            self.dataset_populator.test_history() as history_id,
            self.dataset_populator.user_tool_execute_permissions(),
        ):
            dynamic_tool = self.dataset_populator.create_unprivileged_tool(UserToolSource(**TOOL_READING_TESTBETA))
            response = self.dataset_populator.run_tool_raw(
                None, {"reference": "newvalue"}, history_id, tool_uuid=dynamic_tool["uuid"]
            )
            assert_status_code_is(response, 200)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            output_content = self.dataset_populator.get_history_dataset_content(history_id)
            assert output_content == "entry.txt newvalue\n"

    def test_admin_yaml_tool_reads_a_table_closed_to_user_tools(self):
        dynamic_tool = self.dataset_populator.create_tool(
            {**TOOL_READING_TESTALPHA, "class": "GalaxyTool", "id": "admin_reference_data_tool"}
        )
        with self.dataset_populator.test_history() as history_id:
            response = self.dataset_populator.run_tool_raw(
                None, {"reference": "data2"}, history_id, tool_uuid=dynamic_tool["uuid"]
            )
            assert_status_code_is(response, 200)
            self.dataset_populator.wait_for_history(history_id, assert_ok=True)
            output_content = self.dataset_populator.get_history_dataset_content(history_id)
            assert output_content == "entry.txt data2name\n"


class TestUserToolReferenceDataAllTablesDenied(integration_util.IntegrationTestCase):
    dataset_populator: DatasetPopulator

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_defined_tool_denied_data_tables"] = ["*"]

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_only_tables_marked_user_accessible_stay_open(self):
        with (
            self.dataset_populator.test_history() as history_id,
            self.dataset_populator.user_tool_execute_permissions(),
        ):
            assert _offered_values(self.dataset_populator, TOOL_READING_TEST_FASTA_INDEXES, history_id) == [
                "hg19_value",
                "hg18_value",
                "mm10_value",
            ]
            assert _offered_values(self.dataset_populator, TOOL_READING_TESTBETA, history_id) == []
