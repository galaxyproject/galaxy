"""Tests for the outcomes that the notification manager records per recipient and channel."""

from unittest.mock import patch

import pytest
from sqlalchemy import (
    func,
    select,
)

from galaxy.managers.notification import EmailNotificationChannelPlugin
from galaxy.model import (
    User,
    UserNotificationChannelStatus,
)
from galaxy.schema.notifications import (
    NotificationCategorySettings,
    NotificationChannelOutcome,
    NotificationChannelSettings,
    NotificationVariant,
    PersonalNotificationCategory,
    UpdateUserNotificationPreferencesRequest,
)
from galaxy.util import now

# Imported as a module, so that pytest doesn't collect its tests again here.
from . import test_NotificationManager as base

SEND_MAIL = "galaxy.util.send_mail"


class TestNotificationChannelStatus(base.NotificationManagerBaseTestCaseWithTasks):
    def _outcome(self, user: User, notification, channel: str = "email") -> NotificationChannelOutcome | None:
        return self.notification_manager.get_channel_outcome(notification.id, user.id, channel)

    def _count_statuses(self) -> int:
        stmt = select(func.count()).select_from(UserNotificationChannelStatus)
        return self.trans.sa_session.scalar(stmt) or 0

    def _opt_out_of(self, user: User, **channels: bool):
        settings = NotificationCategorySettings(enabled=True, channels=NotificationChannelSettings(**channels))
        request = UpdateUserNotificationPreferencesRequest(preferences={PersonalNotificationCategory.message: settings})
        self.notification_manager.update_user_notification_preferences(user, request)

    def _send_and_dispatch(self, users: list[User], side_effect=None, **notification_data):
        notification, _ = self._send_message_notification_to_users(users, notification=notification_data)
        assert notification
        with patch(SEND_MAIL, side_effect=side_effect) as mock_send_mail:
            self.notification_manager.dispatch_pending_notifications_via_channels()
        return notification, mock_send_mail

    def test_nothing_is_recorded_before_dispatch(self):
        user = self._create_test_user()
        notification, _ = self._send_message_notification_to_users([user])
        assert self._outcome(user, notification) is None

    def test_sent_email(self):
        user = self._create_test_user()
        notification, mock_send_mail = self._send_and_dispatch([user])
        mock_send_mail.assert_called_once()
        assert self._outcome(user, notification) == NotificationChannelOutcome.sent

    def test_channel_that_raises_is_recorded_as_failed(self):
        user = self._create_test_user()
        notification, mock_send_mail = self._send_and_dispatch([user], side_effect=RuntimeError("smtp down"))
        mock_send_mail.assert_called_once()
        assert self._outcome(user, notification) == NotificationChannelOutcome.failed

    def test_user_without_address_is_skipped(self):
        user = self._create_test_user()
        user.email = ""
        self.trans.sa_session.commit()
        notification, mock_send_mail = self._send_and_dispatch([user])
        mock_send_mail.assert_not_called()
        assert self._outcome(user, notification) == NotificationChannelOutcome.skipped

    def test_category_without_template_is_skipped(self):
        user = self._create_test_user()
        with patch.object(EmailNotificationChannelPlugin, "email_templates_by_category", {}):
            notification, mock_send_mail = self._send_and_dispatch([user])
        mock_send_mail.assert_not_called()
        assert self._outcome(user, notification) == NotificationChannelOutcome.skipped

    def test_email_is_skipped_without_smtp_server(self):
        self.app.config.smtp_server = None
        user = self._create_test_user()
        notification, mock_send_mail = self._send_and_dispatch([user])
        mock_send_mail.assert_not_called()
        assert self._outcome(user, notification) == NotificationChannelOutcome.skipped

    def test_opted_out_channel_is_skipped(self):
        user = self._create_test_user()
        self._opt_out_of(user, email=False)
        notification, mock_send_mail = self._send_and_dispatch([user])
        mock_send_mail.assert_not_called()
        assert self._outcome(user, notification) == NotificationChannelOutcome.skipped

    def test_urgent_notification_overrides_opt_out(self):
        user = self._create_test_user()
        self._opt_out_of(user, email=False)
        notification, mock_send_mail = self._send_and_dispatch([user], variant=NotificationVariant.urgent)
        mock_send_mail.assert_called_once()
        assert self._outcome(user, notification) == NotificationChannelOutcome.sent

    def test_channel_without_outcome_records_nothing(self):
        user = self._create_test_user()
        notification, _ = self._send_and_dispatch([user])
        assert self._outcome(user, notification, channel="push") is None
        assert self._count_statuses() == 1

    def test_dispatching_again_replaces_the_outcome(self):
        user = self._create_test_user()
        notification, _ = self._send_and_dispatch([user], side_effect=RuntimeError("smtp down"))
        assert self._outcome(user, notification) == NotificationChannelOutcome.failed
        with patch(SEND_MAIL):
            self.notification_manager.dispatch_notification_via_channels(notification.id)
        assert self._outcome(user, notification) == NotificationChannelOutcome.sent
        assert self._count_statuses() == 1

    def test_one_failure_does_not_affect_other_recipients(self):
        first, failing, last = users = self._create_test_users(3)
        failing_address = failing.email

        def send_mail(frm, to, *args, **kwargs):
            if to == failing_address:
                raise RuntimeError("bounce")

        notification, _ = self._send_and_dispatch(users, side_effect=send_mail)
        assert self._outcome(first, notification) == NotificationChannelOutcome.sent
        assert self._outcome(failing, notification) == NotificationChannelOutcome.failed
        assert self._outcome(last, notification) == NotificationChannelOutcome.sent

    def test_outcomes_survive_a_crash_later_in_the_dispatch(self):
        first, second = users = self._create_test_users(2)
        addresses = []

        def send_mail(frm, to, *args, **kwargs):
            addresses.append(to)
            if len(addresses) == 2:
                # Not an Exception, so the dispatcher doesn't handle it, as when a worker is stopped.
                raise KeyboardInterrupt()

        with pytest.raises(KeyboardInterrupt):
            self._send_and_dispatch(users, side_effect=send_mail)
        self.trans.sa_session.rollback()
        statuses = self.trans.sa_session.scalars(select(UserNotificationChannelStatus.status)).all()
        assert statuses == [NotificationChannelOutcome.sent]

    def test_failure_to_record_does_not_affect_other_recipients(self):
        users = self._create_test_users(2)
        record = self.notification_manager._record_channel_outcomes
        calls = []

        def fail_first(association_id, outcomes):
            calls.append(association_id)
            if len(calls) == 1:
                # Violates the foreign key's NOT NULL, which leaves the session in need of a rollback.
                association_id = None
            record(association_id, outcomes)

        with patch.object(self.notification_manager, "_record_channel_outcomes", side_effect=fail_first):
            _, mock_send_mail = self._send_and_dispatch(users)
        assert mock_send_mail.call_count == 2
        assert self._count_statuses() == 1

    def test_expired_notification_is_removed_with_its_statuses(self):
        user = self._create_test_user()
        expired, _ = self._send_and_dispatch([user])
        kept, _ = self._send_and_dispatch([user])
        assert self._count_statuses() == 2
        expired.expiration_time = now()
        self.trans.sa_session.commit()

        result = self.notification_manager.cleanup_expired_notifications()

        assert result.deleted_notifications_count == 1
        assert result.deleted_associations_count == 1
        assert self._count_statuses() == 1
        assert self._outcome(user, kept) == NotificationChannelOutcome.sent
