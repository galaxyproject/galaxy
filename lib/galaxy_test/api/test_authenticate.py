from urllib.parse import urljoin

from requests import (
    get,
    Request,
    Session,
)

from galaxy_test.base.api_util import baseauth_headers
from galaxy_test.base.decorators import requires_new_user
from galaxy_test.base.populators import skip_without_tool
from ._framework import ApiTestCase

TEST_USER_EMAIL = "auth_user_test@bx.psu.edu"
TEST_USER_PASSWORD = "testpassword1"
UNKNOWN_USER_EMAIL = "auth_unknown_user_test@bx.psu.edu"


class TestAuthenticateApi(ApiTestCase):
    @requires_new_user
    def test_auth(self):
        self._setup_user(TEST_USER_EMAIL, TEST_USER_PASSWORD)
        baseauth_url = self._api_url("authenticate/baseauth", use_key=False)
        headers = baseauth_headers(TEST_USER_EMAIL, TEST_USER_PASSWORD)
        auth_response = get(baseauth_url, headers=headers)
        self._assert_status_code_is(auth_response, 200)
        auth_dict = auth_response.json()
        self._assert_has_keys(auth_dict, "api_key")

        # Verify key...
        random_api_url = self._api_url("users", use_key=False)
        random_api_response = get(random_api_url, params=dict(key=auth_dict["api_key"]))
        self._assert_status_code_is(random_api_response, 200)

    @requires_new_user
    def test_auth_rejects_empty_password(self):
        self._setup_user(TEST_USER_EMAIL, TEST_USER_PASSWORD)
        baseauth_url = self._api_url("authenticate/baseauth", use_key=False)
        auth_response = get(baseauth_url, headers=baseauth_headers(TEST_USER_EMAIL, ""))
        self._assert_status_code_is(auth_response, 401)

    @requires_new_user
    def test_auth_response_same_for_wrong_password_and_unknown_user(self):
        self._setup_user(TEST_USER_EMAIL, TEST_USER_PASSWORD)
        baseauth_url = self._api_url("authenticate/baseauth", use_key=False)
        wrong_password_response = get(baseauth_url, headers=baseauth_headers(TEST_USER_EMAIL, "wrongpassword1"))
        unknown_user_response = get(baseauth_url, headers=baseauth_headers(UNKNOWN_USER_EMAIL, "wrongpassword1"))
        self._assert_status_code_is(wrong_password_response, 401)
        self._assert_status_code_is(unknown_user_response, 401)
        assert unknown_user_response.json() == wrong_password_response.json()

    @skip_without_tool("test_data_source")
    def test_tool_runner_session_cookie_handling(self):
        response = get(self.url)
        tool_runner_session_cookie = response.cookies["galaxytoolrunnersession"]
        galaxy_session_cookie = response.cookies["galaxysession"]
        assert tool_runner_session_cookie != galaxy_session_cookie
        root_response = get(self.url, cookies={"galaxytoolrunnersession": tool_runner_session_cookie})
        root_response.raise_for_status()
        # Browser will only send cookie to /tool_runner path, but let's make sure it isn't accepted.
        # Galaxy responds with a new session and sessioncookie in that case.
        # (We might want to redirect to the login page instead if require_login is set?)
        assert root_response.cookies["galaxysession"] != galaxy_session_cookie
        tool_runner_response = get(
            urljoin(self.url, "tool_runner?tool_id=test_data_source"),
            cookies={"galaxytoolrunnersession": tool_runner_session_cookie},
        )
        tool_runner_response.raise_for_status()
        # Verify that we're not returning the sessioncookie
        assert "galaxysession" not in tool_runner_response.cookies
        # Make sure history for original session received job
        current_history_json_response = get(
            urljoin(self.url, "history/current_history_json"), cookies={"galaxysession": galaxy_session_cookie}
        )
        current_history_json_response.raise_for_status()
        current_history = current_history_json_response.json()
        assert current_history["contents_active"]["active"] == 1

    def test_anon_history_creation(self):
        # First request:
        # We don't create any histories, just return a session cookie
        response = get(self.url)
        cookie = {"galaxysession": response.cookies["galaxysession"]}
        # Check that we don't have any histories (API doesn't auto-create new histories)
        histories_response = get(
            urljoin(
                self.url,
                "api/histories",
            )
        )
        assert not histories_response.json()
        # Second request, we know client follows conventions by including cookies,
        # default history is created.
        get(self.url, cookies=cookie)
        second_histories_response = get(
            urljoin(self.url, "history/current_history_json"),
            cookies=cookie,
        )
        assert second_histories_response.json()

    @requires_new_user
    def test_history_poll_in_flight_does_not_undo_login(self):
        self._setup_user(TEST_USER_EMAIL, TEST_USER_PASSWORD)
        with Session() as browser:
            browser.get(self.url)
            anonymous_cookie = {"galaxysession": browser.cookies["galaxysession"]}
            # The browser sends the poll before the login, with the cookie of the anonymous session ...
            poll = browser.prepare_request(Request("GET", urljoin(self.url, "history/current_history_json")))
            self._login_browser_session(browser, TEST_USER_EMAIL, TEST_USER_PASSWORD)
            # ... but Galaxy handles it after the login has invalidated that session.
            poll_response = browser.send(poll)
            self._assert_status_code_is(poll_response, 200)
            current_user = browser.get(self._api_url("users/current")).json()
            assert current_user.get("email") == TEST_USER_EMAIL
            assert poll_response.json() is None
        # A page load with the invalidated cookie still gets a new anonymous session.
        new_cookie = {"galaxysession": get(self.url, cookies=anonymous_cookie).cookies["galaxysession"]}
        assert new_cookie != anonymous_cookie
        assert "email" not in get(self._api_url("users/current"), cookies=new_cookie).json()
