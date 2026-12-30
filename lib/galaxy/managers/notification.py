import logging
import re
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from threading import Event
from typing import (
    cast,
    NamedTuple,
)
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ValidationError,
)
from sqlalchemy import (
    and_,
    delete,
    false,
    func,
    or_,
    select,
    union,
    update,
)
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import (
    InstrumentedAttribute,
)
from sqlalchemy.sql import Select
from typing_extensions import Protocol

from galaxy import util
from galaxy.celery.helpers import async_task_summary
from galaxy.config import (
    GalaxyAppConfiguration,
    templates,
)
from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    ObjectNotFound,
)
from galaxy.managers.markdown_util import (
    to_html,
    to_plain_text,
)
from galaxy.managers.sse_dispatch import SSEEventDispatcher
from galaxy.model import (
    DatasetStorageOperationRun,
    GroupRoleAssociation,
    Notification,
    User,
    UserGroupAssociation,
    UserNotificationAssociation,
    UserNotificationChannelStatus,
    UserRoleAssociation,
)
from galaxy.model.scoped_session import galaxy_scoped_session
from galaxy.schema.notifications import (
    AnyInternalNotificationContent,
    AnyNotificationContent,
    BroadcastNotificationCreateRequest,
    BroadcastNotificationResponse,
    InternalNotificationCreateData,
    MandatoryNotificationCategory,
    MessageNotificationContent,
    NewSharedItemNotificationContent,
    NotificationBroadcastUpdateRequest,
    NotificationCategorySettings,
    NotificationChannelOutcome,
    NotificationChannelSettings,
    NotificationCreateData,
    NotificationCreatedResponse,
    NotificationCreateRequest,
    NotificationRecipients,
    NotificationResponse,
    NotificationVariant,
    PersonalNotificationCategory,
    RequestedTool,
    StorageOperationNotificationContent,
    StoredToolInstallationRequestContent,
    ToolCompletionNotificationContent,
    UpdateUserNotificationPreferencesRequest,
    UserNotificationPreferences,
    UserNotificationUpdateRequest,
    WorkflowCompletionNotificationContent,
)
from galaxy.schema.schema import AsyncTaskResultSummary
from galaxy.schema.storage_operations import (
    StorageOperationExecutionResult,
    StorageOperationRunState,
)
from galaxy.util import now

log = logging.getLogger(__name__)

NOTIFICATION_PREFERENCES_SECTION_NAME = "notifications"


def public_galaxy_url(config: GalaxyAppConfiguration) -> str | None:
    """The URL users reach this Galaxy at, for notifications sent outside a request.

    ``galaxy_infrastructure_url`` is how jobs and containers reach Galaxy, which can be an
    internal address, so it is only used when ``instance_access_url`` is not set. Email templates
    append paths to it, so it has no trailing slash.
    """
    url = config.instance_access_url or config.galaxy_infrastructure_url
    return url.rstrip("/") if url else None


class CleanupResultSummary(NamedTuple):
    deleted_notifications_count: int
    deleted_associations_count: int


class NotificationRecipientResolverStrategy(Protocol):
    def resolve_users(self, recipients: NotificationRecipients) -> list[User]:
        pass


class NotificationChannelPlugin(Protocol):
    config: GalaxyAppConfiguration

    def __init__(self, config: GalaxyAppConfiguration):
        self.config = config

    def send(self, notification: Notification, user: User) -> NotificationChannelOutcome | None:
        """Send the notification to the user and return the outcome.

        Return ``None`` if the channel has no outcome to track. Exceptions are
        recorded by the caller as ``failed``.
        """
        raise NotImplementedError


class NotificationManager:
    """Manager class to interact with the database models related with Notifications."""

    def __init__(
        self,
        sa_session: galaxy_scoped_session,
        config: GalaxyAppConfiguration,
        sse_dispatcher: SSEEventDispatcher | None = None,
    ):
        self.sa_session = sa_session
        self.config = config
        self.sse_dispatcher = sse_dispatcher
        self.recipient_resolver = NotificationRecipientResolver(strategy=DefaultStrategy(sa_session))
        self.user_notification_columns: list[InstrumentedAttribute] = [
            Notification.id,
            Notification.source,
            Notification.category,
            Notification.variant,
            Notification.create_time,
            UserNotificationAssociation.update_time,
            Notification.publication_time,
            Notification.expiration_time,
            Notification.content,
            UserNotificationAssociation.seen_time,
            UserNotificationAssociation.deleted,
        ]
        self.broadcast_notification_columns: list[InstrumentedAttribute] = [
            Notification.id,
            Notification.source,
            Notification.category,
            Notification.variant,
            Notification.create_time,
            Notification.update_time,
            Notification.publication_time,
            Notification.expiration_time,
            Notification.content,
        ]
        self.channel_plugins = self._register_supported_channels()
        self._last_completion_email_id = 0

    @property
    def notifications_enabled(self):
        return self.config.enable_notification_system

    @property
    def _now(self):
        return now()

    @property
    def _notification_is_active(self):
        """Condition to filter active (published and not expired) notifications only."""
        return and_(
            Notification.email_only.is_(False),
            Notification.publication_time <= self._now,
            Notification.expiration_time > self._now,
        )

    def ensure_notifications_enabled(self):
        if not self.notifications_enabled:
            raise ConfigDoesNotAllowException("Notifications are disabled in this Galaxy.")

    @property
    def can_send_notifications_async(self):
        return self.config.enable_celery_tasks

    def send_notification_to_recipients(self, request: NotificationCreateRequest) -> tuple[Notification | None, int]:
        """
        Creates a new notification and associates it with all the recipient users.

        It takes into account the user's notification preferences to decide if the notification should be sent to them.
        Only the internal database associations are created here. The other channels deliver the notification with the
        next run of the pending notifications dispatcher, or in a Celery task queued right away if the request sets
        ``dispatch_now``.
        """
        self.ensure_notifications_enabled()
        recipient_users = self.recipient_resolver.resolve(request.recipients)
        notification = self._create_notification_model(request.notification, request.galaxy_url)
        dispatch_now = request.dispatch_now and self.can_send_notifications_async
        # Marked in the same transaction that creates it, so the periodic dispatcher doesn't send it again.
        notification.dispatched = dispatch_now
        self.sa_session.add(notification)
        # Keep the notification and recipient associations in one transaction.
        # Completion monitors also commit their delivery marker in this transaction.
        self.sa_session.flush()

        notifications_sent = self._create_associations(notification, recipient_users)
        self.sa_session.commit()

        # Push SSE events to connected users via control queue
        user_ids = [user.id for user in recipient_users]
        self._notify_users_via_sse(user_ids, notification)

        if dispatch_now:
            self._queue_dispatch(notification)

        return notification, notifications_sent

    def send_completion_notification(self, request: NotificationCreateRequest) -> tuple[Notification | None, int]:
        if self.notifications_enabled:
            return self.send_notification_to_recipients(request)
        notification = self.enqueue_completion_email(request)
        self.sa_session.commit()
        return notification, 1

    def enqueue_completion_email(self, request: NotificationCreateRequest) -> Notification:
        """Stage an explicit per-run email in the caller's completion transaction."""
        if not self.config.smtp_server:
            raise ConfigDoesNotAllowException("Completion email requires SMTP configuration.")
        if request.notification.category not in (
            PersonalNotificationCategory.tool_execution_completed,
            PersonalNotificationCategory.workflow_execution_completed,
        ):
            raise ValueError("Only completion emails can bypass the notification system.")
        # Completion requests always belong to one submitting user. Account notification
        # preferences do not apply to this explicit email-only opt-in.
        users = self.recipient_resolver.resolve(request.recipients)
        if len(users) != 1:
            raise ValueError("A completion email must have exactly one recipient.")
        notification = self._create_notification_model(request.notification, request.galaxy_url)
        notification.email_only = True
        self.sa_session.add(notification)
        self.sa_session.add(UserNotificationAssociation(users[0], notification))
        return notification

    def dispatch_completion_emails(self, stop_event: Event | None = None) -> None:
        """Consume a bounded batch before attempting SMTP, with no send retries.

        Deleting each queued email in the claim transaction makes delivery at most
        once, including across worker restarts. A crash after that commit can lose
        an email. SMTP runs without holding a database connection.
        """
        session = self.sa_session
        try:
            pending = and_(Notification.email_only.is_(True), Notification.dispatched.is_(False))
            ids = list(
                session.scalars(
                    select(Notification.id)
                    .where(pending, Notification.id > self._last_completion_email_id)
                    .order_by(Notification.id)
                    .limit(100)
                )
            )
            self._last_completion_email_id = ids[-1] if ids else 0
            session.rollback()
            for notification_id in ids:
                if stop_event is not None and stop_event.is_set():
                    break
                try:
                    # The conditional update also claims exclusively on SQLite.
                    claimed = session.scalar(
                        update(Notification)
                        .where(Notification.id == notification_id, pending)
                        .values(dispatched=True)
                        .returning(Notification.id)
                    )
                    if claimed is None:
                        session.rollback()
                        continue
                    notification = session.get(Notification, notification_id)
                    assert notification is not None
                    users = list(
                        session.scalars(
                            select(User)
                            .join(UserNotificationAssociation)
                            .where(UserNotificationAssociation.notification_id == notification_id)
                        )
                    )
                    expired = notification.expiration_time is not None and notification.expiration_time <= now()
                    # Templates use scalar attributes only. Consume the queue entry and
                    # detach those attributes before committing and releasing the connection.
                    session.expunge_all()
                    session.execute(
                        delete(UserNotificationAssociation).where(
                            UserNotificationAssociation.notification_id == notification_id
                        )
                    )
                    session.execute(delete(Notification).where(Notification.id == notification_id))
                    session.commit()
                except Exception:
                    session.rollback()
                    log.exception("Error consuming completion email %d", notification_id)
                    continue
                try:
                    if not expired:
                        for user in users:
                            EmailNotificationChannelPlugin(self.config).send(notification, user, timeout=30)
                except Exception:
                    log.exception("Could not send completion email %d; will not retry", notification_id)
        except Exception:
            log.exception("Error polling completion emails")
        finally:
            session.remove()

    def _queue_dispatch(self, notification: Notification) -> None:
        # Local import: galaxy.celery.tasks imports NotificationManager at module load.
        from galaxy.celery.tasks import dispatch_notification

        try:
            dispatch_notification.delay(notification_id=notification.id)
        except Exception:
            log.exception(
                "Could not queue the dispatch of notification %s, leaving it to the dispatcher", notification.id
            )
            notification.dispatched = False
            self.sa_session.commit()

    def dispatch_notification_via_channels(self, notification_id: int) -> None:
        """Delivers one notification through the channels each recipient has enabled."""
        notification = self.sa_session.get(Notification, notification_id)
        if notification is None:
            raise ObjectNotFound(f"Notification {notification_id} not found.")
        self._dispatch_notification_to_users(notification)

    def send_storage_operation_notification(
        self,
        user_id: int,
        run: DatasetStorageOperationRun,
        execution_result: StorageOperationExecutionResult,
        encode_id: Callable[[int], str],
    ) -> tuple[Notification | None, int]:
        """Create and send a storage operation notification to a single user."""
        encoded_history_id = encode_id(run.history_id)
        encoded_run_id = encode_id(run.id)
        # Relative, so the in-app link stays on the origin the user is signed in on; the email prefixes galaxy_url.
        run_url = f"/histories/{encoded_history_id}/storage/runs/{encoded_run_id}"

        if execution_result.state == StorageOperationRunState.failed:
            variant = NotificationVariant.urgent
        elif run.failed_count > 0 or run.skipped_count > 0:
            variant = NotificationVariant.warning
        else:
            variant = NotificationVariant.info

        notification_request = NotificationCreateRequest(
            recipients=NotificationRecipients.model_construct(user_ids=[user_id]),
            notification=InternalNotificationCreateData(
                source="galaxy",
                category=PersonalNotificationCategory.storage_operation,
                variant=variant,
                publication_time=None,
                expiration_time=None,
                content=StorageOperationNotificationContent.model_construct(
                    subject=(
                        "Storage operation completed"
                        if execution_result.state == StorageOperationRunState.completed
                        else "Storage operation failed"
                    ),
                    message=execution_result.message,
                    history_id=encoded_history_id,
                    run_id=encoded_run_id,
                    run_url=run_url,
                    mode=run.mode,
                    state=execution_result.state,
                    total_count=run.total_count,
                    succeeded_count=run.succeeded_count,
                    failed_count=run.failed_count,
                    skipped_count=run.skipped_count,
                ),
            ),
            galaxy_url=public_galaxy_url(self.config),
        )
        return self.send_notification_to_recipients(notification_request)

    def send_notification_internal(
        self, request: NotificationCreateRequest, force_sync: bool = False
    ) -> NotificationCreatedResponse | AsyncTaskResultSummary:
        """Sends a notification to a list of recipients (users, groups or roles).

        If `force_sync` is set to `True`, recipient association creation will be
        processed synchronously instead of in a background task. Other notification
        channels are still dispatched by the regular background dispatcher.

        Note: This function is meant for internal use from other callers that don't need to check sender permissions.
        """
        if self.can_send_notifications_async and not force_sync:
            # Local import: galaxy.celery.tasks imports NotificationManager at module load,
            # so importing it at module level here would be a circular dependency.
            from galaxy.celery.tasks import send_notification_to_recipients_async

            result = send_notification_to_recipients_async.delay(request)
            return async_task_summary(result)

        notification, recipient_user_count = self.send_notification_to_recipients(request)
        if notification is None:
            raise RuntimeError("Expected notification to be created before delivery.")
        return NotificationCreatedResponse(
            total_notifications_sent=recipient_user_count,
            notification=NotificationResponse.model_validate(notification),
        )

    def _create_associations(self, notification: Notification, users: list[User]) -> int:
        success_count = 0
        for user in users:
            try:
                if self._is_user_subscribed_to_notification(user, notification):
                    user_notification_association = UserNotificationAssociation(user, notification)
                    self.sa_session.add(user_notification_association)
                    success_count += 1
            except Exception as e:
                log.error(f"Error sending notification to user {user.id}. Reason: {util.unicodify(e)}")
                continue
        return success_count

    def _notify_users_via_sse(self, user_ids: list[int], notification: Notification) -> None:
        """Broadcast a control task to all workers to push SSE events to connected users."""
        if not self.sse_dispatcher or not user_ids:
            return
        try:
            payload = NotificationResponse.model_validate(notification).model_dump_json()
            self.sse_dispatcher.notify_users(user_ids, payload)
        except Exception:
            log.warning("Failed to send SSE notification event", exc_info=True)

    def _notify_broadcast_via_sse(self, notification: Notification) -> None:
        """Broadcast a control task to all workers to push SSE broadcast events."""
        if not self.sse_dispatcher:
            return
        try:
            payload = BroadcastNotificationResponse.model_validate(notification).model_dump_json()
            self.sse_dispatcher.notify_broadcast(payload)
        except Exception:
            log.warning("Failed to send SSE broadcast event", exc_info=True)

    def dispatch_pending_notifications_via_channels(self) -> int:
        """
        Dispatches all pending notifications to the users depending on the configured channels.

        This is meant to be called periodically by a background task.
        """
        self.ensure_notifications_enabled()
        pending_notifications = self.get_pending_notifications()

        # Mark all pending notifications as dispatched
        for notification in pending_notifications:
            notification.dispatched = True

        self.sa_session.commit()

        # Do the actual dispatching
        for notification in pending_notifications:
            self._dispatch_notification_to_users(notification)

        return len(pending_notifications)

    def get_pending_notifications(self):
        """
        Returns all pending notifications that have not been dispatched yet
        but are due and ready to be sent to the users.
        """
        stmt = select(Notification).where(Notification.dispatched == false(), self._notification_is_active)
        return self.sa_session.execute(stmt).scalars().all()

    def _dispatch_notification_to_users(self, notification: Notification):
        category = cast(PersonalNotificationCategory, notification.category)
        for association_id, user_id, user in self._get_associated_users(notification):
            try:
                if self._is_user_subscribed_to_notification(user, notification):
                    settings = self._get_user_category_settings(user, category)
                    outcomes = self._send_via_channels(notification, user, settings.channels)
                    self._record_channel_outcomes(association_id, outcomes)
            except Exception as e:
                self.sa_session.rollback()
                log.error(f"Error sending notification to user {user_id}. Reason: {util.unicodify(e)}")
                continue

    def _record_channel_outcomes(self, association_id: int, outcomes: dict[str, NotificationChannelOutcome]) -> None:
        """Store what each channel did for one recipient, replacing the outcomes of an earlier dispatch.

        Commits right away, so that a crash while dispatching to many recipients
        doesn't lose the outcomes of the messages already sent.
        """
        if not outcomes:
            return
        stmt = select(UserNotificationChannelStatus).where(
            UserNotificationChannelStatus.user_notification_association_id == association_id
        )
        recorded = {status.channel: status for status in self.sa_session.scalars(stmt)}
        for channel, outcome in outcomes.items():
            status = recorded.get(channel)
            if status is None:
                status = UserNotificationChannelStatus(user_notification_association_id=association_id, channel=channel)
                self.sa_session.add(status)
            status.status = outcome.value
            status.update_time = self._now
        self.sa_session.commit()

    def get_channel_outcome(
        self, notification_id: int, user_id: int, channel: str
    ) -> NotificationChannelOutcome | None:
        """What the channel did with the notification for this user.

        ``None`` means that nothing was recorded: the notification has not been
        dispatched to the user yet, or the channel doesn't track outcomes.
        """
        stmt = (
            select(UserNotificationChannelStatus.status)
            .join(
                UserNotificationAssociation,
                UserNotificationAssociation.id == UserNotificationChannelStatus.user_notification_association_id,
            )
            .where(
                UserNotificationAssociation.notification_id == notification_id,
                UserNotificationAssociation.user_id == user_id,
                UserNotificationChannelStatus.channel == channel,
            )
        )
        status = self.sa_session.scalar(stmt)
        return NotificationChannelOutcome(status) if status else None

    def _get_associated_users(self, notification: Notification):
        """The recipients of the notification, as (association id, user id, user) rows."""
        stmt = (
            select(UserNotificationAssociation.id, UserNotificationAssociation.user_id, User)
            .join(
                User,
                UserNotificationAssociation.user_id == User.id,
            )
            .where(
                UserNotificationAssociation.notification_id == notification.id,
            )
        )
        return self.sa_session.execute(stmt).all()

    def _is_user_subscribed_to_notification(self, user: User, notification: Notification) -> bool:
        if self._is_urgent(notification):
            # Urgent notifications are always sent
            return True
        category = cast(PersonalNotificationCategory, notification.category)
        category_settings = self._get_user_category_settings(user, category)
        return self._is_subscribed_to_category(category_settings)

    def _send_via_channels(
        self, notification: Notification, user: User, channel_settings: NotificationChannelSettings
    ) -> dict[str, NotificationChannelOutcome]:
        """Send the notification through each channel and return the outcomes, by channel name."""
        outcomes: dict[str, NotificationChannelOutcome] = {}
        for channel, plugin in self.channel_plugins.items():
            user_opted_out = getattr(channel_settings, channel, False) is False
            if user_opted_out and not self._is_urgent(notification):
                # Skip sending to opted-out users unless it's an urgent notification
                outcomes[channel] = NotificationChannelOutcome.skipped
                continue
            try:
                outcome = plugin.send(notification, user)
            except Exception as e:
                outcome = NotificationChannelOutcome.failed
                log.error(
                    f"Error sending notification to user {user.id} via channel '{channel}'. Reason: {util.unicodify(e)}"
                )
            if outcome is not None:
                outcomes[channel] = outcome
        return outcomes

    def _is_subscribed_to_category(self, category_settings: NotificationCategorySettings) -> bool:
        return category_settings.enabled

    def _is_urgent(self, notification: Notification) -> bool:
        return notification.variant == NotificationVariant.urgent.value

    def _get_user_category_settings(
        self, user: User, category: PersonalNotificationCategory
    ) -> NotificationCategorySettings:
        notification_preferences = self.get_user_notification_preferences(user)
        category_settings = notification_preferences.get(category)
        return category_settings

    def create_broadcast_notification(self, request: BroadcastNotificationCreateRequest):
        """Creates a broadcasted notification.

        This kind of notification is not explicitly associated with any specific user but it is accessible by all users.
        """
        self.ensure_notifications_enabled()
        notification = self._create_notification_model(request)
        self.sa_session.add(notification)
        self.sa_session.commit()
        self._notify_broadcast_via_sse(notification)
        return notification

    def get_user_notification(self, user: User, notification_id: int, active_only: bool | None = True):
        """
        Displays a notification belonging to the user.
        """
        stmt = self._user_notifications_query(user, active_only=active_only)
        stmt = stmt.where(Notification.id == notification_id)

        result = self.sa_session.execute(stmt).fetchone()
        if result is None:
            raise ObjectNotFound
        return result

    def get_user_notifications(
        self,
        user: User,
        limit: int | None = 50,
        offset: int | None = None,
        since: datetime | None = None,
    ):
        """
        Displays the list of notifications belonging to the user.
        """
        stmt = self._user_notifications_query(user, since)
        if offset:
            stmt = stmt.offset(offset)
        if limit:
            stmt = stmt.limit(limit)

        result = self.sa_session.execute(stmt).fetchall()
        return result

    def get_user_total_unread_notification_count(self, user: User) -> int:
        """
        Returns the total number of unread notifications of the user.
        Only published and not expired notifications are accounted.
        """
        stmt = (
            select(func.count(UserNotificationAssociation.id))
            .select_from(UserNotificationAssociation)
            .join(
                Notification,
                Notification.id == UserNotificationAssociation.notification_id,
            )
            .where(self._notification_is_active)
            .where(
                and_(
                    UserNotificationAssociation.user_id == user.id,
                    UserNotificationAssociation.deleted == false(),
                    UserNotificationAssociation.seen_time.is_(None),
                )
            )
        )
        return self.sa_session.execute(stmt).scalar() or 0

    def get_broadcasted_notification(self, notification_id: int, active_only: bool | None = True):
        stmt = (
            select(*self.broadcast_notification_columns)
            .select_from(Notification)
            .where(
                and_(
                    Notification.id == notification_id,
                    Notification.category == MandatoryNotificationCategory.broadcast,
                )
            )
        )
        if active_only:
            stmt = stmt.where(self._notification_is_active)
        result = self.sa_session.execute(stmt).fetchone()
        if result is None:
            raise ObjectNotFound
        return result

    def get_all_broadcasted_notifications(self, since: datetime | None = None, active_only: bool | None = True):
        stmt = self._broadcasted_notifications_query(since, active_only)
        result = self.sa_session.execute(stmt).fetchall()
        return result

    def update_user_notifications(
        self,
        user: User,
        notification_ids: set[int],
        request: UserNotificationUpdateRequest,
    ) -> int:
        """Updates a batch of notifications associated with the user using the requested values."""
        updated_row_count = 0
        stmt = update(UserNotificationAssociation).where(
            and_(
                UserNotificationAssociation.user_id == user.id,
                UserNotificationAssociation.notification_id.in_(notification_ids),
            )
        )
        if request.seen is not None:
            seen_time = self._now if request.seen else None
            stmt = stmt.values(seen_time=seen_time)
        if request.deleted is not None:
            stmt = stmt.values(deleted=request.deleted)
        result = cast(CursorResult, self.sa_session.execute(stmt))
        updated_row_count = result.rowcount
        self.sa_session.commit()
        return updated_row_count

    def update_broadcasted_notification(self, notification_id: int, request: NotificationBroadcastUpdateRequest) -> int:
        """Updates a single broadcasted notification with the requested values."""
        updated_row_count = 0
        stmt = update(Notification).where(
            and_(
                Notification.id == notification_id,
                Notification.category == MandatoryNotificationCategory.broadcast,
            )
        )
        if request.source is not None:
            stmt = stmt.values(source=request.source)
        if request.variant is not None:
            stmt = stmt.values(variant=request.variant)
        if request.publication_time is not None:
            stmt = stmt.values(publication_time=request.publication_time)
        if request.expiration_time is not None:
            stmt = stmt.values(expiration_time=request.expiration_time)
        if request.content is not None:
            stmt = stmt.values(content=request.content.model_dump_json())
        result = cast(CursorResult, self.sa_session.execute(stmt))
        updated_row_count = result.rowcount
        self.sa_session.commit()
        return updated_row_count

    def get_user_notification_preferences(self, user: User) -> UserNotificationPreferences:
        """Gets the user's current notification preferences or the default ones if no preferences are set."""
        current_notification_preferences = user.preferences.get(NOTIFICATION_PREFERENCES_SECTION_NAME)
        if current_notification_preferences:
            try:
                preferences = UserNotificationPreferences.default()
                preferences.update(UserNotificationPreferences.model_validate_json(current_notification_preferences))
                return preferences
            except ValidationError:
                pass
        # Gracefully return default preferences is they don't exist or get corrupted
        return UserNotificationPreferences.default()

    def update_user_notification_preferences(
        self, user: User, request: UpdateUserNotificationPreferencesRequest
    ) -> UserNotificationPreferences:
        """Updates the user's notification preferences with the requested changes."""
        preferences = self.get_user_notification_preferences(user)
        preferences.update(request.preferences)
        user.preferences[NOTIFICATION_PREFERENCES_SECTION_NAME] = preferences.model_dump_json()
        self.sa_session.commit()
        return preferences

    def _register_supported_channels(self) -> dict[str, NotificationChannelPlugin]:
        """Registers the supported notification channels in this server."""
        supported_channels: dict[str, NotificationChannelPlugin] = {
            # Push notifications are handled client-side so no real plugin is needed
            "push": NoOpNotificationChannelPlugin(self.config),
        }

        if self.can_send_notifications_async:
            # Most additional channels require asynchronous processing and will be
            # handled by Celery tasks. Add their plugins here.
            supported_channels["email"] = EmailNotificationChannelPlugin(self.config)

        return supported_channels

    def get_supported_channels(self) -> set[str]:
        """Returns the set of supported notification channels in this server."""
        return set(self.channel_plugins.keys())

    def cleanup_expired_notifications(self) -> CleanupResultSummary:
        """
        Permanently removes from the database all notifications that have expired, with
        their user associations and channel statuses.
        """
        notification_has_expired = Notification.expiration_time <= self._now

        expired_notifications_stmt = select(Notification.id).where(notification_has_expired)
        # SQLite doesn't enforce the foreign key's ON DELETE CASCADE by default, so delete the statuses explicitly.
        expired_associations_stmt = select(UserNotificationAssociation.id).where(
            UserNotificationAssociation.notification_id.in_(expired_notifications_stmt)
        )
        self.sa_session.execute(
            delete(UserNotificationChannelStatus).where(
                UserNotificationChannelStatus.user_notification_association_id.in_(expired_associations_stmt)
            ),
            execution_options={"synchronize_session": False},
        )
        delete_stmt = delete(UserNotificationAssociation).where(
            UserNotificationAssociation.notification_id.in_(expired_notifications_stmt)
        )
        result = cast(
            CursorResult,
            self.sa_session.execute(delete_stmt, execution_options={"synchronize_session": False}),
        )
        deleted_associations_count = result.rowcount

        delete_stmt = delete(Notification).where(notification_has_expired)
        result = cast(CursorResult, self.sa_session.execute(delete_stmt))
        deleted_notifications_count = result.rowcount

        self.sa_session.commit()

        return CleanupResultSummary(deleted_notifications_count, deleted_associations_count)

    def _create_notification_model(
        self, payload: NotificationCreateData, galaxy_url: str | None = None
    ) -> Notification:
        notification = Notification(
            payload.source,
            payload.category,
            payload.variant,
            payload.content.model_dump(),
        )
        notification.publication_time = payload.publication_time
        notification.expiration_time = payload.expiration_time
        notification.galaxy_url = galaxy_url
        return notification

    def _user_notifications_query(
        self,
        user: User,
        since: datetime | None = None,
        active_only: bool | None = True,
    ):
        stmt = (
            select(*self.user_notification_columns)
            .select_from(Notification)
            .join(
                UserNotificationAssociation,
                UserNotificationAssociation.notification_id == Notification.id,
            )
            .where(UserNotificationAssociation.user_id == user.id, Notification.email_only.is_(False))
        )
        if since is not None:
            stmt = stmt.where(
                or_(
                    UserNotificationAssociation.update_time >= since,
                    Notification.publication_time >= since,
                )
            )
        if active_only:
            stmt = stmt.where(self._notification_is_active)
            stmt = stmt.where(UserNotificationAssociation.deleted == false())

        return stmt

    def _broadcasted_notifications_query(self, since: datetime | None = None, active_only: bool | None = True):
        stmt = (
            select(*self.broadcast_notification_columns)
            .select_from(Notification)
            .where(Notification.category == MandatoryNotificationCategory.broadcast)
        )
        if since is not None:
            stmt = stmt.where(
                or_(
                    Notification.update_time >= since,
                    Notification.publication_time >= since,
                )
            )
        if active_only:
            stmt = stmt.where(self._notification_is_active)
        return stmt


# --------------------------------------
# Notification Recipients Resolver Implementations


class NotificationRecipientResolver:
    """Resolves a set of NotificationRecipients to a list of unique users using a specific strategy."""

    def __init__(self, strategy: NotificationRecipientResolverStrategy):
        self.strategy = strategy

    def resolve(self, recipients: NotificationRecipients) -> list[User]:
        """Given individual user, group and roles ids as recipients, obtains the unique list of users.

        The resulting list will contain only unique users even if the same user id might have been provided more
        than once as `user_ids` input or implicitly in groups or roles.
        """
        return self.strategy.resolve_users(recipients)


class DefaultStrategy(NotificationRecipientResolverStrategy):
    """Resolves the recipient users using an iterative approach."""

    def __init__(self, sa_session: galaxy_scoped_session):
        self.sa_session = sa_session

    def resolve_users(self, recipients: NotificationRecipients) -> list[User]:
        unique_user_ids: set[int] = set(recipients.user_ids)

        all_group_ids, all_role_ids = self._expand_group_and_roles_ids(
            set(recipients.group_ids), set(recipients.role_ids)
        )

        user_ids_from_groups_stmt = self._get_all_user_ids_from_groups_query(all_group_ids)
        user_ids_from_roles_stmt = self._get_all_user_ids_from_roles_query(all_role_ids)

        union_stmt = union(user_ids_from_groups_stmt, user_ids_from_roles_stmt)
        user_ids_from_groups_and_roles = {id for (id,) in self.sa_session.execute(union_stmt)}
        unique_user_ids.update(user_ids_from_groups_and_roles)

        stmt = select(User).where(User.id.in_(unique_user_ids))
        return self.sa_session.scalars(stmt).all()  # type: ignore[return-value]

    def _get_all_user_ids_from_roles_query(self, role_ids: set[int]) -> Select:
        stmt = (
            select(UserRoleAssociation.user_id)
            .select_from(UserRoleAssociation)
            .where(UserRoleAssociation.role_id.in_(role_ids))
            .distinct()
        )
        return stmt

    def _get_all_user_ids_from_groups_query(self, group_ids: set[int]) -> Select:
        stmt = (
            select(UserGroupAssociation.user_id)
            .select_from(UserGroupAssociation)
            .where(UserGroupAssociation.group_id.in_(group_ids))
            .distinct()
        )
        return stmt

    def _expand_group_and_roles_ids(self, group_ids: set[int], role_ids: set[int]) -> tuple[set[int], set[int]]:
        """Given a set of group and roles IDs, it expands those sets (non-recursively) by including sub-groups or sub-roles
        indirectly associated with them.
        """
        processed_group_ids: set[int] = set()
        processed_role_ids: set[int] = set()

        while True:
            # Get group IDs associated with any of the given role IDs
            stmt = (
                select(GroupRoleAssociation.group_id)
                .select_from(GroupRoleAssociation)
                .where(GroupRoleAssociation.role_id.in_(role_ids))
                .distinct()
            )
            group_ids_from_roles = {id for (id,) in self.sa_session.execute(stmt) if id is not None}
            new_group_ids = group_ids_from_roles - processed_group_ids

            # Get role IDs associated with any of the given group IDs
            stmt = (
                select(GroupRoleAssociation.role_id)
                .select_from(GroupRoleAssociation)
                .where(GroupRoleAssociation.group_id.in_(group_ids))
                .distinct()
            )
            role_ids_from_groups = {id for (id,) in self.sa_session.execute(stmt) if id is not None}
            new_role_ids = role_ids_from_groups - processed_role_ids

            # Stop if there are no new group or role IDs to process
            if not new_group_ids and not new_role_ids:
                break

            # Add new group and role IDs to the respective sets
            group_ids.update(new_group_ids)
            role_ids.update(new_role_ids)

            # Add new group and role IDs to the processed sets
            processed_group_ids.update(new_group_ids)
            processed_role_ids.update(new_role_ids)

        return group_ids, role_ids


class RecursiveCTEStrategy(NotificationRecipientResolverStrategy):
    def resolve_users(self, recipients: NotificationRecipients) -> list[User]:
        # TODO Implement resolver using recursive CTEs?
        return []


# --------------------------------------
# Notification Channel Plugins Implementations


class NoOpNotificationChannelPlugin(NotificationChannelPlugin):
    def send(self, notification: Notification, user: User) -> None:
        return None


class TemplateFormats(StrEnum):
    HTML = "html"
    TXT = "txt"


class NotificationContext(BaseModel):
    """Information passed to the email template to render the body."""

    name: str
    user_email: str
    date: str
    hostname: str
    contact_email: str | None = None
    variant: str
    notification_settings_url: str | None = None
    content: AnyInternalNotificationContent
    workflow_name: str | None = None
    galaxy_url: str | None = None


class EmailNotificationTemplateBuilder(Protocol):
    config: GalaxyAppConfiguration
    notification: Notification
    user: User

    def __init__(self, config: GalaxyAppConfiguration, notification: Notification, user: User):
        self.config = config
        self.notification = notification
        self.user = user

    def get_content(self, template_format: TemplateFormats) -> AnyNotificationContent:
        """Processes the notification content to be rendered in the email body.

        This should be implemented by each concrete template builder.
        """
        raise NotImplementedError

    def get_subject(self) -> str:
        """Returns the subject of the email to be sent.

        This should be implemented by each concrete template builder.
        """
        raise NotImplementedError

    def build_context(self, template_format: TemplateFormats) -> NotificationContext:
        notification = self.notification
        user = self.user
        notification_date = notification.publication_time if notification.publication_time else notification.create_time
        galaxy_url = self.notification.galaxy_url or public_galaxy_url(self.config)
        hostname = (urlparse(galaxy_url).hostname if galaxy_url else None) or self.config.server_name
        notification_settings_url = (
            f"{galaxy_url}/user/notifications?preferences=true"
            if galaxy_url and not self.notification.email_only
            else None
        )
        contact_email = self.config.error_email_to or None
        return NotificationContext(
            name=user.username,
            user_email=user.email,
            date=notification_date.strftime("%B %d, %Y"),
            hostname=hostname,
            contact_email=contact_email,
            notification_settings_url=notification_settings_url,
            variant=notification.variant,
            content=self.get_content(template_format),
            galaxy_url=galaxy_url,
        )

    def get_template_path(self, template_format: TemplateFormats) -> str:
        """Returns the path of the template used to render the email body.

        Subclasses can override this to select a different template (e.g. a
        confirmation template for a specific recipient) without re-implementing
        the whole render pipeline.
        """
        return f"mail/notifications/{self.notification.category}-email.{template_format.value}"

    #: Whether the HTML body should be autoescaped. Defaults to ``True`` to
    #: secure templates that render raw user-supplied content. Templates that
    #: inject pre-rendered HTML (e.g. via ``to_html``) must opt out by setting
    #: this to ``False``; document the reason at the opt-out site.
    autoescape_html: bool = True

    def get_body(self, template_format: TemplateFormats) -> str:
        template_path = self.get_template_path(template_format)
        context = self.build_context(template_format)
        # Only autoescape when the builder opts in, and never for plain text.
        autoescape = self.autoescape_html and template_format == TemplateFormats.HTML
        return templates.render(
            template_path,
            context.model_dump(),
            self.config.templates_dir,
            autoescape=autoescape,
        )


class MessageEmailNotificationTemplateBuilder(EmailNotificationTemplateBuilder):
    # content['message'] is pre-rendered to HTML via to_html() and is marked
    # | safe in the template; the remaining fields (subject, name, hostname) are
    # raw/user-controlled, so keep autoescape on to escape them.
    autoescape_html = True
    markdown_to = {
        TemplateFormats.HTML: to_html,
        TemplateFormats.TXT: to_plain_text,
    }

    def get_content(self, template_format: TemplateFormats) -> AnyNotificationContent:
        content = MessageNotificationContent.model_construct(**self.notification.content)  # type: ignore[arg-type]
        content.message = self.markdown_to[template_format](content.message)
        return content

    def get_subject(self) -> str:
        content = MessageNotificationContent.model_construct(**self.notification.content)  # type: ignore[arg-type]
        return f"[Galaxy] New message: {content.subject}"


# The target of a Markdown link to a path on this Galaxy.
RELATIVE_MARKDOWN_LINK = re.compile(r"\]\((/[^)\s]*)")


def absolute_galaxy_url(galaxy_url: str | None, path: str) -> str:
    """Prefix a path on this Galaxy with its URL, for links that leave the browser session (e.g. in an email)."""
    if galaxy_url and path.startswith("/") and not path.startswith("//"):
        return f"{galaxy_url.rstrip('/')}{path}"
    return path


class WorkflowCompletionEmailNotificationTemplateBuilder(MessageEmailNotificationTemplateBuilder):
    content_model: type[WorkflowCompletionNotificationContent | ToolCompletionNotificationContent] = (
        WorkflowCompletionNotificationContent
    )

    def get_content(self, template_format: TemplateFormats) -> AnyNotificationContent:
        content = self.content_model.model_validate(self.notification.content)
        content.message = self.markdown_to[template_format](self._absolute_links(content.message))
        return content

    def _absolute_links(self, message: str) -> str:
        """Completion messages link to Galaxy pages by path; an email needs the server's URL in front."""
        galaxy_url = self.notification.galaxy_url
        return RELATIVE_MARKDOWN_LINK.sub(lambda link: f"]({absolute_galaxy_url(galaxy_url, link[1])}", message)

    def get_subject(self) -> str:
        content = cast(WorkflowCompletionNotificationContent, self.get_content(TemplateFormats.TXT))
        return f"[Galaxy] {content.subject}"

    def get_template_path(self, template_format: TemplateFormats) -> str:
        return f"mail/notifications/message-email.{template_format.value}"


class ToolCompletionEmailNotificationTemplateBuilder(WorkflowCompletionEmailNotificationTemplateBuilder):
    content_model = ToolCompletionNotificationContent


class NewSharedItemEmailNotificationTemplateBuilder(EmailNotificationTemplateBuilder):
    # item_name/owner_name are raw user-supplied strings; escape them in HTML.
    autoescape_html = True

    def get_content(self, template_format: TemplateFormats) -> AnyNotificationContent:
        content = NewSharedItemNotificationContent.model_construct(**self.notification.content)  # type: ignore[arg-type]
        return content

    def get_subject(self) -> str:
        content = cast(NewSharedItemNotificationContent, self.get_content(TemplateFormats.TXT))
        return f"[Galaxy] New {content.item_type} shared with you: {content.item_name}"


class StorageOperationEmailNotificationTemplateBuilder(EmailNotificationTemplateBuilder):
    # content['message'] is pre-rendered to HTML via to_html(); autoescape would
    # double-escape it, so this template must opt out.
    autoescape_html = False
    markdown_to = {
        TemplateFormats.HTML: to_html,
        TemplateFormats.TXT: to_plain_text,
    }

    def get_content(self, template_format: TemplateFormats) -> AnyNotificationContent:
        content = StorageOperationNotificationContent.model_construct(**self.notification.content)  # type: ignore[arg-type]
        content.message = self.markdown_to[template_format](content.message)
        content.run_url = absolute_galaxy_url(self.notification.galaxy_url, content.run_url)
        return content

    def get_subject(self) -> str:
        content = cast(StorageOperationNotificationContent, self.get_content(TemplateFormats.TXT))
        return f"[Galaxy] {content.subject}"


class ToolInstallationRequestEmailNotificationTemplateBuilder(EmailNotificationTemplateBuilder):
    _content: StoredToolInstallationRequestContent | None = None
    # Tool request fields are raw user input; escape them in the HTML body.
    autoescape_html = True

    def get_content(self, template_format: TemplateFormats) -> StoredToolInstallationRequestContent:
        # model_validate (not model_construct): the stored JSON holds the nested
        # tools as plain dicts, which must be coerced into RequestedTool models
        # for the attribute access in _tool_label/get_subject. The content is
        # format-independent for this builder and consulted several times per
        # email (subject, template selection, both bodies), so validate once.
        if self._content is None:
            self._content = StoredToolInstallationRequestContent.model_validate(self.notification.content)
        return self._content

    def _is_confirmation(self) -> bool:
        """Whether this email renders the request confirmation sent to the requester.

        The request handler stamps ``is_confirmation`` on the stored content when
        building the requester's copy, so the template is selected from a real
        content field rather than by re-inferring the recipient's identity from
        email-string matching at render time.
        """
        return self.get_content(TemplateFormats.TXT).is_confirmation

    def get_template_path(self, template_format: TemplateFormats) -> str:
        if self._is_confirmation():
            return f"mail/notifications/tool_installation_request_confirmation-email.{template_format.value}"
        return super().get_template_path(template_format)

    def build_context(self, template_format: TemplateFormats) -> NotificationContext:
        context = EmailNotificationTemplateBuilder.build_context(self, template_format)
        return context.model_copy(update={"workflow_name": self.get_content(template_format).workflow_name})

    #: Subject lines must stay well under the RFC 5322 998-char header limit;
    #: a space-free label (e.g. a long URL) cannot be folded by the mailer.
    _SUBJECT_LABEL_MAX_LENGTH = 100

    @classmethod
    def _tool_label(cls, tool: RequestedTool) -> str:
        """A display label for a requested tool: name, else shed id, else URL; truncated for header use."""
        label = tool.name or tool.tool_shed_id or tool.tool_url or "(unspecified)"
        if len(label) > cls._SUBJECT_LABEL_MAX_LENGTH:
            label = f"{label[:cls._SUBJECT_LABEL_MAX_LENGTH]}..."
        return label

    def get_subject(self) -> str:
        tools = self.get_content(TemplateFormats.TXT).tools
        if self._is_confirmation():
            if len(tools) == 1:
                return f"[Galaxy] Tool installation request submitted: {self._tool_label(tools[0])}"
            return f"[Galaxy] Tool installation request submitted ({len(tools)} tools)"
        if len(tools) == 1:
            return f"[Galaxy] Tool installation request: {self._tool_label(tools[0])}"
        return f"[Galaxy] Tool installation request ({len(tools)} tools)"


class EmailNotificationChannelPlugin(NotificationChannelPlugin):
    # Register the supported email templates here
    email_templates_by_category: dict[PersonalNotificationCategory, type[EmailNotificationTemplateBuilder]] = {
        PersonalNotificationCategory.message: MessageEmailNotificationTemplateBuilder,
        PersonalNotificationCategory.workflow_execution_completed: WorkflowCompletionEmailNotificationTemplateBuilder,
        PersonalNotificationCategory.tool_execution_completed: ToolCompletionEmailNotificationTemplateBuilder,
        PersonalNotificationCategory.new_shared_item: NewSharedItemEmailNotificationTemplateBuilder,
        PersonalNotificationCategory.storage_operation: StorageOperationEmailNotificationTemplateBuilder,
        PersonalNotificationCategory.tool_installation_request: ToolInstallationRequestEmailNotificationTemplateBuilder,
    }

    def send(self, notification: Notification, user: User, timeout: float | None = None) -> NotificationChannelOutcome:
        if not self.config.smtp_server:
            # util.send_mail only logs an error in this case, which would look like a sent email.
            log.warning("Not sending notification %s by email: no SMTP server is configured.", notification.id)
            return NotificationChannelOutcome.skipped
        if not user.email:
            log.warning("Not sending notification %s by email: user %s has no address.", notification.id, user.id)
            return NotificationChannelOutcome.skipped
        category = cast(PersonalNotificationCategory, notification.category)
        email_template_builder = self.email_templates_by_category.get(category)
        if email_template_builder is None:
            log.warning(f"No email template found for notification category '{notification.category}'.")
            return NotificationChannelOutcome.skipped
        template_builder = email_template_builder(self.config, notification, user)
        subject = template_builder.get_subject()
        text_body = template_builder.get_body(TemplateFormats.TXT)
        html_body = template_builder.get_body(TemplateFormats.HTML)
        util.send_mail(
            frm=self.config.email_from,
            to=user.email,
            subject=subject,
            body=text_body,
            config=self.config,
            html=html_body,
            **({"timeout": timeout} if timeout is not None else {}),
        )
        return NotificationChannelOutcome.sent
