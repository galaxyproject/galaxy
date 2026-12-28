"""Integration tests for changes to a user's email address and password."""

import json
import os
import re
from typing import ClassVar

import requests

from galaxy_test.driver import integration_util


class TestUnclaimedAdminEmailIntegration(integration_util.IntegrationTestCase):
    unclaimed_admin_email = "unclaimed-admin@test.gx"
    assigned_admin_email = "assigned-admin@test.gx"

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["admin_users"] = f"{config['admin_users']},{cls.unclaimed_admin_email},{cls.assigned_admin_email}"

    def test_non_admin_cannot_claim_an_admin_email(self):
        email = "admin-claimer@test.gx"
        user = self._setup_user(email)
        with self._different_user(email=email):
            for claimed in (self.unclaimed_admin_email, self.unclaimed_admin_email.upper()):
                response = self._put(f"users/{user['id']}/information/inputs", data={"email": claimed}, json=True)
                self._assert_status_code_is(response, 400)
                assert "already exists" in response.json()["err_msg"]
            current = self._get("users/current").json()
        assert current["email"] == email
        assert current["is_admin"] is False

    def test_admin_can_assign_an_admin_email(self):
        user = self._setup_user("admin-assignee@test.gx")
        response = self._put(
            f"users/{user['id']}/information/inputs", data={"email": self.assigned_admin_email}, json=True, admin=True
        )
        self._assert_status_code_is(response, 200)
        assert self._get(f"users/{user['id']}", admin=True).json()["is_admin"] is True


class TestEmailChangeActivationIntegration(integration_util.IntegrationTestCase):
    email_path: ClassVar[str]

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls.email_path = os.path.join(cls._test_driver.mkdtemp(), "email.json")
        config["email_from"] = "galaxy-noreply@example.org"
        config["smtp_server"] = f"mock_emails_to_path://{cls.email_path}"
        config["user_activation_on"] = True
        config["activation_grace_period"] = 3

    def test_email_change_invalidates_the_previous_activation_token(self):
        user = self._setup_user("token-reuse-a@test.gx")
        with self._different_user(email="token-reuse-a@test.gx"):
            first_token = self._change_email_and_read_activation_token(user, "token-reuse-b@test.gx")
            second_token = self._change_email_and_read_activation_token(user, "token-reuse-c@test.gx")
        # The column keeps 64 characters and /user/activate compares only those, so a freshly minted
        # token is mailed longer than the stored one it matches.
        assert first_token[:64] != second_token[:64]

        response = requests.get(
            f"{self.url}user/activate", params={"activation_token": first_token, "email": "token-reuse-c@test.gx"}
        )
        response.raise_for_status()
        listed = self._get("users", data={"f_email": "token-reuse-c@test.gx"}, admin=True).json()
        assert [u for u in listed if u["id"] == user["id"]][0]["active"] is False

    def _change_email_and_read_activation_token(self, user, new_email: str) -> str:
        response = self._put(f"users/{user['id']}/information/inputs", data={"email": new_email}, json=True)
        self._assert_status_code_is_ok(response)
        with open(self.email_path) as f:
            email = json.load(f)
        assert email["to"] == new_email
        match = re.search(r"/user/activate\?\S*activation_token=(\w+)", email["body"])
        assert match, f"No activation link found in email body:\n{email['body']}"
        return match.group(1)


class TestChangePasswordActivationIntegration(integration_util.IntegrationTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_activation_on"] = True
        config["activation_grace_period"] = 0

    def test_change_password_does_not_log_in_an_inactive_user(self):
        email = "inactive-change-password@test.gx"
        user = self._setup_user(email)
        payload = {"id": user["id"], "current": "testpass", "password": "newtestpass", "confirm": "newtestpass"}
        response = requests.post(f"{self.url}user/change_password", json=payload)
        self._assert_status_code_is(response, 200)
        assert requests.get(self._api_url("whoami"), cookies=response.cookies).json() is None

        activate_response = self._put(f"users/{user['id']}", data={"active": True}, admin=True, json=True)
        self._assert_status_code_is(activate_response, 200)
        payload = {"id": user["id"], "current": "newtestpass", "password": "testpass", "confirm": "testpass"}
        response = requests.post(f"{self.url}user/change_password", json=payload)
        self._assert_status_code_is(response, 200)
        assert requests.get(self._api_url("whoami"), cookies=response.cookies).json()["id"] == user["id"]
