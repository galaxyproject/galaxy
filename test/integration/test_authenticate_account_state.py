"""API key retrieval through BaseAuth for accounts that are not activated yet."""

import re
from datetime import timedelta
from urllib.parse import urljoin

import requests

from galaxy import model
from galaxy_test.base.api_util import baseauth_headers
from galaxy_test.driver import integration_util

PASSWORD = "testpassword1"


class _AuthenticateAccountStateTestCase(integration_util.IntegrationTestCase):
    def _user(self, encoded_user_id: str) -> model.User:
        user = self._app.model.session.get(model.User, self._app.security.decode_id(encoded_user_id))
        assert user
        return user

    def _login_form_status(self, email: str) -> int:
        with requests.Session() as session:
            login_page = session.get(urljoin(self.url, "login/start"))
            csrf_token_match = re.search(r'session_csrf_token"?\s*[:=]\s*"(.*?)"', login_page.text)
            assert csrf_token_match, "session_csrf_token not found on login page"
            login_response = session.post(
                urljoin(self.url, "user/login"),
                data={"login": email, "password": PASSWORD, "session_csrf_token": csrf_token_match.group(1)},
            )
            return login_response.status_code

    def _baseauth(self, email: str, password: str = PASSWORD):
        return requests.get(self._api_url("authenticate/baseauth"), headers=baseauth_headers(email, password))

    def _assert_login_and_api_key_allowed(self, email: str):
        assert self._login_form_status(email) == 200
        response = self._baseauth(email)
        self._assert_status_code_is(response, 200)
        current_user = requests.get(self._api_url("users/current"), params={"key": response.json()["api_key"]})
        self._assert_status_code_is(current_user, 200)
        assert current_user.json()["email"] == email

    def _assert_login_and_api_key_refused(self, email: str):
        assert self._login_form_status(email) == 400
        response = self._baseauth(email)
        wrong_password_response = self._baseauth(email, "wrongpassword1")
        self._assert_status_code_is(wrong_password_response, 401)
        self._assert_status_code_is(response, 401)
        assert response.json() == wrong_password_response.json()


class TestAuthenticateInactiveUserIntegration(_AuthenticateAccountStateTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_activation_on"] = True
        config["activation_grace_period"] = 3

    def test_inactive_user_within_and_outside_grace_period(self):
        email = "auth_inactive_user_test@bx.psu.edu"
        user = self._setup_user(email, PASSWORD)
        assert not self._user(user["id"]).active
        self._assert_login_and_api_key_allowed(email)

        self._user(user["id"]).create_time -= timedelta(hours=4)
        self._app.model.session.commit()
        self._assert_login_and_api_key_refused(email)

        self._user(user["id"]).active = True
        self._app.model.session.commit()
        self._assert_login_and_api_key_allowed(email)


class TestAuthenticateInactiveUserWithoutGracePeriodIntegration(_AuthenticateAccountStateTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_activation_on"] = True
        config["activation_grace_period"] = 0

    def test_inactive_user(self):
        email = "auth_inactive_user_no_grace_period_test@bx.psu.edu"
        user = self._setup_user(email, PASSWORD)
        self._assert_login_and_api_key_refused(email)

        self._user(user["id"]).active = True
        self._app.model.session.commit()
        self._assert_login_and_api_key_allowed(email)
