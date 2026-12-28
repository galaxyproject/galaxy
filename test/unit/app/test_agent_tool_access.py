"""Agents only describe tools the requesting user may access, as the tools API does."""

import asyncio
from typing import Any

import pytest

pydantic_ai = pytest.importorskip("pydantic_ai")
from pydantic_ai.models.test import TestModel  # noqa: E402

from galaxy.agents import GalaxyAgentDependencies  # noqa: E402
from galaxy.agents.registry import AgentRegistry  # noqa: E402
from galaxy.agents.tools import ToolRecommendationAgent  # noqa: E402
from galaxy.app_unittest_utils.toolbox_support import BaseToolBoxTestCase  # noqa: E402
from galaxy.model import User  # noqa: E402
from galaxy.work.context import WorkRequestContext  # noqa: E402

ADMIN_EMAIL = "admin@example.org"
USER_EMAIL = "user@example.org"
REGULAR_TOOL_ID = "regular_tool"
ADMIN_ONLY_TOOL_ID = "admin_only_data_manager"

# Data manager tools may only be accessed by admins.
ADMIN_ONLY_TOOL_CONTENTS = """<tool id="${tool_id}" name="Admin Only Data Manager" version="$version" tool_type="manage_data" profile="$profile">
    <command>echo "$admin_only_param" &gt; $out_file</command>
    <inputs>
        <param type="text" name="admin_only_param" value="" />
    </inputs>
    <outputs>
        <data name="out_file" format="data_manager_json" />
    </outputs>
</tool>
"""


class TestToolRecommendationAgentToolAccess(BaseToolBoxTestCase):
    def setUp(self):
        super().setUp()
        self.app.config.admin_users_list = [ADMIN_EMAIL]
        self._init_tool(filename="tool.xml", tool_id=REGULAR_TOOL_ID)
        self._init_tool(ADMIN_ONLY_TOOL_CONTENTS, filename="data_manager.xml", tool_id=ADMIN_ONLY_TOOL_ID)
        self._add_config("""<toolbox><tool file="tool.xml" /><tool file="data_manager.xml" /></toolbox>""")

    def _get_tool_details(self, email: str, tool_id: str) -> dict[str, Any]:
        user = User(email=email, username=email.split("@")[0])
        deps = GalaxyAgentDependencies(
            trans=WorkRequestContext(app=self.app, user=user),
            user=user,
            config=self.app.config,
            get_agent=AgentRegistry().get_agent,
            toolbox=self.toolbox,
            model_factory=TestModel,
        )
        return asyncio.run(ToolRecommendationAgent(deps).get_tool_details(tool_id))

    def test_regular_tool_details(self):
        details = self._get_tool_details(USER_EMAIL, REGULAR_TOOL_ID)
        assert details["name"] == "Test Tool"
        assert [i["name"] for i in details["inputs"]] == ["param1"]

    def test_admin_only_tool_looks_missing_to_regular_user(self):
        missing = self._get_tool_details(USER_EMAIL, "no_such_tool")
        assert missing == {"id": "no_such_tool", "error": "Tool not found"}
        details = self._get_tool_details(USER_EMAIL, ADMIN_ONLY_TOOL_ID)
        assert details == {"id": ADMIN_ONLY_TOOL_ID, "error": "Tool not found"}

    def test_admin_only_tool_details_for_admin(self):
        details = self._get_tool_details(ADMIN_EMAIL, ADMIN_ONLY_TOOL_ID)
        assert details["name"] == "Admin Only Data Manager"
        assert [i["name"] for i in details["inputs"]] == ["admin_only_param"]
