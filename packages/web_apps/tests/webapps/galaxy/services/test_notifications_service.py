from unittest.mock import (
    MagicMock,
    Mock,
)

from sqlalchemy.exc import OperationalError

from galaxy.schema.notifications import NotificationCreateRequestBody
from galaxy.webapps.galaxy.services.notifications import NotificationService


def test_failed_confirmation_still_delivers_the_admin_request():
    notification_manager = MagicMock()
    request_manager = MagicMock()
    sse_manager = MagicMock()
    admin_request = MagicMock(name="admin_request")
    confirmation_request = MagicMock(name="confirmation_request")
    request_manager.build_user_sender_requests.return_value = [admin_request, confirmation_request]
    admin_response = MagicMock(name="admin_response")
    notification_manager.send_notification_internal.side_effect = [
        admin_response,
        OperationalError("INSERT INTO notification", {}, Exception("database is locked")),
    ]
    service = NotificationService(notification_manager, sse_manager, request_manager)

    response = service.send_notification(Mock(url_builder=None), Mock(spec=NotificationCreateRequestBody))

    assert response is admin_response
    notification_manager.ensure_notifications_enabled.assert_called_once()
    assert notification_manager.send_notification_internal.call_count == 2
    notification_manager.send_notification_internal.assert_any_call(admin_request, force_sync=False)
    notification_manager.send_notification_internal.assert_any_call(confirmation_request, force_sync=False)
