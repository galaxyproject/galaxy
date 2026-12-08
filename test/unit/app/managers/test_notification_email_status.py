"""Tests for the per-recipient email outcome recorded by the notification manager."""

from unittest.mock import patch

from sqlalchemy import select

from galaxy.managers.notification import EmailStatus
from galaxy.model import (
    User,
    UserNotificationAssociation,
)
from galaxy.schema.notifications import (
    NotificationCategorySettings,
    NotificationChannelSettings,
    NotificationVariant,
    PersonalNotificationCategory,
    UpdateUserNotificationPreferencesRequest,
)
from . import test_NotificationManager as base

SEND_MAIL = "galaxy.util.send_mail"


class TestEmailStatus(base.NotificationManagerBaseTestCaseWithTasks):
    def _email_status(self, user: User, notification_id: int) -> str | None:
        session = self.trans.sa_session
        session.expire_all()
        stmt = select(UserNotificationAssociation.email_status).where(
            UserNotificationAssociation.user_id == user.id,
            UserNotificationAssociation.notification_id == notification_id,
        )
        return session.execute(stmt).scalar_one()

    def _opt_out_of_email(self, user: User):
        request = UpdateUserNotificationPreferencesRequest(
            preferences={
                PersonalNotificationCategory.message: NotificationCategorySettings(
                    enabled=True,
                    channels=NotificationChannelSettings(email=False),
                ),
            }
        )
        self.notification_manager.update_user_notification_preferences(user, request)

    def _send_and_dispatch(self, user: User, variant: str | None = None, side_effect=None):
        data = {"variant": variant} if variant else None
        notification, _ = self._send_message_notification_to_users([user], notification=data)
        with patch(SEND_MAIL, side_effect=side_effect) as mock_send_mail:
            self.notification_manager.dispatch_pending_notifications_via_channels()
        return notification, mock_send_mail

    def test_status_is_none_before_dispatch(self):
        user = self._create_test_user()
        notification, _ = self._send_message_notification_to_users([user])
        assert self._email_status(user, notification.id) is None

    def test_email_sent(self):
        user = self._create_test_user()
        notification, mock_send_mail = self._send_and_dispatch(user)
        mock_send_mail.assert_called_once()
        assert self._email_status(user, notification.id) == EmailStatus.sent == "sent"

    def test_plugin_raising_is_recorded_as_failed(self):
        user = self._create_test_user()
        notification, mock_send_mail = self._send_and_dispatch(user, side_effect=RuntimeError("smtp down"))
        mock_send_mail.assert_called_once()
        assert self._email_status(user, notification.id) == EmailStatus.failed == "failed"

    def test_user_without_email_is_skipped(self):
        user = self._create_test_user()
        user.email = ""
        self.trans.sa_session.commit()
        notification, mock_send_mail = self._send_and_dispatch(user)
        mock_send_mail.assert_not_called()
        assert self._email_status(user, notification.id) == EmailStatus.skipped == "skipped"

    def test_opted_out_non_urgent_stays_none(self):
        user = self._create_test_user()
        self._opt_out_of_email(user)
        notification, mock_send_mail = self._send_and_dispatch(user)
        mock_send_mail.assert_not_called()
        assert self._email_status(user, notification.id) is None

    def test_urgent_bypasses_opt_out(self):
        user = self._create_test_user()
        self._opt_out_of_email(user)
        notification, mock_send_mail = self._send_and_dispatch(user, variant=NotificationVariant.urgent)
        mock_send_mail.assert_called_once()
        assert self._email_status(user, notification.id) == "sent"

    def test_one_failure_does_not_affect_other_recipients(self):
        good, bad = self._create_test_users(2)

        def send_mail(frm, to, *args, **kwargs):
            if to == bad.email:
                raise RuntimeError("bounce")

        notification, _ = self._send_message_notification_to_users([good, bad])
        with patch(SEND_MAIL, side_effect=send_mail):
            self.notification_manager.dispatch_pending_notifications_via_channels()
        assert self._email_status(good, notification.id) == "sent"
        assert self._email_status(bad, notification.id) == "failed"
