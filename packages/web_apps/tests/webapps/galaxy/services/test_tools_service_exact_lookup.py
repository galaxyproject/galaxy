from typing import (
    Any,
    cast,
)
from unittest.mock import MagicMock

import pytest

from galaxy import exceptions
from galaxy.app_unittest_utils.toolbox_support import BaseToolBoxTestCase
from galaxy.webapps.galaxy.services.tools import ToolsService


class TestToolsServiceExactLookup(BaseToolBoxTestCase):
    def test_tools_service_exact_lookup(self):
        self._init_tool()
        self._setup_two_versions_in_config(section=False)
        self._setup_two_versions()
        service = ToolsService(
            config=self.app.config,
            toolbox_search=cast(Any, None),
            security=self.app.security,
            history_manager=cast(Any, None),
        )
        trans = cast(Any, MagicMock(app=MagicMock(toolbox=self.toolbox)))
        guid = "github.com/galaxyproject/example/test_tool/"

        def exact_version(tool_id, tool_version=None):
            return service._get_tool(trans, tool_id, tool_version=tool_version, exact=True).version

        assert exact_version("test_tool", "0.1") == "0.1"
        assert exact_version("test_tool") == "0.2"
        assert exact_version(f"{guid}0.1") == "0.1"
        assert exact_version(f"{guid}0.1", "0.1") == "0.1"
        assert exact_version(guid.rstrip("/"), "0.1") == "0.1"
        assert exact_version(guid.rstrip("/")) == "0.2"
        for tool_id, tool_version in [
            ("test_tool", "0.3"),
            (f"{guid}0.3", None),
            (f"{guid}0.1", "0.2"),
            (guid.rstrip("/"), "0.3"),
        ]:
            with pytest.raises(exceptions.ObjectNotFound):
                exact_version(tool_id, tool_version)
