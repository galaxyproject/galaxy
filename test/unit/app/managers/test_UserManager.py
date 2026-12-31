"""
User Manager testing.

Executable directly using: python -m test.unit.managers.test_UserManager
"""

import logging
from datetime import timedelta
from typing import (
    cast,
    TYPE_CHECKING,
)
from unittest.mock import patch

import pytest
from sqlalchemy import (
    desc,
    select,
)

from galaxy import (
    exceptions,
    model,
    schema,
)
from galaxy.config import COMPLIANCE_LOGGER_NAME
from galaxy.managers import (
    base as base_manager,
    histories,
    users,
)
from galaxy.managers.api_keys import ApiKeyManager
from galaxy.managers.extra_preferences import ExtraPreferencesManager
from galaxy.schema.schema import UserUpdatePayload
from galaxy.security.passwords import check_password
from galaxy.security.vault import NullVault
from galaxy.util import now
from .base import BaseTestCase

if TYPE_CHECKING:
    from galaxy.webapps.base.webapp import GalaxyWebTransaction

# =============================================================================
default_password = "123456"
changed_password = "654321"
user2_data = dict(email="user2@user2.user2", username="user2", password=default_password)
user3_data = dict(email="user3@user3.user3", username="user3", password=default_password)
user4_data = dict(email="user4@user4.user4", username="user4", password=default_password)
uppercase_email_user = dict(email="USER5@USER5.USER5", username="USER5", password=default_password)


class FakeAuthnzManager:
    def __init__(self, users_by_token: dict[str, model.User]) -> None:
        self.users_by_token = users_by_token

    def match_access_token_to_user(self, sa_session, access_token: str) -> model.User | None:
        return self.users_by_token.get(access_token)


def assert_user_display_name_is(user: model.User, display_name: str | None) -> None:
    assert user.display_name == display_name


# =============================================================================
class TestUserManager(BaseTestCase):
    def test_framework(self):
        self.log("(for testing) should have admin_user, and admin_user is current")
        assert self.trans.user == self.admin_user

    def test_base(self):
        self.log("should be able to create a user")
        user2 = self.user_manager.create(**user2_data)
        assert isinstance(user2, model.User)
        assert user2.id is not None
        assert user2.email == user2_data["email"]
        assert check_password(default_password, user2.password)

        user3 = self.user_manager.create(**user3_data)

        self.log("should be able to query")
        users = self.trans.sa_session.scalars(select(model.User)).all()
        assert self.user_manager.list() == users

        assert self.user_manager.by_id(user2.id) == user2
        assert self.user_manager.by_ids([user3.id, user2.id]) == [user3, user2]

        self.log("should be able to limit and offset")
        assert self.user_manager.list(limit=1) == users[0:1]
        assert self.user_manager.list(offset=1) == users[1:]
        assert self.user_manager.list(limit=1, offset=1) == users[1:2]

        assert self.user_manager.list(limit=0) == []
        assert self.user_manager.list(offset=3) == []

        self.log("should be able to order")
        assert self.user_manager.list(order_by=(desc(model.User.create_time))) == [user3, user2, self.admin_user]

    def test_invalid_create(self):
        self.user_manager.create(**user2_data)

        self.log("emails must be unique")
        with self.assertRaises(exceptions.Conflict):
            self.user_manager.create(
                email=user2_data["email"],
                username="user2a",
                password=default_password,
            )
        self.log("emails must be case-insensitive unique")
        with self.assertRaises(exceptions.Conflict):
            self.user_manager.create(
                email=user2_data["email"].capitalize(),
                username="user2a",
                password=default_password,
            )
        self.log("usernames must be unique")
        with self.assertRaises(exceptions.Conflict):
            self.user_manager.create(
                email="user2a@user2.user2",
                username=user2_data["username"],
                password=default_password,
            )

    def test_trimming(self):
        self.log("emails must be trimmed")
        user2b, message = self.user_manager.register(
            cast("GalaxyWebTransaction", self.trans),
            email=" user2b@user2.user2 ",
            username="user2b",
            password=default_password,
            confirm=default_password,
        )
        assert message is None
        assert user2b.email == "user2b@user2.user2"
        self.log("usernames must be trimmed")
        user2c, message = self.user_manager.register(
            cast("GalaxyWebTransaction", self.trans),
            email="user2c@user2.user2",
            username=" user2c ",
            password=default_password,
            confirm=default_password,
        )
        assert message is None
        assert user2c.username == "user2c"

    def test_email_queries(self):
        user2 = self.user_manager.create(**user2_data)

        self.log("should be able to query by email")
        assert self.user_manager.by_email(user2_data["email"]) == user2

    def test_admin(self):
        user2 = self.user_manager.create(**user2_data)

        self.log("should be able to test whether admin")
        assert self.user_manager.is_admin(self.admin_user)
        assert not self.user_manager.is_admin(user2)
        assert self.user_manager.admins() == [self.admin_user]
        with self.assertRaises(exceptions.AdminRequiredException):
            self.user_manager.error_unless_admin(user2)
        assert self.user_manager.error_unless_admin(self.admin_user) == self.admin_user

    def test_admins_excludes_deleted_accounts(self):
        self.admin_user.deleted = True
        self.trans.sa_session.commit()
        assert self.user_manager.admins() == []

    def test_anonymous(self):
        anon = None
        user2 = self.user_manager.create(**user2_data)

        self.log("should be able to tell if a user is anonymous")
        with self.assertRaises(exceptions.AuthenticationFailed):
            self.user_manager.error_if_anonymous(anon)
        assert self.user_manager.error_if_anonymous(user2) == user2

    def test_current(self):
        user2 = self.user_manager.create(**user2_data)

        self.log("should be able to tell if a user is the current (trans) user")
        assert self.user_manager.current_user(self.trans) == self.admin_user
        assert self.user_manager.current_user(self.trans) != user2

    def test_change_password(self):
        self.log("should be able to change password")
        user2 = self.user_manager.create(**user2_data)
        encoded_id = self.app.security.encode_id(user2.id)
        assert isinstance(user2, model.User)
        assert user2.id is not None
        assert user2.email == user2_data["email"]
        assert check_password(default_password, user2.password)
        user, message = self.user_manager.change_password(self.trans)
        assert message == "Please provide a token or a user and password."
        user, message = self.user_manager.change_password(self.trans, id=encoded_id, current=changed_password)
        assert message == "Invalid current password."
        user, message = self.user_manager.change_password(
            self.trans, id=encoded_id, current=default_password, password=changed_password, confirm=default_password
        )
        assert message == "Passwords do not match."
        user, message = self.user_manager.change_password(
            self.trans, id=encoded_id, current=default_password, password=default_password, confirm=changed_password
        )
        assert message == "Passwords do not match."
        user, message = self.user_manager.change_password(
            self.trans, id=encoded_id, current=default_password, password=changed_password, confirm=changed_password
        )
        assert not check_password(default_password, user2.password)
        assert check_password(changed_password, user2.password)
        reset_user, prt = self.user_manager.get_reset_token(self.trans, user2.email)
        user, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=default_password, confirm=default_password
        )
        assert check_password(default_password, user2.password)
        assert not check_password(changed_password, user2.password)
        prt.expiration_time = now()
        user, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=default_password, confirm=default_password
        )
        assert message == "Invalid or expired password reset token, please request a new one."

    def test_change_password_refuses_token_of_deleted_user(self):
        user2 = self.user_manager.create(**user2_data)
        reset_user, prt = self.user_manager.get_reset_token(self.trans, user2.email)
        # Set the flag directly, as for a user deleted before deletion expired reset tokens.
        user2.deleted = True
        self.trans.sa_session.commit()
        user, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=changed_password, confirm=changed_password
        )
        assert user is None
        assert message == "Invalid or expired password reset token, please request a new one."
        assert check_password(default_password, user2.password)

    def _valid_session(self, user):
        galaxy_session = model.GalaxySession(user=user, is_valid=True)
        self.trans.sa_session.add(galaxy_session)
        self.trans.sa_session.commit()
        return galaxy_session

    def test_delete_revokes_sessions_and_reset_tokens(self):
        self.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        user2_session = self._valid_session(user2)
        user3_session = self._valid_session(user3)
        _, user2_token = self.user_manager.get_reset_token(self.trans, user2.email)
        _, user3_token = self.user_manager.get_reset_token(self.trans, user3.email)

        self.user_manager.delete(user2)

        self.trans.sa_session.expire_all()
        assert user2_session.is_valid is False
        assert user2_token.expiration_time <= now()
        assert user3_session.is_valid is True
        assert user3_token.expiration_time > now()

    def test_undelete_revokes_sessions_and_reset_tokens(self):
        self.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user2_session = self._valid_session(user2)
        _, user2_token = self.user_manager.get_reset_token(self.trans, user2.email)
        # Set the flag directly, as for a user deleted before deletion revoked their sessions.
        user2.deleted = True
        self.trans.sa_session.commit()

        self.user_manager.undelete(user2)

        self.trans.sa_session.expire_all()
        assert user2.deleted is False
        assert user2_session.is_valid is False
        assert user2_token.expiration_time <= now()

    def test_undelete_of_active_user_keeps_sessions(self):
        self.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user2_session = self._valid_session(user2)

        self.user_manager.undelete(user2)

        self.trans.sa_session.expire_all()
        assert user2_session.is_valid is True

    def test_login(self):
        self.log("should be able to validate user credentials")
        user2 = self.user_manager.create(**user2_data)
        self.app.security.encode_id(user2.id)
        assert isinstance(user2, model.User)
        assert user2.id is not None
        assert user2.email == user2_data["email"]
        assert check_password(default_password, user2.password)

    def test_empty_password(self):
        self.log("should be able to create a user with no password")
        user = self.user_manager.create(email="user@nopassword.com", username="nopassword")
        assert user.id is not None
        assert user.password is not None
        # should not be able to login with a null or empty password
        assert not check_password("", user.password)
        assert not check_password(None, user.password)

    def test_set_password_invalidates_sessions_of_a_caller_without_one(self):
        user = self.user_manager.create(**user2_data)
        session = model.GalaxySession(user=user, is_valid=True)
        self.trans.sa_session.add(session)
        self.trans.sa_session.commit()
        assert self.trans.galaxy_session is None

        self.user_manager.set_password(self.trans, user, changed_password, changed_password)

        assert check_password(changed_password, user.password)
        assert not session.is_valid

    def test_set_password_keeps_the_caller_session(self):
        user = self.user_manager.create(**user2_data)
        caller_session = model.GalaxySession(user=user, is_valid=True)
        other_session = model.GalaxySession(user=user, is_valid=True)
        self.trans.sa_session.add_all((caller_session, other_session))
        self.trans.sa_session.commit()
        self.mock_trans.galaxy_session = caller_session

        self.user_manager.set_password(self.trans, user, changed_password, changed_password)

        assert caller_session.is_valid
        assert not other_session.is_valid

    def test_set_password_rejects_mismatched_confirmation(self):
        user = self.user_manager.create(**user2_data)
        with pytest.raises(exceptions.RequestParameterInvalidException):
            self.user_manager.set_password(self.trans, user, changed_password, default_password)
        assert check_password(default_password, user.password)

    def test_set_password_without_confirmation(self):
        user = self.user_manager.create(**user2_data)
        self.user_manager.set_password(self.trans, user, changed_password)
        assert check_password(changed_password, user.password)

    def test_redeemed_token_cannot_be_reused(self):
        user = self.user_manager.create(**user2_data)
        _, prt = self.user_manager.get_reset_token(self.trans, user.email)
        redeemed, _ = self.user_manager.change_password(
            self.trans, token=prt.token, password=changed_password, confirm=changed_password
        )
        assert redeemed is user
        self.trans.sa_session.expire_all()

        _, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=default_password, confirm=default_password
        )
        assert message == "Invalid or expired password reset token, please request a new one."
        assert check_password(changed_password, user.password)

    def test_set_password_expires_outstanding_reset_tokens(self):
        user = self.user_manager.create(**user2_data)
        _, prt = self.user_manager.get_reset_token(self.trans, user.email)

        self.user_manager.set_password(self.trans, user, changed_password, changed_password)

        _, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=default_password, confirm=default_password
        )
        assert message == "Invalid or expired password reset token, please request a new one."
        assert check_password(changed_password, user.password)

    def test_requesting_a_token_again_returns_the_live_one(self):
        user = self.user_manager.create(**user2_data)
        _, first = self.user_manager.get_reset_token(self.trans, user.email)
        _, second = self.user_manager.get_reset_token(self.trans, user.email)
        assert second.token == first.token

        redeemed, _ = self.user_manager.change_password(
            self.trans, token=first.token, password=changed_password, confirm=changed_password
        )
        assert redeemed is user

    def test_requesting_a_token_after_expiry_issues_a_new_one(self):
        user = self.user_manager.create(**user2_data)
        _, first = self.user_manager.get_reset_token(self.trans, user.email)
        first.expiration_time = now() - timedelta(minutes=1)
        self.trans.sa_session.commit()

        _, second = self.user_manager.get_reset_token(self.trans, user.email)
        assert second.token != first.token
        assert second.expiration_time > now()

    def test_redeeming_a_token_expires_the_others(self):
        user = self.user_manager.create(**user2_data)
        first = model.PasswordResetToken(user)
        second = model.PasswordResetToken(user)
        self.trans.sa_session.add_all((first, second))
        self.trans.sa_session.commit()

        redeemed, _ = self.user_manager.change_password(
            self.trans, token=second.token, password=changed_password, confirm=changed_password
        )
        assert redeemed is user

        _, message = self.user_manager.change_password(
            self.trans, token=first.token, password=default_password, confirm=default_password
        )
        assert message == "Invalid or expired password reset token, please request a new one."

    def test_mismatched_confirmation_leaves_the_token_redeemable(self):
        user = self.user_manager.create(**user2_data)
        _, prt = self.user_manager.get_reset_token(self.trans, user.email)

        _, message = self.user_manager.change_password(
            self.trans, token=prt.token, password=changed_password, confirm=default_password
        )
        assert message == "Passwords do not match."

        redeemed, _ = self.user_manager.change_password(
            self.trans, token=prt.token, password=changed_password, confirm=changed_password
        )
        assert redeemed is user
        assert check_password(changed_password, user.password)

    def test_activation_email(self):
        self.log("should produce the activation email")
        self.user_manager.create(email="user@nopassword.com", username="nopassword")

        def validate_send_email(frm, to, subject, body, config, html=None):
            assert frm == "email_from"
            assert to == "user@nopassword.com"
            assert subject == "Galaxy Account Activation"
            assert "custom_activation_email_message" in body
            assert "Hello nopassword" in body
            assert "{'activation_token': 'activation_token', 'email': Markup('user@nopassword.com')}" in body

        with patch("galaxy.util.send_mail", side_effect=validate_send_email) as mock_send_mail:
            with patch("galaxy.util.hash_util.new_secure_hash_v2", return_value="activation_token") as mock_hash_util:
                result = self.user_manager.send_activation_email(self.trans, "user@nopassword.com", "nopassword")
                mock_send_mail.assert_called_once()
                mock_hash_util.assert_called_once()
        assert result is True

    def test_create_active_by_default_when_activation_off(self):
        self.app.config.user_activation_on = False
        user = self.user_manager.create(email="off@example.com", username="actoff")
        assert user.active is True

    def test_create_inactive_when_activation_on(self):
        self.app.config.user_activation_on = True
        user = self.user_manager.create(email="on@example.com", username="acton")
        assert user.active is False

    def test_create_trusted_email_active_despite_activation_on(self):
        self.app.config.user_activation_on = True
        user = self.user_manager.create(email="trust@example.com", username="trusted", trusted_email=True)
        assert user.active is True

    def test_create_sends_activation_email_only_when_inactive(self):
        self.app.config.user_activation_on = True
        with patch.object(self.user_manager, "send_activation_email") as mock_send:
            user = self.user_manager.create(
                email="mail@example.com", username="mailer", trans=self.trans, send_activation_email=True
            )
        assert user.active is False
        mock_send.assert_called_once_with(self.trans, "mail@example.com", "mailer")

    def test_create_skips_activation_email_when_trusted(self):
        self.app.config.user_activation_on = True
        with patch.object(self.user_manager, "send_activation_email") as mock_send:
            user = self.user_manager.create(
                email="trustmail@example.com",
                username="trustmail",
                trans=self.trans,
                trusted_email=True,
                send_activation_email=True,
            )
        assert user.active is True
        mock_send.assert_not_called()

    def test_update_email_sends_activation_email(self):
        self.app.config.user_activation_on = True
        user = self.user_manager.create(email="original@example.com", username="updater")

        with patch("galaxy.util.send_mail") as mock_send_mail:
            self.user_manager.update_email(self.trans, user, "updated@example.com", send_activation_email=True)
        # The activation email was sent to the new address ...
        mock_send_mail.assert_called_once()
        assert mock_send_mail.call_args.args[1] == "updated@example.com"
        # ... and the user can be found by the new email with an activation token.
        refreshed = self.user_manager.by_email("updated@example.com")
        assert refreshed is not None
        assert refreshed.activation_token is not None
        assert refreshed.active is False

    def test_update_email_strips_whitespace(self):
        user = self.user_manager.create(email="original@example.com", username="updater")
        self.user_manager.update_email(self.trans, user, "  updated@example.com  ", send_activation_email=False)
        assert user.email == "updated@example.com"

    def test_update_email_is_refused_for_non_admins_when_the_identity_is_external(self):
        user = self.user_manager.create(**user2_data)
        taken = self.user_manager.create(**user3_data)
        self.trans.set_user(user)
        self.mock_trans.user_is_admin = False
        for option in ("use_remote_user", "disable_local_accounts", "fixed_delegated_auth"):
            setattr(self.app.config, option, True)
            for new_email in ("changed@example.com", taken.email):
                with pytest.raises(exceptions.ConfigDoesNotAllowException):
                    self.user_manager.update_email(self.trans, user, new_email)
            setattr(self.app.config, option, False)
        assert user.email == user2_data["email"]

    def test_update_email_by_admins_or_identity_providers_when_the_identity_is_external(self):
        self.app.config.use_remote_user = True
        self.app.config.disable_local_accounts = True
        user = self.user_manager.create(**user2_data)
        self.trans.set_user(user)
        self.mock_trans.user_is_admin = False
        self.user_manager.update_email(self.trans, user, "from-idp@example.com", asserted_by_identity_provider=True)
        assert user.email == "from-idp@example.com"

        self.trans.set_user(self.admin_user)
        self.mock_trans.user_is_admin = True
        self.user_manager.update_email(self.trans, user, "from-admin@example.com")
        assert user.email == "from-admin@example.com"

    def test_update_email_for_non_admins_with_local_accounts(self):
        user = self.user_manager.create(**user2_data)
        self.trans.set_user(user)
        self.mock_trans.user_is_admin = False
        self.user_manager.update_email(self.trans, user, "changed@example.com")
        assert user.email == "changed@example.com"

    def test_update_email_to_an_admin_address_requires_an_admin_or_identity_provider(self):
        self.app.config.admin_users_list = [
            *self.app.config.admin_users_list,
            "first-admin@example.com",
            "second-admin@example.com",
        ]
        user = self.user_manager.create(**user2_data)
        self.trans.set_user(user)
        self.mock_trans.user_is_admin = False

        with pytest.raises(exceptions.RequestParameterInvalidException):
            self.user_manager.update_email(self.trans, user, "First-Admin@example.com")
        assert user.email == user2_data["email"]

        self.user_manager.update_email(self.trans, user, "first-admin@example.com", asserted_by_identity_provider=True)
        assert user.email == "first-admin@example.com"

        self.trans.set_user(self.admin_user)
        self.mock_trans.user_is_admin = True
        self.user_manager.update_email(self.trans, user, "second-admin@example.com")
        assert user.email == "second-admin@example.com"

    def test_update_email_changes_only_the_case(self):
        user = self.user_manager.create(**user2_data)
        self.user_manager.update_email(self.trans, user, user2_data["email"].upper())
        assert user.email == user2_data["email"].upper()

    def test_update_email_rejects_another_users_address_in_any_case(self):
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        with pytest.raises(exceptions.RequestParameterInvalidException):
            self.user_manager.update_email(self.trans, user3, user2.email.upper())

    def test_reset_email(self):
        self.log("should produce the password reset email")
        self.user_manager.create(email="user@nopassword.com", username="nopassword")

        def validate_send_email(frm, to, subject, body, config, html=None):
            assert frm == "email_from"
            assert to == "user@nopassword.com"
            assert subject == "Galaxy Password Reset"
            assert "reset your Galaxy password" in body
            # Without instance_access_url the email carries only the link's path.
            assert "(fake url): ('/login/start',), {'token': 'reset_token'}" in body

        with patch("galaxy.util.send_mail", side_effect=validate_send_email) as mock_send_mail:
            with patch("galaxy.model.secrets.token_hex", return_value="reset_token") as mock_token_hex:
                result = self.user_manager.send_reset_email(
                    cast("GalaxyWebTransaction", self.trans), dict(email="user@nopassword.com")
                )
                mock_send_mail.assert_called_once()
                mock_token_hex.assert_called_once()
        assert result is None

    def test_failed_password_reset_delivery_expires_the_token(self):
        user = self.user_manager.create(email="user@nopassword.com", username="nopassword")

        with patch("galaxy.util.send_mail", side_effect=OSError("smtp down")):
            self.user_manager.request_password_reset(
                self.trans, user.email, reset_url_for=lambda token: f"https://reset/{token}"
            )

        (prt,) = self.trans.sa_session.scalars(
            select(model.PasswordResetToken).where(model.PasswordResetToken.user_id == user.id)
        )
        assert prt.expiration_time <= now()

    def test_failed_password_reset_delivery_keeps_a_token_that_was_already_sent(self):
        user = self.user_manager.create(email="user@nopassword.com", username="nopassword")
        _, sent = self.user_manager.get_reset_token(self.trans, user.email)

        with patch("galaxy.util.send_mail", side_effect=OSError("smtp down")):
            self.user_manager.request_password_reset(
                self.trans, user.email, reset_url_for=lambda token: f"https://reset/{token}"
            )

        (prt,) = self.trans.sa_session.scalars(
            select(model.PasswordResetToken).where(model.PasswordResetToken.user_id == user.id)
        )
        assert prt.token == sent.token
        assert prt.expiration_time > now()

    def test_reset_email_user_deleted(self):
        self.trans.app.config.allow_user_deletion = True
        self.log("should not produce the password reset email if user is deleted")
        user_email = "user@nopassword.com"
        user = self.user_manager.create(email=user_email, username="nopassword")
        self.user_manager.delete(user)
        assert user.deleted is True
        message = self.user_manager.send_reset_email(cast("GalaxyWebTransaction", self.trans), {"email": user_email})
        assert message is None

    def test_update_display_name(self):
        user = self.user_manager.create(**user2_data)
        assert_user_display_name_is(user, None)

        self.log("display names should be updatable")
        self.user_manager.update_display_name(user, "Ada Lovelace")
        assert_user_display_name_is(user, "Ada Lovelace")

        self.log("surrounding whitespace should be stripped rather than rejected")
        self.user_manager.update_display_name(user, "  Ada Lovelace  ")
        assert_user_display_name_is(user, "Ada Lovelace")

        self.log("composed and decomposed spellings should be stored alike")
        self.user_manager.update_display_name(user, "Zoe\u0308 Mu\u0308ller")
        assert_user_display_name_is(user, "Zo\u00eb M\u00fcller")

        self.log("an empty display name should clear the field")
        self.user_manager.update_display_name(user, "")
        assert_user_display_name_is(user, None)
        self.user_manager.update_display_name(user, "Ada Lovelace")
        self.user_manager.update_display_name(user, "   ")
        assert_user_display_name_is(user, None)
        self.user_manager.update_display_name(user, "Ada Lovelace")
        self.user_manager.update_display_name(user, None)
        assert_user_display_name_is(user, None)

    def test_update_display_name_validation(self):
        user = self.user_manager.create(**user2_data)

        self.log("display names cannot contain text-direction characters")
        with self.assertRaises(exceptions.RequestParameterInvalidException):
            self.user_manager.update_display_name(user, "Ada\u202eLovelace")

        self.log("display names have a maximum length")
        with self.assertRaises(exceptions.RequestParameterInvalidException):
            self.user_manager.update_display_name(user, "N" * 256)

        assert_user_display_name_is(user, None)

    def test_display_names_need_not_be_unique(self):
        self.log("unlike usernames, two users may share a display name")
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        self.user_manager.update_display_name(user2, "Ada Lovelace")
        self.user_manager.update_display_name(user3, "Ada Lovelace")
        assert_user_display_name_is(user2, "Ada Lovelace")
        assert_user_display_name_is(user3, "Ada Lovelace")

    def _reset_email_body(self):
        self.mock_trans.request.host = "evil.example.net"
        self.user_manager.create(email="user@nopassword.com", username="nopassword")
        with patch("galaxy.util.send_mail") as mock_send_mail:
            with patch("galaxy.model.secrets.token_hex", return_value="reset_token"):
                assert (
                    self.user_manager.send_reset_email(
                        cast("GalaxyWebTransaction", self.trans), {"email": "user@nopassword.com"}
                    )
                    is None
                )
        return mock_send_mail.call_args.args[3]

    def test_reset_email_uses_instance_access_url(self):
        self.app.config.instance_access_url = "https://galaxy.example.org/"
        body = self._reset_email_body()
        assert "https://galaxy.example.org/login/start?token=reset_token" in body
        assert "evil.example.net" not in body

    def test_reset_email_without_instance_access_url_sends_path(self):
        body = self._reset_email_body()
        assert "(fake url): ('/login/start',), {'token': 'reset_token'}" in body
        assert "evil.example.net" not in body

    def _activation_email(self):
        self.mock_trans.request.host = "evil.example.net"
        self.user_manager.create(email="user@nopassword.com", username="nopassword")
        with patch("galaxy.util.send_mail") as mock_send_mail:
            with patch("galaxy.util.hash_util.new_secure_hash_v2", return_value="activation_token"):
                assert self.user_manager.send_activation_email(self.trans, "user@nopassword.com", "nopassword")
        return mock_send_mail.call_args.args[3], mock_send_mail.call_args.kwargs["html"]

    def test_activation_email_uses_instance_access_url(self):
        self.app.config.instance_access_url = "https://galaxy.example.org"
        body, html = self._activation_email()
        link = "https://galaxy.example.org/user/activate?activation_token=activation_token&email=user%40nopassword.com"
        assert link in body
        assert "at galaxy.example.org)" in body
        assert 'href="https://galaxy.example.org/user/activate?activation_token=activation_token' in html
        assert "evil.example.net" not in body + html

    def test_activation_email_without_instance_access_url_sends_path(self):
        body, html = self._activation_email()
        assert "(fake url): ('/user/activate',)" in body
        assert "qualified" not in body + html
        assert "at this Galaxy server)" in body
        assert "evil.example.net" not in body + html

    def test_get_user_by_identity(self):
        # return None if username/email not found
        assert self.user_manager.get_user_by_identity("xyz") is None
        uppercase_user = self.user_manager.create(**uppercase_email_user)
        assert uppercase_user.email == uppercase_email_user["email"]
        assert uppercase_user.username == uppercase_email_user["username"]
        assert self.user_manager.get_user_by_identity(uppercase_user.email) == uppercase_user
        assert self.user_manager.get_user_by_identity(uppercase_user.username) == uppercase_user
        # username matches need to be exact
        assert self.user_manager.get_user_by_identity(uppercase_email_user["username"].capitalize()) is None
        # Email lookups should be case-insensitive
        assert self.user_manager.get_user_by_identity(uppercase_email_user["email"].capitalize()) == uppercase_user

    def test_by_credentials(self):
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        api_key = ApiKeyManager(self.app).create_api_key(user2).key
        authnz_manager = FakeAuthnzManager({"good-token": user3})
        with patch.object(self.app, "authnz_manager", authnz_manager, create=True):
            self.log("an API key wins over an access token")
            assert self.user_manager.by_credentials(api_key, "good-token") == user2

            self.log("a bad API key raises, even with a good access token alongside")
            with pytest.raises(exceptions.AuthenticationFailed):
                self.user_manager.by_credentials("not-a-real-key", "good-token")

            self.log("an access token alone goes to the OIDC lookup")
            assert self.user_manager.by_credentials(None, "good-token") == user3
            assert self.user_manager.by_credentials(None, "unknown-token") is None

            self.log("no credentials means no user")
            assert self.user_manager.by_credentials(None, None) is None

    def test_user_can_do_run_as(self):
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        with patch.object(self.app.config, "api_allow_run_as", user2.email, create=True):
            assert self.user_manager.user_can_do_run_as(user2)
            assert not self.user_manager.user_can_do_run_as(user3)
            # The master API key's user has no email, but may always run as others.
            assert self.user_manager.user_can_do_run_as(schema.BootstrapAdminUser())
            # A Bearer token that matches no user reaches the run_as check with no user at all.
            assert not self.user_manager.user_can_do_run_as(None)

    def test_purge_deletes_oidc_tokens(self):
        self.log("purging a user should unlink their external identities")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        self.trans.sa_session.add(model.UserAuthnzToken(provider="google", uid="uid2", user=user2))
        self.trans.sa_session.commit()
        assert self._oidc_tokens_for(user2)

        self.user_manager.delete(user2)
        self.user_manager.purge(user2)

        assert self._oidc_tokens_for(user2) == []

    def test_purge_drops_activity(self):
        self.log("purging a user should drop their session details, chats, API keys and password reset tokens")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user3 = self.user_manager.create(**user3_data)
        api_key_manager = ApiKeyManager(self.app)
        for user in (user2, user3):
            self.trans.sa_session.add(
                model.GalaxySession(
                    user=user,
                    remote_addr="203.0.113.7",
                    remote_host="client.example.org",
                    referer="https://example.org/page",
                    is_valid=True,
                )
            )
            self.trans.sa_session.add(model.ChatExchange(user=user, message="a question"))
            self.trans.sa_session.add(model.PasswordResetToken(user))
            api_key_manager.create_api_key(user)
        self.trans.sa_session.commit()

        self.user_manager.purge(user2)
        self.trans.sa_session.expire_all()

        sessions = self._rows_for(model.GalaxySession, user2)
        assert [(s.remote_addr, s.remote_host, s.referer, s.is_valid) for s in sessions] == [(None, None, None, False)]
        assert self._chat_messages_for(user2) == []
        assert self._rows_for(model.ChatExchange, user2) == []
        assert self._rows_for(model.APIKeys, user2) == []
        assert self._rows_for(model.PasswordResetToken, user2) == []
        # Another user's rows are left alone.
        sessions = self._rows_for(model.GalaxySession, user3)
        assert [(s.remote_addr, s.is_valid) for s in sessions] == [("203.0.113.7", True)]
        assert self._chat_messages_for(user3) == ["a question"]
        assert [key.deleted for key in self._rows_for(model.APIKeys, user3)] == [False]
        assert len(self._rows_for(model.PasswordResetToken, user3)) == 1

    def test_purge_logs_compliance_event_with_user_id(self, caplog):
        self.log("purging a user should log the user ID, not their PII, to the compliance logger")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        self.user_manager.delete(user2)

        with caplog.at_level(logging.INFO, logger=COMPLIANCE_LOGGER_NAME):
            self.user_manager.purge(user2)

        compliance_messages = [r.getMessage() for r in caplog.records if r.name == COMPLIANCE_LOGGER_NAME]
        assert compliance_messages == [f"delete-user-event: {user2.id}"]

    def test_purge_deletes_user_first(self):
        self.log("purging a user who is not deleted should delete them and stop their active jobs")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user2_email = user2.email
        job = model.Job()
        job.user = user2
        job.state = model.Job.states.RUNNING
        self.trans.sa_session.add(job)
        self.trans.sa_session.commit()
        assert not user2.deleted

        self.user_manager.purge(user2)

        assert user2.deleted
        assert user2.purged
        assert user2.email != user2_email
        assert job.state == model.Job.states.DELETED

    def test_purge_without_flush_commits_nothing(self):
        self.log("purging a user should save the deletion, the stopped jobs and the redaction in one commit")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user2_email = user2.email
        job = model.Job()
        job.user = user2
        job.state = model.Job.states.RUNNING
        self.trans.sa_session.add(job)
        self.trans.sa_session.commit()

        self.user_manager.purge(user2, flush=False)
        self.trans.sa_session.rollback()

        assert not user2.deleted
        assert not user2.purged
        assert user2.email == user2_email
        assert job.state == model.Job.states.RUNNING

    def test_failed_purge_leaves_user_undeleted(self):
        self.log("a purge that fails part way should not leave the user deleted or their jobs stopped")
        self.trans.app.config.allow_user_deletion = True
        user2 = self.user_manager.create(**user2_data)
        user2_email = user2.email
        job = model.Job()
        job.user = user2
        job.state = model.Job.states.RUNNING
        self.trans.sa_session.add(job)
        self.trans.sa_session.commit()

        with patch("galaxy.managers.users._cleanup_nonprivate_user_roles", side_effect=RuntimeError("purge failed")):
            with pytest.raises(RuntimeError):
                self.user_manager.purge(user2)
        self.trans.sa_session.rollback()

        assert not user2.deleted
        assert not user2.purged
        assert user2.email == user2_email
        assert job.state == model.Job.states.RUNNING

    def test_purge_not_allowed_leaves_user_undeleted(self):
        self.log("a purge refused by the configuration should not delete the user either")
        self.trans.app.config.allow_user_deletion = False
        user2 = self.user_manager.create(**user2_data)

        with pytest.raises(exceptions.ConfigDoesNotAllowException):
            self.user_manager.purge(user2)

        assert not user2.deleted
        assert not user2.purged

    def test_new_remote_user_default_access_private(self):
        self.app.config.use_remote_user = True
        self.app.config.new_user_dataset_access_role_default_private = True
        user = self.user_manager.get_or_create_remote_user("remote@example.org")
        assert self._default_access_roles(user) == [self.app.security_agent.get_private_user_role(user)]

    def test_new_remote_user_default_access_public(self):
        self.app.config.use_remote_user = True
        self.app.config.new_user_dataset_access_role_default_private = False
        user = self.user_manager.get_or_create_remote_user("remote@example.org")
        assert user.default_permissions
        assert self._default_access_roles(user) == []

    def test_existing_remote_user_without_default_permissions_default_access_private(self):
        self.app.config.use_remote_user = True
        self.app.config.new_user_dataset_access_role_default_private = True
        user = model.User(email="remote@example.org", username="remote", password="*")
        self.trans.sa_session.add(user)
        self.trans.sa_session.commit()
        assert not user.default_permissions
        user = self.user_manager.get_or_create_remote_user("remote@example.org")
        assert self._default_access_roles(user) == [self.app.security_agent.get_private_user_role(user)]

    def test_existing_remote_user_without_default_permissions_keeps_existing_data(self):
        self.app.config.use_remote_user = True
        self.app.config.new_user_dataset_access_role_default_private = True
        security_agent = self.app.security_agent
        user = model.User(email="remote@example.org", username="remote", password="*")
        history = model.History(user=user)
        hda = model.HistoryDatasetAssociation(history=history, sa_session=self.trans.sa_session, create_dataset=True)
        self.trans.sa_session.add_all([user, history, hda])
        self.trans.sa_session.commit()
        private_role = security_agent.get_private_user_role(user, auto_create=True)
        security_agent.set_dataset_permission(
            hda.dataset, {security_agent.permitted_actions.DATASET_MANAGE_PERMISSIONS.action: [private_role]}
        )
        assert not user.default_permissions
        user = self.user_manager.get_or_create_remote_user("remote@example.org")
        assert self._default_access_roles(user) == [private_role]
        assert not history.default_permissions
        assert security_agent.dataset_is_public(hda.dataset)

    def _default_access_roles(self, user):
        access = self.app.security_agent.permitted_actions.DATASET_ACCESS.action
        return [dup.role for dup in user.default_permissions if dup.action == access]

    def _oidc_tokens_for(self, user):
        stmt = select(model.UserAuthnzToken).where(model.UserAuthnzToken.user_id == user.id)
        return list(self.trans.sa_session.scalars(stmt))

    def _rows_for(self, model_class, user):
        return list(self.trans.sa_session.scalars(select(model_class).where(model_class.user_id == user.id)))

    def _chat_messages_for(self, user):
        stmt = (
            select(model.ChatExchangeMessage.message)
            .join(model.ChatExchange)
            .where(model.ChatExchange.user_id == user.id)
        )
        return list(self.trans.sa_session.scalars(stmt))

    def test_logins_resolve_accounts_by_email(self):
        assert not self.user_manager.logins_resolve_accounts_by_email()
        for option in (
            "use_remote_user",
            "disable_local_accounts",
            "fixed_delegated_auth",
            "oidc_logins_associate_by_email",
        ):
            setattr(self.app.config, option, True)
            assert self.user_manager.logins_resolve_accounts_by_email()
            setattr(self.app.config, option, False)


# =============================================================================
class TestUserSerializer(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.user_serializer = users.UserSerializer(self.app, ExtraPreferencesManager(self.app.config, NullVault()))

    def test_views(self):
        user = self.user_manager.create(**user2_data)

        self.log("should have a summary view")
        summary_view = self.user_serializer.serialize_to_view(user, view="summary")
        self.assertKeys(summary_view, self.user_serializer.views["summary"])

        self.log("should have the summary view as default view")
        default_view = self.user_serializer.serialize_to_view(user, default_view="summary")
        self.assertKeys(default_view, self.user_serializer.views["summary"])

        self.log("should have a serializer for all serializable keys")
        for key in self.user_serializer.serializable_keyset:
            instantiated_attribute = getattr(user, key, None)
            assert key in self.user_serializer.serializers or isinstance(
                instantiated_attribute, self.TYPES_NEEDING_NO_SERIALIZERS
            ), f"No serializer for: {key} ({instantiated_attribute})"

    def test_views_and_keys(self):
        user = self.user_manager.create(**user2_data)

        self.log("should be able to use keys with views")
        serialized = self.user_serializer.serialize_to_view(user, view="summary", keys=["create_time"])
        self.assertKeys(serialized, self.user_serializer.views["summary"] + ["create_time"])

        self.log("should be able to use keys on their own")
        serialized = self.user_serializer.serialize_to_view(user, keys=["is_admin"])
        self.assertKeys(serialized, ["is_admin"])

    def test_serializers(self):
        user = self.user_manager.create(**user2_data)
        all_keys = list(self.user_serializer.serializable_keyset)
        serialized = self.user_serializer.serialize(user, all_keys, trans=self.trans)
        # pprint.pprint( serialized )

        self.log("everything serialized should be of the proper type")
        self.assertEncodedId(serialized["id"])
        self.assertDate(serialized["create_time"])
        self.assertDate(serialized["update_time"])
        assert isinstance(serialized["deleted"], bool)
        assert isinstance(serialized["purged"], bool)

        # assert isinstance(serialized['active'], bool)
        assert isinstance(serialized["is_admin"], bool)
        assert isinstance(serialized["total_disk_usage"], float)
        assert isinstance(serialized["nice_total_disk_usage"], str)
        assert isinstance(serialized["quota_percent"], (type(None), float))

        self.log("serialized should jsonify well")
        self.assertIsJsonifyable(serialized)


class TestCurrentUserSerializer(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.history_manager = self.app[histories.HistoryManager]
        self.user_serializer = users.CurrentUserSerializer(
            self.app, ExtraPreferencesManager(self.app.config, NullVault())
        )

    def test_anonymous(self):
        anonym = None
        # need a history here for total_disk_usage
        self.trans.set_history(self.history_manager.create())

        self.log("should be able to serialize anonymous user")
        serialized = self.user_serializer.serialize_to_view(anonym, view="detailed", trans=self.trans)
        self.assertKeys(serialized, ["id", "total_disk_usage", "nice_total_disk_usage", "quota_percent"])

        self.log("anonymous's id should be None")
        assert serialized["id"] is None
        self.log("everything serialized should be of the proper type")
        assert isinstance(serialized["total_disk_usage"], float)
        assert isinstance(serialized["nice_total_disk_usage"], str)
        assert isinstance(serialized["quota_percent"], (type(None), float))

        self.log("serialized should jsonify well")
        self.assertIsJsonifyable(serialized)


# =============================================================================
class TestUserDeserializer(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.deserializer = users.UserDeserializer(self.app)

    def _assertRaises_and_return_raised(self, exception_class, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except exception_class as exception:
            return exception
        raise AssertionError(f"{exception_class.__name__} not raised")

    def test_username_validation(self):
        user = self.user_manager.create(**user2_data)

        # self.log( "usernames can be unicode" ) #TODO: nope they can't
        # self.deserializer.deserialize( user, { 'username': 'Σίσυφος' }, trans=self.trans )

        self.log("usernames must be long enough and with no non-hyphen punctuation")
        exception = self._assertRaises_and_return_raised(
            base_manager.ModelDeserializingError,
            self.deserializer.deserialize,
            user,
            {"username": ""},
            trans=self.trans,
        )
        assert "Public name cannot be empty" in str(exception)
        with self.assertRaises(base_manager.ModelDeserializingError):
            self.deserializer.deserialize(
                user,
                {"username": "f,d,r,"},
                trans=self.trans,
            )

        self.log("usernames must be unique")
        self.user_manager.create(**user3_data)
        with self.assertRaises(base_manager.ModelDeserializingError):
            self.deserializer.deserialize(
                user,
                {"username": "user3"},
                trans=self.trans,
            )

        self.log("username should be updatable")
        new_name = "double-plus-good"
        self.deserializer.deserialize(user, {"username": new_name}, trans=self.trans)
        new_user = self.user_manager.by_id(user.id)
        assert new_user is not None
        assert new_user.username == new_name

    def test_legacy_username_update(self):
        user = self.user_manager.create(email="legacy@example.com", username="Legacy User")

        self.log("a username from before the current rule can be sent back unchanged with other updates")
        payload = UserUpdatePayload.model_validate({"username": "Legacy User", "email": "renamed@example.com"})
        self.deserializer.deserialize(user, payload.model_dump(exclude_unset=True), trans=self.trans)
        assert user.username == "Legacy User"
        assert user.email == "renamed@example.com"

        self.log("but the rule applies to any new username")
        payload = UserUpdatePayload.model_validate({"username": "Other User"})
        with self.assertRaises(base_manager.ModelDeserializingError):
            self.deserializer.deserialize(user, payload.model_dump(exclude_unset=True), trans=self.trans)
        with self.assertRaises(exceptions.RequestParameterInvalidException):
            self.user_manager.update_username(self.trans, user, "Other User")
        assert user.username == "Legacy User"

    def test_display_name_validation(self):
        user = self.user_manager.create(**user2_data)

        self.log("display names reject text-direction characters")
        with self.assertRaises(exceptions.RequestParameterInvalidException):
            self.deserializer.deserialize(user, {"display_name": "Ada\u202eLovelace"}, trans=self.trans)

        self.log("display names should be updatable and trimmed")
        self.deserializer.deserialize(user, {"display_name": "  Ada Lovelace  "}, trans=self.trans)
        new_user = self.user_manager.by_id(user.id)
        assert new_user is not None
        assert new_user.display_name == "Ada Lovelace"

        self.log("an empty display name clears the field")
        self.deserializer.deserialize(user, {"display_name": ""}, trans=self.trans)
        assert user.display_name is None

    def test_active_requires_admin(self):
        user = self.user_manager.create(**user2_data)
        user.active = False

        self.log("a non-admin cannot re-activate an account")
        self.mock_trans.user_is_admin = False
        with self.assertRaises(exceptions.AdminRequiredException):
            self.deserializer.deserialize(user, {"active": True}, trans=self.trans)
        assert user.active is False

        self.log("an admin can")
        self.mock_trans.user_is_admin = True
        self.deserializer.deserialize(user, {"active": True}, trans=self.trans)
        assert user.active is True


# =============================================================================
class TestAdminUserFilterParser(BaseTestCase):
    def set_up_managers(self):
        super().set_up_managers()
        self.filter_parser = users.AdminUserFilterParser(self.app)

    def test_parsable(self):
        self.log("the following filters should be parsable")
        self.assertORMFilter(self.filter_parser.parse_filter("email", "eq", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("email", "contains", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("email", "like", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("username", "eq", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("username", "contains", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("username", "like", "wot"))
        self.assertORMFilter(self.filter_parser.parse_filter("active", "eq", True))
        self.assertORMFilter(self.filter_parser.parse_filter("disk_usage", "le", 500000.00))
        self.assertORMFilter(self.filter_parser.parse_filter("disk_usage", "ge", 500000.00))
