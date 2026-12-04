import pytest

from galaxy.config import GalaxyAppConfiguration


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, ["*"]),
        ({"user_defined_tool_data_tables": None}, ["*"]),
        ({"user_defined_tool_data_tables": []}, []),
        ({"user_defined_tool_data_tables": ["fasta_indexes"]}, ["fasta_indexes"]),
        # As set through GALAXY_CONFIG_USER_DEFINED_TOOL_DATA_TABLES.
        ({"user_defined_tool_data_tables": "fasta_indexes, bowtie2_indexes"}, ["fasta_indexes", "bowtie2_indexes"]),
        ({"user_defined_tool_data_tables": ""}, []),
    ],
)
def test_user_defined_tool_data_tables(kwargs, expected):
    assert GalaxyAppConfiguration(override_tempdir=False, **kwargs).user_defined_tool_data_tables == expected


@pytest.mark.parametrize(
    "value, expected",
    [(None, []), ([], []), ("fasta_indexes, bowtie2_indexes", ["fasta_indexes", "bowtie2_indexes"])],
)
def test_user_defined_tool_denied_data_tables(value, expected):
    config = GalaxyAppConfiguration(override_tempdir=False, user_defined_tool_denied_data_tables=value)
    assert config.user_defined_tool_denied_data_tables == expected
