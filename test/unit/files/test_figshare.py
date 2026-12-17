"""The figshare file source against figshare.com. Galaxy CI skips it; the integration test uses a fake."""

import os

from galaxy.util.unittest_utils import skip_unless_environ
from ._util import (
    configured_file_sources,
    realize_to_temp_file,
)


@skip_unless_environ("GALAXY_TEST_FIGSHARE")
def test_against_figshare_com():
    """Set GALAXY_TEST_FIGSHARE=1 to run, and GALAXY_TEST_FIGSHARE_TOKEN to also list My items."""
    token = os.environ.get("GALAXY_TEST_FIGSHARE_TOKEN")
    conf = {"type": "figshare", "id": "figshare", "api_url": "https://api.figshare.com/v3"}
    file_sources = configured_file_sources([{**conf, "token": token} if token else conf])
    file_source = file_sources.get_file_source_path("gxfiles://figshare").file_source
    # SIAT-HAR, a public item with a release folder
    assert [entry.name for entry in file_source.list("/33339423")[0]] == ["release"]
    assert any(
        entry.path == "/33339423" for entry in file_source.list("/public", limit=10, offset=0, query="SIAT-HAR")[0]
    )
    # the plugin checks the download against figshare's size and MD5
    csv = realize_to_temp_file(file_sources, "gxfiles://figshare/33339423/files/67854414/a.csv")
    assert csv.startswith("raw_label,canonical_label")
    if token:
        file_source.list("/mine", limit=10, offset=0)
