"""Agents only describe tools the requesting user may access, as the tools API does."""

import asyncio
from typing import Any
from unittest.mock import Mock

import pytest

pydantic_ai = pytest.importorskip("pydantic_ai")
from pydantic_ai.models.test import TestModel  # noqa: E402

from galaxy.agents import GalaxyAgentDependencies  # noqa: E402
from galaxy.agents.operations import AgentOperationsManager  # noqa: E402
from galaxy.agents.registry import AgentRegistry  # noqa: E402
from galaxy.agents.tools import (  # noqa: E402
    SimplifiedToolRecommendationResult,
    ToolRecommendationAgent,
)
from galaxy.app_unittest_utils.toolbox_support import BaseToolBoxTestCase  # noqa: E402
from galaxy.config import GalaxyAppConfiguration  # noqa: E402
from galaxy.model import User  # noqa: E402
from galaxy.tools.search import ToolBoxSearch  # noqa: E402
from galaxy.work.context import SessionRequestContext  # noqa: E402

ADMIN_EMAIL = "admin@example.org"
USER_EMAIL = "user@example.org"
REGULAR_TOOL_ID = "regular_tool"
ADMIN_ONLY_TOOL_ID = "admin_only_data_manager"
ADMIN_ONLY_TOOL_NAME = "Admin Only Data Manager"
NOT_INSTALLED = "does not appear to be installed"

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


class AllToolsSearch(ToolBoxSearch):
    """Search that matches every tool, including the ones the real index leaves out."""

    def __init__(self) -> None:
        pass

    def search(self, q: str, panel_view: str, config: GalaxyAppConfiguration) -> list[str]:
        return [REGULAR_TOOL_ID, ADMIN_ONLY_TOOL_ID]


class TestToolRecommendationAgentToolAccess(BaseToolBoxTestCase):
    def setUp(self):
        super().setUp()
        self.app.config.admin_users_list = [ADMIN_EMAIL]
        self._init_tool(filename="tool.xml", tool_id=REGULAR_TOOL_ID)
        self._init_tool(ADMIN_ONLY_TOOL_CONTENTS, filename="data_manager.xml", tool_id=ADMIN_ONLY_TOOL_ID)
        self._add_config("""<toolbox>
    <section id="regular" name="Regular Tools"><tool file="tool.xml" /></section>
    <section id="admin_only" name="Admin Only Tools"><tool file="data_manager.xml" /></section>
</toolbox>""")
        self.app.toolbox_search = AllToolsSearch()

    def _trans(self, user: User) -> SessionRequestContext:
        return SessionRequestContext(app=self.app, user=user, request=Mock(), response=Mock())

    def _agent(self, email: str) -> ToolRecommendationAgent:
        user = User(email=email, username=email.split("@")[0])
        deps = GalaxyAgentDependencies(
            trans=self._trans(user),
            user=user,
            config=self.app.config,
            get_agent=AgentRegistry().get_agent,
            toolbox=self.toolbox,
            model_factory=TestModel,
        )
        return ToolRecommendationAgent(deps)

    def _get_tool_details(self, email: str, tool_id: str) -> dict[str, Any]:
        return asyncio.run(self._agent(email).get_tool_details(tool_id))

    def _search_tools(self, email: str) -> list[str]:
        return [tool["id"] for tool in asyncio.run(self._agent(email).search_tools("tool"))]

    def _get_tool_categories(self, email: str) -> list[str]:
        return asyncio.run(self._agent(email).get_tool_categories())

    def _recommend(self, email: str, tool_id: str, name: str | None = "Recommended") -> tuple[str, list[str]]:
        agent = self._agent(email)
        tool: dict[str, Any] = {"id": tool_id, "name": name} if name else {"id": tool_id}
        recommendation = SimplifiedToolRecommendationResult(primary_tools=[tool], confidence="high", reasoning="")
        content = agent._format_recommendation_response(recommendation)
        suggested_tool_ids = [s.parameters["tool_id"] for s in agent._create_suggestions(recommendation)]
        return content, suggested_tool_ids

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

    def test_regular_tool_is_suggested(self):
        content, suggested_tool_ids = self._recommend(USER_EMAIL, REGULAR_TOOL_ID)
        assert NOT_INSTALLED not in content
        assert suggested_tool_ids == [REGULAR_TOOL_ID]

    def test_admin_only_tool_is_not_suggested_to_regular_user(self):
        assert self._recommend(USER_EMAIL, "no_such_tool")[1] == []
        content, suggested_tool_ids = self._recommend(USER_EMAIL, ADMIN_ONLY_TOOL_ID)
        assert NOT_INSTALLED in content
        assert suggested_tool_ids == []

    def test_admin_only_tool_is_not_named_to_regular_user(self):
        # The model often returns only the id of a tool, the name then comes from the toolbox.
        content, _ = self._recommend(USER_EMAIL, ADMIN_ONLY_TOOL_ID, name=None)
        assert ADMIN_ONLY_TOOL_NAME not in content
        assert ADMIN_ONLY_TOOL_ID in content
        content, _ = self._recommend(ADMIN_EMAIL, ADMIN_ONLY_TOOL_ID, name=None)
        assert ADMIN_ONLY_TOOL_NAME in content

    def test_admin_only_tool_is_suggested_to_admin(self):
        content, suggested_tool_ids = self._recommend(ADMIN_EMAIL, ADMIN_ONLY_TOOL_ID)
        assert NOT_INSTALLED not in content
        assert suggested_tool_ids == [ADMIN_ONLY_TOOL_ID]

    def test_search_leaves_out_admin_only_tool_for_regular_user(self):
        assert self._search_tools(USER_EMAIL) == [REGULAR_TOOL_ID]
        assert self._search_tools(ADMIN_EMAIL) == [REGULAR_TOOL_ID, ADMIN_ONLY_TOOL_ID]

    def test_categories_leave_out_admin_only_section_for_regular_user(self):
        assert self._get_tool_categories(USER_EMAIL) == ["Regular Tools"]
        assert self._get_tool_categories(ADMIN_EMAIL) == ["Admin Only Tools", "Regular Tools"]

    def _operations(self, email: str) -> AgentOperationsManager:
        user = User(email=email, username=email.split("@")[0])
        # The test case builds the toolbox, and hands it to the app, on first use.
        assert self.toolbox
        return AgentOperationsManager(app=self.app, trans=self._trans(user))

    def test_operations_treat_admin_only_tool_as_missing_for_regular_user(self):
        operations = self._operations(USER_EMAIL)
        assert operations.get_tool_details(REGULAR_TOOL_ID)["name"] == "Test Tool"
        for lookup in (operations.get_tool_details, operations.get_tool_citations, operations.get_tool_run_examples):
            with pytest.raises(ValueError, match="not found"):
                lookup(ADMIN_ONLY_TOOL_ID)
        assert [tool["id"] for tool in operations.search_tools("tool")["tools"]] == [REGULAR_TOOL_ID]
        by_keywords = operations.search_tools_by_keywords(["tool"])
        assert [tool["id"] for tool in by_keywords["tools"]] == [REGULAR_TOOL_ID]

    def test_operations_describe_admin_only_tool_to_admin(self):
        operations = self._operations(ADMIN_EMAIL)
        assert operations.get_tool_details(ADMIN_ONLY_TOOL_ID)["name"] == "Admin Only Data Manager"
        found = [tool["id"] for tool in operations.search_tools("tool")["tools"]]
        assert found == [REGULAR_TOOL_ID, ADMIN_ONLY_TOOL_ID]
