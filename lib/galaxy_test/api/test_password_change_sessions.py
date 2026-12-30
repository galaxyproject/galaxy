from typing import Optional
from urllib.parse import urljoin

import requests

from galaxy_test.base.api_util import ADMIN_TEST_USER
from galaxy_test.base.decorators import (
    requires_admin,
    requires_new_user,
)
from ._framework import ApiTestCase

OLD_PASSWORD = "testpass"
NEW_PASSWORD = "newtestpass"


class TestPasswordChangeSessionsApi(ApiTestCase):
    @requires_new_user
    def test_password_change_with_api_key_ends_browser_sessions(self):
        email = "password-change-api-key@test.galaxyproject.org"
        with self._browser_session(email) as browser:
            user_id = self._logged_in_user(browser)["id"]
            with self._different_user(email):
                response = self._put(f"users/{user_id}/password/inputs", data=self._new_password(), json=True)
            self._assert_status_code_is(response, 200)
            assert self._logged_in_email(browser) is None
        assert self._password_is(email, NEW_PASSWORD)

    @requires_new_user
    def test_password_change_in_browser_ends_other_browser_sessions(self):
        email = "password-change-browser@test.galaxyproject.org"
        with self._browser_session(email) as browser, self._browser_session(email) as other_browser:
            user_id = self._logged_in_user(browser)["id"]
            response = browser.put(self._api_url(f"users/{user_id}/password/inputs"), json=self._new_password())
            self._assert_status_code_is(response, 200)
            assert self._logged_in_email(browser) == email
            assert self._logged_in_email(other_browser) is None

    @requires_new_user
    @requires_admin
    def test_admin_password_reset_ends_browser_sessions(self):
        email = "password-reset-by-admin@test.galaxyproject.org"
        with self._browser_session(email) as browser, self._browser_session(ADMIN_TEST_USER) as admin:
            user_id = self._logged_in_user(browser)["id"]
            response = admin.put(
                urljoin(self.url, "admin/reset_user_password"),
                params={"id": user_id},
                json={"password": NEW_PASSWORD, "confirm": NEW_PASSWORD},
            )
            self._assert_status_code_is(response, 200)
            assert self._logged_in_email(browser) is None
            assert self._logged_in_email(admin) == ADMIN_TEST_USER
        assert self._password_is(email, NEW_PASSWORD)

    def _new_password(self) -> dict[str, str]:
        return {"current": OLD_PASSWORD, "password": NEW_PASSWORD, "confirm": NEW_PASSWORD}

    def _logged_in_user(self, browser: requests.Session) -> dict:
        response = browser.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        return response.json()

    def _logged_in_email(self, browser: requests.Session) -> Optional[str]:
        return self._logged_in_user(browser).get("email")

    def _password_is(self, email: str, password: str) -> bool:
        return requests.get(self._api_url("authenticate/baseauth"), auth=(email, password)).ok
