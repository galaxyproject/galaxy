import json
from typing import Any
from uuid import uuid4

import yaml
from sqlalchemy import select

from galaxy import (
    exceptions,
    model,
)
from galaxy.app_unittest_utils.toolbox_support import BaseToolBoxTestCase
from galaxy.managers.tools import DynamicToolManager
from galaxy.tool_util.deps.image_references import ContainerAllowlist
from galaxy.tool_util_models import UserToolSource
from galaxy.tool_util_models.dynamic_tool_models import (
    DynamicToolCreatePayload,
    DynamicUnprivilegedToolCreatePayload,
)

VALID_TOOL = yaml.safe_load("""
class: GalaxyUserTool
id: cat_user_tool
name: Cat user tool
version: "1.0.0"
container: quay.io/biocontainers/coreutils:9.5
shell_command: cat '$(inputs.input.path)' > output.txt
inputs:
  - type: data
    name: input
    format: txt
outputs:
  - type: data
    name: output
    from_work_dir: output.txt
""")
UNTERMINATED_COMMAND = 'n="$(wc -l < "$INPUT)"\ncat out.txt > output.txt\n'  # line 1, column 4
UNTERMINATED_SCRIPT = 'echo ok\necho "$(date"\n'  # line 2, column 7


class TestDynamicToolManager(BaseToolBoxTestCase):
    def setUp(self):
        super().setUp()
        # Initialize toolbox
        assert self.toolbox
        self.dynamic_tool_manager = DynamicToolManager(self.app)
        self.app.config.enable_beta_tool_formats = True

    def test_create_tool(self):
        tool_version = "0.1"
        payload = DynamicToolCreatePayload(
            representation={
                "class": "GalaxyTool",
                "name": "Test Tool",
                "version": tool_version,
                "shell_command": "echo 42",
            }
        )
        dynamic_tool = self.dynamic_tool_manager.create_tool(payload)
        assert dynamic_tool.active
        assert dynamic_tool.public
        assert dynamic_tool.tool_format == "GalaxyTool"
        assert dynamic_tool.tool_version == tool_version

    def test_create_tool_no_version(self):
        payload = DynamicToolCreatePayload(
            representation={"class": "GalaxyTool", "name": "Test Tool", "shell_command": "echo 42"}
        )
        with self.assertRaises(ValueError):
            self.dynamic_tool_manager.create_tool(payload)

    def test_create_tool_requires_beta_tool_formats(self):
        self.app.config.enable_beta_tool_formats = False
        payload = DynamicToolCreatePayload(
            representation={
                "class": "GalaxyTool",
                "name": "Test Tool",
                "version": "0.1",
                "shell_command": "echo 42",
            }
        )
        with self.assertRaises(exceptions.ConfigDoesNotAllowException):
            self.dynamic_tool_manager.create_tool(payload)

    def _user_without_execute_role(self):
        user = model.User(email="udt-no-role@galaxyproject.org", password="mockpass")
        session = self.app.model.session
        session.add(user)
        session.commit()
        return user

    def _user_with_execute_role(self) -> model.User:
        session = self.app.model.session
        user = model.User(email=f"udt-{uuid4().hex}@galaxyproject.org", password="mockpass")
        role = model.Role(name=f"udt_{uuid4().hex[:8]}", description="udt", type=model.Role.types.USER_TOOL_EXECUTE)
        session.add_all([user, role, model.UserRoleAssociation(user, role)])
        session.commit()
        return user

    def _save(self, user: model.User, **overrides: Any) -> model.DynamicTool:
        payload = DynamicUnprivilegedToolCreatePayload(representation=UserToolSource(**{**VALID_TOOL, **overrides}))
        return self.dynamic_tool_manager.create_unprivileged_tool(user, payload)

    def test_unprivileged_tools_require_execute_role_by_default(self):
        user = self._user_without_execute_role()
        with self.assertRaises(exceptions.InsufficientPermissionsException):
            self.dynamic_tool_manager.ensure_can_use_unprivileged_tool(user)

    def test_allow_user_defined_tools_for_all_users(self):
        self.app.config.allow_user_defined_tools_for_all_users = True
        user = self._user_without_execute_role()
        self.dynamic_tool_manager.ensure_can_use_unprivileged_tool(user)

    def test_allow_user_defined_tools_for_all_users_still_refuses_anonymous(self):
        self.app.config.allow_user_defined_tools_for_all_users = True
        with self.assertRaises(exceptions.InsufficientPermissionsException):
            self.dynamic_tool_manager.ensure_can_use_unprivileged_tool(None)

    def test_validate_unprivileged_tool_requires_beta_tool_formats(self):
        self.app.config.enable_beta_tool_formats = False
        self.app.config.allow_user_defined_tools_for_all_users = True
        with self.assertRaises(exceptions.ConfigDoesNotAllowException):
            self.dynamic_tool_manager.validate_unprivileged_tool(self._user_without_execute_role(), {})

    def test_validate_unprivileged_tool_requires_execute_role(self):
        with self.assertRaises(exceptions.InsufficientPermissionsException):
            self.dynamic_tool_manager.validate_unprivileged_tool(self._user_without_execute_role(), {})

    def test_validate_unprivileged_tool_uses_the_allowlist_and_stores_nothing(self):
        self.app.config.allow_user_defined_tools_for_all_users = True
        user = self._user_without_execute_role()
        session = self.app.model.session
        stored_before = session.scalars(select(model.DynamicTool)).all()
        clean = self.dynamic_tool_manager.validate_unprivileged_tool(user, dict(VALID_TOOL))
        assert (clean.stage, clean.problems, clean.not_run) == ("rest", [], [])
        off_list = self.dynamic_tool_manager.validate_unprivileged_tool(user, {**VALID_TOOL, "container": "busybox"})
        assert [(p.check, p.path) for p in off_list.problems] == [("container_allowlist", ["container"])]
        assert off_list.not_run == []
        # A tool save would have accepted was checked, and still nothing was written.
        assert session.scalars(select(model.DynamicTool)).all() == stored_before

    def test_create_unprivileged_tool_still_accepts_a_clean_tool(self):
        dynamic_tool = self._save(self._user_with_execute_role())
        assert dynamic_tool.tool_format == "GalaxyUserTool" and not dynamic_tool.public
        assert dynamic_tool.value is not None
        assert dynamic_tool.value["container"] == VALID_TOOL["container"]

    def test_create_unprivileged_tool_reports_every_problem_at_once(self):
        user = self._user_with_execute_role()
        with self.assertRaises(exceptions.RequestParameterInvalidException) as raised:
            self._save(
                user,
                container="busybox",
                shell_command=UNTERMINATED_COMMAND,
                configfiles=[{"filename": "script.sh", "content": UNTERMINATED_SCRIPT}],
            )
        error = raised.value
        assert (error.status_code, error.err_code.code) == (400, 400008)
        problems = error.extra_error_info["problems"]
        assert [(p["check"], p["path"]) for p in problems] == [
            ("container_allowlist", ["container"]),
            ("templates", ["shell_command"]),
            ("templates", ["configfiles", 0, "content"]),
        ]
        assert (problems[1]["line"], problems[1]["column"]) == (1, 4)
        assert error.err_msg == "; ".join(p["message"] for p in problems)
        assert "Container 'busybox' is not allowed" in error.err_msg
        json.dumps(error.extra_error_info)
        assert list(self.dynamic_tool_manager.list_unprivileged_tools(user)) == []

    def test_create_unprivileged_tool_still_refuses_a_lint_warning(self):
        # Under the default allow-list this container would fail that check as well.
        self.dynamic_tool_manager.container_allowlist = ContainerAllowlist(["*"])
        with self.assertRaises(exceptions.RequestParameterInvalidException) as raised:
            self._save(self._user_with_execute_role(), container="totally bogus value")
        (problem,) = raised.value.extra_error_info["problems"]
        assert (problem["check"], problem["severity"], problem["code"]) == ("lint", "warning", "ContainerImageShape")
        assert raised.value.err_msg == problem["message"]

    def test_create_unprivileged_tool_does_not_run_the_agents_script_check(self):
        # A script the command names may ship inside the container, so save must keep accepting this.
        dynamic_tool = self._save(
            self._user_with_execute_role(), shell_command="Rscript boxplot.R '$(inputs.input.path)' > output.txt"
        )
        assert dynamic_tool.value is not None
        assert dynamic_tool.value["shell_command"].startswith("Rscript boxplot.R")
