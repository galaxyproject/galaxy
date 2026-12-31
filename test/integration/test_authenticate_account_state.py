"""API key retrieval for accounts that are not activated yet."""

import re
from urllib.parse import urljoin

import requests

from galaxy import model
from galaxy_test.base.api_util import baseauth_headers
from galaxy_test.driver import integration_util

PASSWORD = "testpassword1"


class _AuthenticateAccountStateTestCase(integration_util.IntegrationTestCase):
    def _activate(self, encoded_user_id: str) -> None:
        user = self._app.model.session.get(model.User, self._app.security.decode_id(encoded_user_id))
        assert user
        assert not user.active
        user.active = True
        self._app.model.session.commit()

    def _login(self, session: requests.Session, email: str) -> requests.Response:
        login_page = session.get(urljoin(self.url, "login/start"))
        csrf_token_match = re.search(r'session_csrf_token"?\s*[:=]\s*"(.*?)"', login_page.text)
        assert csrf_token_match, "session_csrf_token not found on login page"
        return session.post(
            urljoin(self.url, "user/login"),
            data={"login": email, "password": PASSWORD, "session_csrf_token": csrf_token_match.group(1)},
        )

    def _baseauth(self, email: str, password: str = PASSWORD) -> requests.Response:
        return requests.get(self._api_url("authenticate/baseauth"), headers=baseauth_headers(email, password))

    def _assert_api_key_works(self, api_key: str, email: str) -> None:
        current_user = requests.get(self._api_url("users/current"), params={"key": api_key})
        self._assert_status_code_is(current_user, 200)
        assert current_user.json()["email"] == email

    def _assert_baseauth_allowed(self, email: str) -> None:
        response = self._baseauth(email)
        self._assert_status_code_is(response, 200)
        self._assert_api_key_works(response.json()["api_key"], email)

    def _assert_baseauth_refused_like_wrong_password(self, email: str) -> None:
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

    def test_inactive_user_within_grace_period(self):
        email = "auth_inactive_user_test@bx.psu.edu"
        user = self._setup_user(email, PASSWORD)
        api_key_url = self._api_url(f"users/{user['id']}/api_key")
        self._assert_baseauth_refused_like_wrong_password(email)
        with requests.Session() as session:
            self._assert_status_code_is(self._login(session, email), 200)
            self._assert_status_code_is(session.get(api_key_url), 403)
            self._assert_status_code_is(session.post(api_key_url), 403)

            self._activate(user["id"])
            create_response = session.post(api_key_url)
            self._assert_status_code_is(create_response, 200)
            self._assert_api_key_works(create_response.json(), email)
        self._assert_baseauth_allowed(email)

    def test_admin_creates_api_key_for_inactive_user(self):
        email = "auth_inactive_user_admin_key_test@bx.psu.edu"
        user = self._setup_user(email, PASSWORD)
        create_response = self._post(f"users/{user['id']}/api_key", admin=True)
        self._assert_status_code_is(create_response, 200)
        self._assert_api_key_works(create_response.json(), email)
        self._assert_baseauth_refused_like_wrong_password(email)


class TestAuthenticateInactiveUserWithoutGracePeriodIntegration(_AuthenticateAccountStateTestCase):
    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["user_activation_on"] = True
        config["activation_grace_period"] = 0

    def test_inactive_user(self):
        email = "auth_inactive_user_no_grace_period_test@bx.psu.edu"
        user = self._setup_user(email, PASSWORD)
        with requests.Session() as session:
            self._assert_status_code_is(self._login(session, email), 400)
        self._assert_baseauth_refused_like_wrong_password(email)

        self._activate(user["id"])
        self._assert_baseauth_allowed(email)
