"""Rendering tests for the History Janitor email templates."""

from datetime import datetime

import pytest

from galaxy.managers.notification import (
    EmailNotificationChannelPlugin,
    HistoryJanitorEmailNotificationTemplateBuilder,
    TemplateFormats,
)
from galaxy.model import (
    Notification,
    User,
)
from galaxy.schema.notifications import (
    HistoryJanitorHistoryItem,
    HistoryJanitorNotificationContent,
    InternalNotificationCreateData,
    NotificationCreateRequest,
    NotificationRecipients,
    NotificationVariant,
    PersonalNotificationCategory,
)
from . import test_NotificationManager as base

KINDS = ["notice", "warning", "reminder", "deleted"]
SCHEDULED_KINDS = ["warning", "reminder", "deleted"]
SUBJECTS = {
    "notice": "[Galaxy] You have histories that haven't been used in a while",
    "warning": "[Galaxy] Some of your histories are scheduled for deletion",
    "reminder": "[Galaxy] Reminder: some of your histories will soon be deleted",
    "deleted": "[Galaxy] Some of your histories have been deleted",
}
UPDATE_TIME = datetime(2024, 1, 15, 10, 0, 0)
SCHEDULED_TIME = datetime(2026, 3, 22, 2, 0, 0)
UPDATE_TIME_STR = "2024-01-15"
SCHEDULED_TIME_STR = "2026-03-22"
HELP_URL = "https://example.org/retention-policy"
SCRIPT_NAME = "<script>alert(1)</script>"
ESCAPED_SCRIPT_NAME = "&lt;script&gt;alert(1)&lt;/script&gt;"


class TestHistoryJanitorEmailBuilder(base.NotificationManagerBaseTestCase):
    def _notification(
        self,
        user: User,
        kind: str,
        notice_message: str | None = None,
        help_url: str | None = None,
        names: tuple[str, ...] = ("Alpha history", "Beta history"),
    ) -> Notification:
        content = HistoryJanitorNotificationContent(
            kind=kind,
            stale_days=365,
            histories=[
                HistoryJanitorHistoryItem(
                    id=f"id{i}",
                    name=name,
                    update_time=UPDATE_TIME,
                    size=1024 * 1024 * (i + 1),
                    scheduled_date=SCHEDULED_TIME if kind != "notice" else None,
                )
                for i, name in enumerate(names)
            ],
            notice_message=notice_message,
            help_url=help_url,
        )
        request = NotificationCreateRequest(
            recipients=NotificationRecipients.model_construct(user_ids=[user.id]),
            notification=InternalNotificationCreateData(
                source="history_janitor",
                category=PersonalNotificationCategory.history_janitor,
                variant=NotificationVariant.urgent,
                content=content,
            ),
            galaxy_url="https://test.galaxy.url",
        )
        notification, _ = self.notification_manager.send_notification_to_recipients(request)
        assert notification
        return notification

    def _builder(self, user: User, kind: str, **kwargs) -> HistoryJanitorEmailNotificationTemplateBuilder:
        notification = self._notification(user, kind, **kwargs)
        return HistoryJanitorEmailNotificationTemplateBuilder(self.app.config, notification, user)

    def test_builder_is_registered(self):
        registered = EmailNotificationChannelPlugin.email_templates_by_category
        assert registered[PersonalNotificationCategory.history_janitor] is HistoryJanitorEmailNotificationTemplateBuilder

    @pytest.mark.parametrize("kind", KINDS)
    def test_subject_per_kind(self, kind):
        user = self._create_test_user()
        assert self._builder(user, kind).get_subject() == SUBJECTS[kind]

    @pytest.mark.parametrize("fmt", [TemplateFormats.HTML, TemplateFormats.TXT])
    @pytest.mark.parametrize("with_help_url", [False, True])
    @pytest.mark.parametrize("with_notice", [False, True])
    @pytest.mark.parametrize("kind", KINDS)
    def test_render_all_variants(self, kind, with_notice, with_help_url, fmt):
        user = self._create_test_user()
        builder = self._builder(
            user,
            kind,
            notice_message="Please **tidy up** your data." if with_notice else None,
            help_url=HELP_URL if with_help_url else None,
        )
        body = " ".join(builder.get_body(fmt).split())
        assert "Alpha history" in body
        assert "Beta history" in body
        assert "365 days" in body
        assert (HELP_URL in body) is with_help_url
        if with_notice:
            if fmt == TemplateFormats.HTML:
                assert "<strong>tidy up</strong>" in body
            else:
                assert "Please **tidy up** your data." in body
        else:
            assert "tidy up" not in body
        if kind in SCHEDULED_KINDS:
            assert SCHEDULED_TIME_STR in body
        else:
            assert SCHEDULED_TIME_STR not in body
        assert UPDATE_TIME_STR in body

    @pytest.mark.parametrize("kind", KINDS)
    def test_html_escapes_history_names(self, kind):
        user = self._create_test_user()
        builder = self._builder(user, kind, names=(SCRIPT_NAME,))
        html = builder.get_body(TemplateFormats.HTML)
        assert ESCAPED_SCRIPT_NAME in html
        assert "<script>" not in html

    def test_html_escapes_name_inside_markdown_free_notice(self):
        user = self._create_test_user()
        builder = self._builder(user, "warning", names=("<img src=x onerror=alert(1)>",), notice_message="Hello")
        html = builder.get_body(TemplateFormats.HTML)
        assert "<img src=x" not in html
        assert "&lt;img src=x onerror=alert(1)&gt;" in html

    def test_notice_message_markdown_is_rendered_only_in_html(self):
        user = self._create_test_user()
        builder = self._builder(user, "notice", notice_message="# Policy\n\n* item one\n* item two")
        html = builder.get_body(TemplateFormats.HTML)
        assert "<li>item one</li>" in html
        assert "<h1" in html
        txt = builder.get_body(TemplateFormats.TXT)
        assert "* item one" in txt
        assert "<li>" not in txt

    def test_building_the_html_does_not_alter_the_text_content(self):
        user = self._create_test_user()
        builder = self._builder(user, "notice", notice_message="**bold**")
        builder.get_body(TemplateFormats.HTML)
        assert "**bold**" in builder.get_body(TemplateFormats.TXT)

    def test_links_to_histories(self):
        user = self._create_test_user()
        html = self._builder(user, "warning").get_body(TemplateFormats.HTML)
        assert "https://test.galaxy.url/histories/view?id=id0" in html or "/histories/view?id=id0" in html

    def test_manager_stores_janitor_content(self):
        """The janitor creates its messages through the manager, so datetimes in the content must be storable."""
        user = self._create_test_user()
        content = HistoryJanitorNotificationContent(
            kind="warning",
            stale_days=365,
            histories=[
                HistoryJanitorHistoryItem(
                    id="id0", name="Alpha", update_time=UPDATE_TIME, size=1, scheduled_date=SCHEDULED_TIME
                )
            ],
        )
        request = NotificationCreateRequest(
            recipients=NotificationRecipients.model_construct(user_ids=[user.id]),
            notification=InternalNotificationCreateData(
                source="history_janitor",
                category=PersonalNotificationCategory.history_janitor,
                variant=NotificationVariant.urgent,
                content=content,
            ),
            galaxy_url="https://test.galaxy.url",
        )
        notification, sent = self.notification_manager.send_notification_to_recipients(request)
        assert notification
        assert sent == 1
