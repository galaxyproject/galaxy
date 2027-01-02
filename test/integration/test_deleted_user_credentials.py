from urllib.parse import urljoin

import requests

from galaxy import model
from galaxy_test.driver import integration_util

USER_EMAIL = "user_for_deleted_reset_token_test@bx.psu.edu"
SESSION_USER_EMAIL = "user_for_deleted_session_test@bx.psu.edu"
INVALID_TOKEN_MESSAGE = "Invalid or expired password reset token, please request a new one."


class TestDeletedUserCredentialsIntegration(integration_util.IntegrationTestCase):
    def test_reset_token_issued_before_deletion_is_refused(self):
        user_id = self._setup_user(USER_EMAIL)["id"]
        token = self._issue_reset_token(user_id)

        self._assert_status_code_is_ok(self._delete(f"users/{user_id}", admin=True))
        self._assert_token_refused(token)

        self._assert_status_code_is_ok(self._post(f"users/deleted/{user_id}/undelete", admin=True))
        self._assert_token_refused(token)

    def test_api_request_invalidates_session_of_deleted_user(self):
        with self._browser_session(SESSION_USER_EMAIL) as session:
            current_user = session.get(self._api_url("users/current"))
            self._assert_status_code_is(current_user, 200)
            user_id = current_user.json()["id"]
            # Flip the flag in the database, bypassing UserManager.delete and undelete,
            # as for a session that outlived the deletion.
            self._set_deleted(user_id, True)
            self._assert_anonymous(session)
            self._set_deleted(user_id, False)
            self._assert_anonymous(session)

    def _set_deleted(self, encoded_user_id: str, deleted: bool):
        sa_session = self._app.model.session
        user = sa_session.get(model.User, self._app.security.decode_id(encoded_user_id))
        assert user
        user.deleted = deleted
        sa_session.commit()

    def _assert_anonymous(self, session):
        current_user = session.get(self._api_url("users/current"))
        self._assert_status_code_is(current_user, 200)
        assert "id" not in current_user.json(), current_user.json()

    def _issue_reset_token(self, encoded_user_id: str) -> str:
        sa_session = self._app.model.session
        user = sa_session.get(model.User, self._app.security.decode_id(encoded_user_id))
        reset_token = model.PasswordResetToken(user)
        sa_session.add(reset_token)
        sa_session.commit()
        return reset_token.token

    def _assert_token_refused(self, token: str):
        with requests.Session() as session:
            response = session.post(
                urljoin(self.url, "user/change_password"),
                json={"token": token, "password": "newpassword123", "confirm": "newpassword123"},
            )
            self._assert_status_code_is(response, 400)
            assert response.json()["err_msg"] == INVALID_TOKEN_MESSAGE
            current_user = session.get(self._api_url("users/current"))
            assert "id" not in current_user.json(), current_user.json()
