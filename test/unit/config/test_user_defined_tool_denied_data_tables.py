import pytest

from galaxy.config import GalaxyAppConfiguration


@pytest.mark.parametrize(
    "value, expected",
    [
        (None, []),
        ([], []),
        (["*"], ["*"]),
        # As set through GALAXY_CONFIG_USER_DEFINED_TOOL_DENIED_DATA_TABLES.
        ("fasta_indexes, bowtie2_indexes", ["fasta_indexes", "bowtie2_indexes"]),
        ("", []),
    ],
)
def test_user_defined_tool_denied_data_tables(value, expected):
    config = GalaxyAppConfiguration(override_tempdir=False, user_defined_tool_denied_data_tables=value)
    assert config.user_defined_tool_denied_data_tables == expected
