from typing import Any

import pytest

from galaxy.files.sources.ckan import resource_to_remote_file


@pytest.mark.parametrize(
    "resource, expected_size",
    [
        ({"id": "1"}, None),
        ({"id": "1", "size": None}, None),
        ({"id": "1", "size": ""}, None),
        ({"id": "1", "size": 0}, 0),
        ({"id": "1", "size": "2048"}, 2048),
    ],
)
def test_ckan_resources_without_a_size_have_unknown_size(resource: dict[str, Any], expected_size):
    remote_file = resource_to_remote_file(resource, uri="gxfiles://ckan/dataset/1", path="/dataset/1")

    assert remote_file.size == expected_size
