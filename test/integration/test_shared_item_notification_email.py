import json
import os
from typing import ClassVar
from uuid import uuid4

from galaxy_test.base.populators import DatasetPopulator
from galaxy_test.driver.integration_util import IntegrationTestCase

ITEM_NAME = '<a href="https://other.example.org">Confirm your account</a>'
ESCAPED_ITEM_NAME = "&lt;a href=&#34;https://other.example.org&#34;&gt;Confirm your account&lt;/a&gt;"


class TestSharedItemNotificationEmailIntegration(IntegrationTestCase):
    dataset_populator: DatasetPopulator
    email_path: ClassVar[str]
    framework_tool_and_types = False

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        cls.email_path = os.path.join(cls._test_driver.mkdtemp(), "email.json")
        config["enable_notification_system"] = True
        config["enable_celery_tasks"] = True
        config["email_from"] = "galaxy-noreply@example.org"
        config["smtp_server"] = f"mock_emails_to_path://{cls.email_path}"

    def setUp(self):
        super().setUp()
        self.dataset_populator = DatasetPopulator(self.galaxy_interactor)

    def test_html_email_escapes_the_title_of_a_shared_page(self):
        recipient = self._setup_user(f"{uuid4()}@galaxy.test")
        # Channels are only used once the user has saved their notification preferences.
        with self._different_user(recipient["email"]):
            preferences = {"new_shared_item": {"enabled": True, "channels": {"push": True, "email": True}}}
            response = self._put("notifications/preferences", data={"preferences": preferences}, json=True)
            self._assert_status_code_is_ok(response)
        # A page can be shared without running a job first.
        page_id = self.dataset_populator.new_page(slug=f"shared-{uuid4().hex}", title=ITEM_NAME)["id"]
        response = self._put(f"pages/{page_id}/share_with_users", data={"user_ids": [recipient["id"]]}, json=True)
        self._assert_status_code_is_ok(response)
        assert not response.json()["errors"]

        self._app.notification_manager.dispatch_pending_notifications_via_channels()

        with open(self.email_path) as f:
            email = json.load(f)
        assert email["to"] == recipient["email"]
        assert email["subject"] == f"[Galaxy] New page shared with you: {ITEM_NAME}"
        assert ITEM_NAME not in email["html"]
        assert ESCAPED_ITEM_NAME in email["html"]
        assert "<" not in email["body"]
