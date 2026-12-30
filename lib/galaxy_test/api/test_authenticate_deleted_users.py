from requests import get

from galaxy_test.base.api_util import baseauth_headers
from galaxy_test.base.decorators import (
    requires_admin,
    requires_new_user,
)
from ._framework import ApiTestCase

TEST_USER_EMAIL_DELETED = "auth_deleted_user_test@bx.psu.edu"
TEST_USER_EMAIL_PURGED = "auth_purged_user_test@bx.psu.edu"
TEST_USER_PASSWORD = "testpassword1"


class TestAuthenticateDeletedUsersApi(ApiTestCase):
    @requires_admin
    @requires_new_user
    def test_baseauth_refuses_deleted_user(self):
        user = self._setup_user(TEST_USER_EMAIL_DELETED, TEST_USER_PASSWORD)
        self._assert_status_code_is(self._baseauth(TEST_USER_EMAIL_DELETED, TEST_USER_PASSWORD), 200)
        self._assert_status_code_is_ok(self._delete(f"users/{user['id']}", admin=True))
        self._assert_refused_like_wrong_password(TEST_USER_EMAIL_DELETED)

        self._assert_status_code_is_ok(self._post(f"users/deleted/{user['id']}/undelete", admin=True))
        self._assert_status_code_is(self._baseauth(TEST_USER_EMAIL_DELETED, TEST_USER_PASSWORD), 200)

    @requires_admin
    @requires_new_user
    def test_baseauth_refuses_purged_user(self):
        user = self._setup_user(TEST_USER_EMAIL_PURGED, TEST_USER_PASSWORD)
        self._assert_status_code_is_ok(self._delete(f"users/{user['id']}", admin=True))
        purge_response = self._delete(f"users/{user['id']}", params={"purge": "True"}, admin=True, json=True)
        self._assert_status_code_is_ok(purge_response)
        # Purging replaces the username, the password still matches.
        purged_user = self._get(f"users/{user['id']}", {"deleted": "True"}, admin=True).json()
        assert purged_user["purged"] is True, purged_user
        self._assert_refused_like_wrong_password(purged_user["username"])

    def _baseauth(self, identity: str, password: str):
        baseauth_url = self._api_url("authenticate/baseauth", use_key=False)
        return get(baseauth_url, headers=baseauth_headers(identity, password))

    def _assert_refused_like_wrong_password(self, identity: str):
        response = self._baseauth(identity, TEST_USER_PASSWORD)
        wrong_password_response = self._baseauth(identity, "wrongpassword1")
        self._assert_status_code_is(wrong_password_response, 401)
        self._assert_status_code_is(response, 401)
        assert response.json() == wrong_password_response.json()
