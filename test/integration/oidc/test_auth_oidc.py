"""Integration tests for OIDC login and account confirmation using Keycloak."""

import html
import json
import os
import re
import subprocess
import tempfile
import time
from contextlib import ExitStack
from string import Template
from typing import (
    ClassVar,
)
from urllib import parse

from galaxy import model
from galaxy.util import requests
from galaxy.util.user_input import validate_publicname_str
from galaxy.webapps.galaxy.controllers.authnz import LOGIN_NEXT_COOKIE_NAME
from galaxy_test.base.api import ApiTestInteractor
from galaxy_test.base.mcp_util import mcp_request
from galaxy_test.driver import integration_util

KEYCLOAK_ADMIN_USERNAME = "admin"
KEYCLOAK_ADMIN_PASSWORD = "admin"
KEYCLOAK_TEST_USERNAME = "gxyuser"
KEYCLOAK_TEST_PASSWORD = "gxypass"
# Outside the range Galaxy test servers pick their ports from (see
# galaxy_test.driver.driver_util) and below the kernel's ephemeral port range.
KEYCLOAK_HOST_PORT = 19443
KEYCLOAK_URL = f"https://localhost:{KEYCLOAK_HOST_PORT}/realms/gxyrealm"


# NOTE: redirect_uri has to include the Galaxy port, which the
#   test driver picks when the server starts. setUpClass sets
#   the real value on the running app.
OIDC_BACKEND_CONFIG_TEMPLATE = f"""<?xml version="1.0"?>
<OIDC>
    <provider name="$provider_name">
        <url>{KEYCLOAK_URL}</url>
        <oidc_endpoint>{KEYCLOAK_URL}</oidc_endpoint>
        <client_id>gxyclient</client_id>
        <client_secret>dummyclientsecret</client_secret>
        <redirect_uri>dummy_url</redirect_uri>
        <enable_idp_logout>true</enable_idp_logout>
        <accepted_audiences>gxyclient</accepted_audiences>
        $extra_provider_config
    </provider>
</OIDC>
"""

# Debug authentication pipeline that saves access token data
#   for testing
DEBUG_AUTH_PIPELINE_EXTRA = ("galaxy.authnz.util.debug_access_token_data",)


KEYCLOAK_IMAGE = "keycloak/keycloak:26.2"
KEYCLOAK_TEST_IMAGE = "galaxy-test-keycloak:26.2"
KEYCLOAK_DATA_DIR = "/opt/keycloak/data/import"
# Build the server and import the realm once, into an image. A plain ``start --import-realm`` does
# both in every container and also creates the database schema, which takes minutes on a busy runner.
KEYCLOAK_DOCKERFILE = f"""FROM {KEYCLOAK_IMAGE}
COPY galaxy-realm-export.json keycloak-server.crt.pem keycloak-server.key.pem {KEYCLOAK_DATA_DIR}/
RUN /opt/keycloak/bin/kc.sh build --db=dev-file \\
    && KC_BOOTSTRAP_ADMIN_USERNAME={KEYCLOAK_ADMIN_USERNAME} KC_BOOTSTRAP_ADMIN_PASSWORD={KEYCLOAK_ADMIN_PASSWORD} \\
    /opt/keycloak/bin/kc.sh import --optimized --file {KEYCLOAK_DATA_DIR}/galaxy-realm-export.json
"""


def build_keycloak_image():
    # Docker's build cache makes this a no-op once the image exists.
    subprocess.run(
        ["docker", "build", "--quiet", "--tag", KEYCLOAK_TEST_IMAGE, "--file", "-", os.path.dirname(__file__)],
        input=KEYCLOAK_DOCKERFILE,
        text=True,
        check=True,
        stdout=subprocess.DEVNULL,
    )


def keycloak_container_state(container_name):
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{json .State}}", container_name], capture_output=True, text=True
    )
    if result.returncode:
        return {"Status": "missing", "Error": result.stderr.strip()}
    return json.loads(result.stdout)


def keycloak_not_ready_error(container_name, message, last_response, state):
    logs = subprocess.run(
        ["docker", "logs", "--timestamps", "--tail", "50", container_name],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ).stdout
    return RuntimeError(
        f"Keycloak {message}\nLast response: {last_response}\nContainer state: {json.dumps(state)}\n"
        f"Last container log lines:\n{logs}"
    )


def wait_till_keycloak_ready(container_name, url, timeout):
    start = time.time()
    last_response = "none"
    while time.time() - start < timeout:
        try:
            response = requests.get(url, verify=False, timeout=(1, 5))
            if response.status_code in (200, 302):  # allow redirect to login etc.
                return
            last_response = f"HTTP {response.status_code}"
        except requests.exceptions.RequestException as e:
            last_response = repr(e)
        state = keycloak_container_state(container_name)
        if state["Status"] != "running":
            raise keycloak_not_ready_error(
                container_name, "container stopped before it was ready", last_response, state
            )
        time.sleep(1)
    raise keycloak_not_ready_error(
        container_name,
        f"did not become ready in {timeout} seconds",
        last_response,
        keycloak_container_state(container_name),
    )


def start_keycloak_docker(container_name):
    build_keycloak_image()
    # No --rm, so a container that exits early keeps its logs; stop_keycloak_docker removes it.
    START_KEYCLOAK_DOCKER = [
        "docker",
        "run",
        "-p",
        f"{KEYCLOAK_HOST_PORT}:8443",
        "-d",
        "--name",
        container_name,
        "-e",
        "KC_HOSTNAME_STRICT=false",
        KEYCLOAK_TEST_IMAGE,
        "start",
        "--optimized",
        f"--https-certificate-file={KEYCLOAK_DATA_DIR}/keycloak-server.crt.pem",
        f"--https-certificate-key-file={KEYCLOAK_DATA_DIR}/keycloak-server.key.pem",
    ]
    subprocess.check_call(START_KEYCLOAK_DOCKER)


def stop_keycloak_docker(container_name):
    subprocess.check_call(["docker", "rm", "-f", container_name])


class AbstractTestCases:
    @integration_util.skip_unless_docker()
    class BaseKeycloakIntegrationTestCase(integration_util.IntegrationTestCase):
        # regex to find the action attribute on the HTML login page
        #   returned by Keycloak
        REGEX_KEYCLOAK_LOGIN_ACTION = re.compile(r"action=\"(.*?)\"\s+")
        REGEX_GALAXY_CSRF_TOKEN = re.compile(r"session_csrf_token = \"(.*)\"")
        container_name: ClassVar[str]
        backend_config_file: ClassVar[str]
        provider_name: ClassVar[str]
        extra_provider_config: ClassVar[str] = ""
        saved_env_vars: ClassVar[dict[str, str | None]]
        keycloak_cleanup: ClassVar[ExitStack]

        @classmethod
        def setUpClass(cls):
            # pytest skips tearDownClass when setUpClass raises, so undo each step on failure: a
            # leftover container holds the Keycloak port and the CA bundle variables break HTTPS.
            with ExitStack() as cleanup:
                cls.backend_config_file = cls.generate_oidc_config_file(provider_name=cls.provider_name)
                cleanup.callback(os.remove, cls.backend_config_file)

                # By default, the oidc callback must be done over a secure transport, so
                # we forcibly disable it for now
                cls.disableOauthlibHttps()
                cleanup.callback(cls.restoreOauthlibHttps)
                cls.container_name = f"{cls.__name__}_container"
                # Registered first because docker run can fail after creating the container.
                cleanup.callback(stop_keycloak_docker, cls.container_name)
                start_keycloak_docker(container_name=cls.container_name)
                wait_till_keycloak_ready(
                    cls.container_name, f"{KEYCLOAK_URL}/.well-known/openid-configuration", timeout=180
                )

                super().setUpClass()
                # Restart the test driver to parse the OIDC config file
                cls._test_driver.restart(config_object=cls, handle_config=cls.handle_galaxy_oidc_config_kwds)
                server_wrapper = cls._test_driver.server_wrappers[0]
                app = cls._test_driver.app
                assert app and app.authnz_manager
                backend_config = app.authnz_manager.oidc_backends_config[cls.provider_name]
                prefix = server_wrapper.prefix.rstrip("/")
                backend_config["redirect_uri"] = (
                    f"http://{server_wrapper.host}:{server_wrapper.port}{prefix}/authnz/{cls.provider_name}/callback"
                )
                cls.keycloak_cleanup = cleanup.pop_all()

        @classmethod
        def generate_oidc_config_file(cls, provider_name="keycloak"):
            with tempfile.NamedTemporaryFile("w+t", delete=False) as tmp_file:
                data = Template(OIDC_BACKEND_CONFIG_TEMPLATE).safe_substitute(
                    provider_name=provider_name,
                    extra_provider_config=cls.extra_provider_config,
                )
                tmp_file.write(data)
                return tmp_file.name

        @classmethod
        def tearDownClass(cls):
            cls.keycloak_cleanup.close()

            super().tearDownClass()

        @classmethod
        def disableOauthlibHttps(cls):
            env_vars = {
                "OAUTHLIB_INSECURE_TRANSPORT": "true",
                "REQUESTS_CA_BUNDLE": os.path.dirname(__file__) + "/keycloak-server.crt.pem",
                "SSL_CERT_FILE": os.path.dirname(__file__) + "/keycloak-server.crt.pem",
            }
            cls.saved_env_vars = {key: os.environ.get(key) for key in env_vars}
            os.environ.update(env_vars)

        @classmethod
        def restoreOauthlibHttps(cls):
            for key, value in cls.saved_env_vars.items():
                if value is not None:
                    os.environ[key] = value
                else:
                    del os.environ[key]

        @classmethod
        def handle_galaxy_oidc_config_kwds(cls, config):
            config["enable_oidc"] = True
            config["oidc_config_file"] = os.path.join(os.path.dirname(__file__), "oidc_config.xml")
            config["oidc_backends_config_file"] = cls.backend_config_file
            config["oidc_auth_pipeline_extra"] = DEBUG_AUTH_PIPELINE_EXTRA

        def _get_interactor(self, api_key=None, allow_anonymous=False) -> "ApiTestInteractor":
            return super()._get_interactor(api_key=None, allow_anonymous=True)

        def _start_oidc_login(self, session=None, next=None):
            session = session or requests.Session()
            response = session.get(f"{self.url}authnz/{self.provider_name}/login", params={"next": next})
            provider_url = response.json()["redirect_uri"]
            return session, provider_url

        def _visit_keycloak_login_page(self, session=None, next=None):
            session, provider_url = self._start_oidc_login(session=session, next=next)
            response = session.get(provider_url, verify=False)
            return session, response

        def _clear_galaxy_session_cookies(self, session):
            for cookie in list(session.cookies):
                if cookie.name == "galaxysession":
                    session.cookies.clear(domain=cookie.domain, path=cookie.path, name=cookie.name)

        def _login_via_keycloak(
            self,
            username,
            password,
            expected_codes=None,
            save_cookies=False,
            session=None,
            follow_callback=True,
            next=None,
        ):

            if expected_codes is None:
                expected_codes = [200, 404]
            session, response = self._visit_keycloak_login_page(session=session, next=next)
            matches = self.REGEX_KEYCLOAK_LOGIN_ACTION.search(response.text)
            assert matches
            auth_url = html.unescape(str(matches.group(1)))
            response = session.post(
                auth_url,
                data={"username": username, "password": password},
                verify=False,
                allow_redirects=follow_callback,
            )
            assert response.status_code in expected_codes, response
            if save_cookies:
                self.galaxy_interactor.cookies = session.cookies
            return session, response

        def _callback_location(self, username, next):
            session, response = self._login_via_keycloak(
                username, KEYCLOAK_TEST_PASSWORD, expected_codes=[302], follow_callback=False, next=next
            )
            response = session.get(response.headers["Location"], allow_redirects=False)
            self._assert_status_code_is(response, 302)
            return session, response.headers["Location"]

        def _assert_login_next_cookie_reset(self, session):
            # The cookie value "/" is sent quoted.
            assert (session.cookies.get(LOGIN_NEXT_COOKIE_NAME) or "").strip('"') == "/"

        def _csrf_token(self, session):
            response = session.get(f"{self.url}login/start")
            self._assert_status_code_is(response, 200)
            match = self.REGEX_GALAXY_CSRF_TOKEN.search(response.text)
            assert match
            return match.group(1)

        def _assert_no_account(self, username):
            sa_session = self._app.model.session
            assert sa_session.query(model.User).filter_by(email=f"{username}@galaxy.org").count() == 0

        def _begin_confirmation(self, username, next=None):
            session, response = self._login_via_keycloak(
                username, KEYCLOAK_TEST_PASSWORD, expected_codes=[302], follow_callback=False, next=next
            )
            callback_url = response.headers["Location"]
            response = session.get(callback_url, allow_redirects=False)
            self._assert_status_code_is(response, 302)
            location = parse.urlsplit(response.headers["Location"])
            assert location.path == f"{parse.urlsplit(self.url).path}login/start"
            query = parse.parse_qs(location.query)
            assert set(query) == {"confirm", "provider", "confirmation_id"}
            assert query["confirm"] == ["true"]
            assert query["provider"] == ["keycloak"]
            self._assert_no_account(username)
            response = session.get(f"{self.url}api/users/current")
            self._assert_status_code_is(response, 200)
            assert "email" not in response.json()
            return session, query["confirmation_id"][0]

        def _submit_confirmation(self, session, identifier, *, cancel=False):
            action = "cancel_user_creation" if cancel else "create_user"
            return session.post(
                f"{self.url}authnz/keycloak/{action}",
                data={"confirmation_id": identifier, "session_csrf_token": self._csrf_token(session)},
                allow_redirects=False,
            )


class TestGalaxyOIDCLoginIntegration(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    """
    Test Galaxy's keycloak-based OIDC login integration.

    This test now uses the unified PSA-based Keycloak backend.
    """

    provider_name = "keycloak"

    @classmethod
    def handle_galaxy_oidc_config_kwds(cls, config):
        super().handle_galaxy_oidc_config_kwds(config)
        config["allowed_login_redirect_hosts"] = "tools.example.org"
        config["enable_mcp_server"] = True

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["allow_user_deletion"] = True

    def _get_keycloak_access_token(
        self, client_id="gxyclient", username=KEYCLOAK_TEST_USERNAME, password=KEYCLOAK_TEST_PASSWORD, scopes=None
    ):
        data = {
            "client_id": client_id,
            "client_secret": "dummyclientsecret",
            "grant_type": "password",
            "username": username,
            "password": password,
            "scope": scopes or [],
        }
        response = requests.post(f"{KEYCLOAK_URL}/protocol/openid-connect/token", data=data, verify=False)
        return response.json()["access_token"]

    def test_oidc_login_new_user(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        # Should have redirected back if auth succeeded
        parsed_url = parse.urlparse(response.url)
        assert parsed_url.path == "/user/external_ids"
        notification = parse.parse_qs(parsed_url.query)["notification"][0]
        assert "Your Keycloak identity has been linked to your Galaxy account." in notification
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"

    def test_oidc_first_login_from_deep_link_lands_on_destination(self):
        session, location = self._callback_location("gxyuser_new_no_fixed", next="/workflows/list")
        assert parse.urljoin(self.url, location) == f"{self.url}workflows/list"
        self._assert_login_next_cookie_reset(session)
        response = session.get(f"{self.url}api/users/current")
        assert response.json()["email"] == "gxyuser_new_no_fixed@galaxy.org"

    def test_oidc_first_login_with_refused_destination_lands_on_linked_identities(self):
        session, location = self._callback_location("gxyuser_brand_new", next="https://evil.example.com/back")
        parsed_url = parse.urlsplit(location)
        assert parsed_url.path == "/user/external_ids"
        assert "notification" in parse.parse_qs(parsed_url.query)
        response = session.get(f"{self.url}api/users/current")
        assert response.json()["email"] == "gxyuser_brand_new@galaxy.org"

    def test_oidc_login_returns_to_allowed_destination(self):
        # Link the identity first, so the login below is a repeat login.
        self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD)
        destination = "https://tools.example.org/back?confirm=true&next=/login/start"
        session, response = self._login_via_keycloak(
            KEYCLOAK_TEST_USERNAME,
            KEYCLOAK_TEST_PASSWORD,
            expected_codes=[302],
            follow_callback=False,
            next=destination,
        )
        response = session.get(response.headers["Location"], allow_redirects=False)
        self._assert_status_code_is(response, 302)
        assert response.headers["Location"] == destination
        response = session.get(f"{self.url}api/users/current")
        assert response.json()["email"] == "gxyuser@galaxy.org"

    def test_oidc_login_username_sanitization(self):
        """Test that OIDC usernames with special characters are properly sanitized."""
        _, response = self._login_via_keycloak("rincewind_test", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "rincewind@galaxy.org"

        username = response.json()["username"]
        error = validate_publicname_str(username)
        assert error == "", f"OIDC-created username '{username}' is invalid: {error}"
        assert "(" not in username, f"Username '{username}' should not contain parentheses"
        assert ")" not in username, f"Username '{username}' should not contain parentheses"
        assert " " not in username, f"Username '{username}' should not contain spaces"
        assert username == username.lower(), f"Username '{username}' should be lowercase"

    def test_oidc_login_repeat_no_notification(self):
        """
        Test that repeat logins do NOT show the 'identity has been linked' notification.
        """
        # If this is the first time gxyuser logs in, it will show notification
        # Otherwise (if test_oidc_login_new_user ran first), it won't
        # Either way, the second login should NOT show notification

        # First login in this test
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # Second login (repeat) - should NOT show notification
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        query_params = parse.parse_qs(parsed_url.query)
        assert "notification" not in query_params, "Repeat login should not show 'linked' notification"

        # Verify user is still logged in
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"

    def test_oidc_login_existing_user(self):
        # pre-create a user account manually
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_existing@galaxy.org", username="precreated_user")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        try:
            sa_session.commit()
        except Exception:
            # User already exists
            pass

        # login with the corresponding OIDC user
        _, response = self._login_via_keycloak("gxyuser_existing", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # Should prompt user to associate accounts
        parsed_url = parse.urlparse(response.url)
        provider = parse.parse_qs(parsed_url.query)["connect_external_provider"][0]
        assert "keycloak" == provider

        # user should not have been logged in
        response = self._get("users/current")
        assert "id" not in response.json()

    def _logged_in_user(self, session) -> dict:
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        return response.json()

    def _delete_user(self, email, purge=False):
        sa_session = self._app.model.session
        user = sa_session.query(model.User).filter_by(email=email).one()
        user_manager = self._app.user_manager
        user_manager.delete(user)
        if purge:
            user_manager.purge(user)

    def test_oidc_purged_user_can_sign_up_again(self):
        session, _ = self._login_via_keycloak("gxyuser_brand_new", KEYCLOAK_TEST_PASSWORD)
        purged_user_id = self._logged_in_user(session)["id"]
        self._delete_user("gxyuser_brand_new@galaxy.org", purge=True)

        session, _ = self._login_via_keycloak("gxyuser_brand_new", KEYCLOAK_TEST_PASSWORD)
        user = self._logged_in_user(session)
        assert user["email"] == "gxyuser_brand_new@galaxy.org"
        assert user["id"] != purged_user_id

    def test_oidc_deleted_user_cannot_log_in(self):
        session, _ = self._login_via_keycloak("gxyuser_new_no_fixed", KEYCLOAK_TEST_PASSWORD)
        assert self._logged_in_user(session)["email"] == "gxyuser_new_no_fixed@galaxy.org"
        self._delete_user("gxyuser_new_no_fixed@galaxy.org")

        session, response = self._login_via_keycloak("gxyuser_new_no_fixed", KEYCLOAK_TEST_PASSWORD)
        assert "This account has been marked deleted" in response.text
        assert "id" not in self._logged_in_user(session)

        access_token = self._get_keycloak_access_token(username="gxyuser_new_no_fixed")
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)
        assert "User account is deactivated" in response.json()["err_msg"]

    def test_oidc_login_decode_access_token(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"

        sa_session = self._app.model.session
        user = sa_session.query(model.User).filter_by(email="gxyuser@galaxy.org").one()
        social = next((s for s in user.social_auth if s.provider == "keycloak"), None)
        assert social is not None
        extra_data = social.extra_data
        assert extra_data is not None
        assert "access_token_decoded" in extra_data
        assert "realm_access" in extra_data["access_token_decoded"]

    def test_oidc_refreshes_expiring_token(self):
        session, _ = self._login_via_keycloak("rincewind_test", KEYCLOAK_TEST_PASSWORD)
        sa_session = self._app.model.session
        user = sa_session.query(model.User).filter_by(email="rincewind@galaxy.org").one()
        association = sa_session.query(model.UserAuthnzToken).filter_by(user_id=user.id, provider="keycloak").one()
        # The keycloak backend stores no token lifetime; without one Galaxy never refreshes.
        old_extra_data = {**(association.extra_data or {}), "auth_time": int(time.time()) - 60, "expires": 6}
        association.extra_data = old_extra_data
        sa_session.commit()

        # Only legacy (WSGI) requests refresh tokens, FastAPI routes don't.
        self._assert_status_code_is(session.get(f"{self.url}login/start"), 200)

        sa_session.refresh(association)
        new_extra_data = association.extra_data
        assert new_extra_data is not None
        assert new_extra_data["access_token"]
        assert new_extra_data["access_token"] != old_extra_data["access_token"]
        assert new_extra_data["auth_time"] > old_extra_data["auth_time"]

    def test_oidc_login_account_linkup(self):
        # pre-create a user account manually
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_existing@galaxy.org", username="precreated_user")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        try:
            sa_session.commit()
        except Exception:
            # User already exists
            pass

        # establish a web session
        session = requests.Session()
        response = session.get(self._api_url("../login/start"))
        matches = self.REGEX_GALAXY_CSRF_TOKEN.search(response.text)
        assert matches
        session_csrf_token = str(matches.groups(1)[0])
        response = session.post(
            self._api_url("../user/login"),
            data={
                "login": "gxyuser_existing@galaxy.org",
                "password": "test123",
                "session_csrf_token": session_csrf_token,
            },
        )

        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_existing@galaxy.org"
        assert response.json()["username"] == "precreated_user"

        # login with the corresponding OIDC user, while preserving the current session
        _, response = self._login_via_keycloak(
            "gxyuser_existing", KEYCLOAK_TEST_PASSWORD, save_cookies=True, session=session
        )

        # Should now automatically associate account
        parsed_url = parse.urlparse(response.url)
        notification = parse.parse_qs(parsed_url.query)["notification"][0]
        assert "Your Keycloak identity has been linked to your Galaxy account." in notification
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_existing@galaxy.org"
        assert response.json()["username"] == "precreated_user"

        # Now that the accounts are associated, future logins through OIDC should just work
        session, response = self._login_via_keycloak("gxyuser_existing", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # On repeat login, should NOT show the "linked" notification
        parsed_url = parse.urlparse(response.url)
        query_params = parse.parse_qs(parsed_url.query)
        assert "notification" not in query_params, "Repeat login should not show 'linked' notification"

        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_existing@galaxy.org"
        assert response.json()["username"] == "precreated_user"

    def test_oidc_logout(self):
        # login
        session, _ = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        # get the user
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        # logout without the session token is refused and keeps the session
        response = session.get(self._api_url("../authnz/logout"))
        self._assert_status_code_is(response, 403)
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"]
        # now logout
        response = session.get(f"{self.url}login/start")
        matches = self.REGEX_GALAXY_CSRF_TOKEN.search(response.text)
        assert matches
        response = session.get(self._api_url("../authnz/logout"), params={"session_csrf_token": matches.group(1)})
        self._assert_status_code_is(response, 200)
        response = session.get(response.json()["redirect_uri"], verify=False)
        # make sure we can no longer request the user
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert "email" not in response.json()

    def test_oidc_logout_logs_out_of_idp(self):
        session, _ = self._login_via_keycloak(
            KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, session=requests.Session()
        )

        # Dropping only Galaxy's session should still allow silent re-auth via the existing Keycloak session.
        self._clear_galaxy_session_cookies(session)
        session, response = self._visit_keycloak_login_page(session=session)
        assert self.REGEX_KEYCLOAK_LOGIN_ACTION.search(response.text) is None

        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"

        # Galaxy logout with enable_idp_logout should invalidate the Keycloak browser session too.
        response = session.get(f"{self.url}login/start")
        matches = self.REGEX_GALAXY_CSRF_TOKEN.search(response.text)
        assert matches
        response = session.get(self._api_url("../authnz/logout"), params={"session_csrf_token": matches.group(1)})
        self._assert_status_code_is(response, 200)
        response = session.get(response.json()["redirect_uri"], verify=False)
        self._clear_galaxy_session_cookies(session)

        session, response = self._visit_keycloak_login_page(session=session)
        matches = self.REGEX_KEYCLOAK_LOGIN_ACTION.search(response.text)
        assert matches, "Expected Keycloak to prompt for credentials after IDP logout"

    def test_auth_by_access_token_logged_in_once(self):
        # login at least once
        self._login_via_keycloak("gxyuser_logged_in_once", KEYCLOAK_TEST_PASSWORD)
        access_token = self._get_keycloak_access_token(username="gxyuser_logged_in_once")
        response = self._get("whoami", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_logged_in_once@galaxy.org"

    def test_mcp_auth_by_access_token(self):
        self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD)
        result = self._mcp_get_user(self._get_keycloak_access_token())
        assert not result.get("isError"), result
        assert json.loads(result["content"][0]["text"])["email"] == "gxyuser@galaxy.org"

    def test_mcp_bearer_galaxy_api_key_hints_x_api_key(self):
        result = self._mcp_get_user("0123456789abcdef0123456789abcdef")
        assert result.get("isError"), result
        error = result["content"][0]["text"]
        assert "Invalid access token" in error
        assert "x-api-key header" in error

    def _mcp_get_user(self, bearer_token: str) -> dict:
        params = {"name": "get_user", "arguments": {}}
        return mcp_request(f"{self.url}api/mcp", "tools/call", params, {"Authorization": f"Bearer {bearer_token}"})

    def test_auth_by_access_token_never_logged_in(self):
        # If the user has not previously logged in via OIDC at least once, OIDC API calls are not allowed
        access_token = self._get_keycloak_access_token(username="gxyuser_never_logged_in")
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)
        assert "The user should log into Galaxy at least once" in response.json()["err_msg"]

    def test_auth_with_expired_token(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD)
        access_token = self._get_keycloak_access_token()
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 200)
        # token shouldn't expire in 3 seconds, so the call should succeed
        time.sleep(3)
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 200)
        # token should have expired in 7 seconds, so the call should fail
        time.sleep(7)
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)

    def test_auth_with_another_authorized_client(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD)
        access_token = self._get_keycloak_access_token(
            client_id="bpaclient", scopes=["https://galaxyproject.org/api:*"]
        )
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"

    def test_auth_with_authorized_client_but_unauthorized_audience(self):
        _, response = self._login_via_keycloak("bpaonlyuser", KEYCLOAK_TEST_PASSWORD)
        access_token = self._get_keycloak_access_token(client_id="bpaclient", username="bpaonlyuser")
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)
        assert "Invalid access token" in response.json()["err_msg"]

    def test_auth_with_unauthorized_client(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD)
        access_token = self._get_keycloak_access_token(client_id="unauthorizedclient")
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)
        assert "Invalid access token" in response.json()["err_msg"]

    def test_auth_without_required_scopes(self):
        access_token = self._get_keycloak_access_token(client_id="bpaclient")
        response = self._get("users/current", headers={"Authorization": f"Bearer {access_token}"})
        self._assert_status_code_is(response, 401)
        assert "Invalid access token" in response.json()["err_msg"]


class TestGalaxyOIDCPKCELoginIntegration(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    provider_name = "keycloak"
    extra_provider_config = "<pkce_support>true</pkce_support>"

    def test_oidc_login_sends_pkce_challenge(self):
        response = requests.get(f"{self.url}authnz/{self.provider_name}/login")
        provider_query = parse.parse_qs(parse.urlparse(response.json()["redirect_uri"]).query)
        assert provider_query["code_challenge_method"] == ["S256"]
        assert provider_query["code_challenge"]
        assert not any(
            cookie.startswith("galaxy-oidc-pkce-verifier=") for cookie in response.raw.headers.getlist("Set-Cookie")
        )

    def test_oidc_login_with_pkce(self):
        _, response = self._login_via_keycloak(KEYCLOAK_TEST_USERNAME, KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        assert "authorization code has expired" not in response.text
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"


class TestOIDCAccountConfirmationIntegration(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    """Exercise deferred account creation with real provider exchanges and browser sessions."""

    provider_name = "keycloak"
    extra_provider_config = (
        "<require_create_confirmation>true</require_create_confirmation><pkce_support>true</pkce_support>"
    )

    @classmethod
    def handle_galaxy_oidc_config_kwds(cls, config):
        super().handle_galaxy_oidc_config_kwds(config)
        config["allowed_login_redirect_hosts"] = "tools.example.org"

    def test_confirmation_requires_post_and_csrf_then_creates_account(self):
        session, identifier = self._begin_confirmation("gxyuser")
        csrf_token = self._csrf_token(session)
        endpoint = f"{self.url}authnz/keycloak/create_user"
        response = session.get(endpoint, params={"confirmation_id": identifier})
        self._assert_status_code_is(response, 405)
        assert response.headers["Allow"] == "POST"
        response = session.post(endpoint, data={"confirmation_id": identifier})
        self._assert_status_code_is(response, 403)
        # The generic controller route must enforce the same request contract.
        response = session.get(f"{self.url}authnz/create_user", params={"provider": "keycloak"})
        self._assert_status_code_is(response, 405)
        self._assert_no_account("gxyuser")

        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json()["redirect_uri"] == "/"
        response = session.get(f"{self.url}api/users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser@galaxy.org"
        assert self._csrf_token(session) != csrf_token
        sa_session = self._app.model.session
        user = sa_session.query(model.User).filter_by(email="gxyuser@galaxy.org").one()
        association = sa_session.query(model.UserAuthnzToken).filter_by(user_id=user.id, provider="keycloak").one()
        assert association.uid
        extra_data = association.extra_data
        assert extra_data is not None
        assert extra_data["access_token"]
        assert extra_data["refresh_token"]

    def test_confirmation_returns_to_destination(self):
        session, identifier = self._begin_confirmation("gxyuser_new_no_fixed", next="/workflows/list")
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        assert response.json()["redirect_uri"] == "/workflows/list"
        response = session.get(f"{self.url}api/users/current")
        assert response.json()["email"] == "gxyuser_new_no_fixed@galaxy.org"

    def test_confirmation_returns_to_allowed_external_destination(self):
        destination = "https://tools.example.org/back?confirm=true"
        session, identifier = self._begin_confirmation("gxyuser_no_fixed_auth", next=destination)
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        assert response.json()["redirect_uri"] == destination
        self._assert_login_next_cookie_reset(session)

    def test_confirmation_refuses_disallowed_external_destination(self):
        session, identifier = self._begin_confirmation("gxyuser_logged_in_once", next="https://evil.example.com/")
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        assert response.json()["redirect_uri"] == "/"
        response = session.get(f"{self.url}api/users/current")
        assert response.json()["email"] == "gxyuser_logged_in_once@galaxy.org"

    def test_cancellation_prevents_confirmation_and_replay(self):
        session, identifier = self._begin_confirmation("gxyuser_brand_new")
        response = self._submit_confirmation(session, identifier, cancel=True)
        self._assert_status_code_is(response, 200)
        assert response.json() == {}
        assert response.headers["Cache-Control"] == "no-store"
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 400)
        response = self._submit_confirmation(session, identifier, cancel=True)
        self._assert_status_code_is(response, 400)
        self._assert_no_account("gxyuser_brand_new")

    def test_confirmation_is_bound_to_browser(self):
        session, identifier = self._begin_confirmation("gxyuser_existing")
        other_browser = requests.Session()
        response = other_browser.get(f"{self.url}authnz/keycloak/login")
        self._assert_status_code_is(response, 200)
        response = self._submit_confirmation(other_browser, identifier)
        self._assert_status_code_is(response, 400)
        self._assert_no_account("gxyuser_existing")
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        response = other_browser.get(f"{self.url}api/users/current")
        assert "email" not in response.json()

    def test_callback_is_bound_to_browser_and_cannot_replay(self):
        session, response = self._login_via_keycloak(
            "gxyuser_fixed_auth", KEYCLOAK_TEST_PASSWORD, expected_codes=[302], follow_callback=False
        )
        callback_url = response.headers["Location"]
        other_browser = requests.Session()
        response = other_browser.get(callback_url, allow_redirects=False)
        self._assert_status_code_is(response, 401)
        response = session.get(callback_url, allow_redirects=False)
        self._assert_status_code_is(response, 302)
        assert "confirmation_id=" in response.headers["Location"]
        response = session.get(callback_url, allow_redirects=False)
        self._assert_status_code_is(response, 401)
        self._assert_no_account("gxyuser_fixed_auth")


class TestOIDCLoginUnderURLPrefixIntegration(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    provider_name = "keycloak"
    extra_provider_config = "<require_create_confirmation>true</require_create_confirmation>"

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        config["galaxy_url_prefix"] = "/galaxypf"

    def test_login_returns_to_destination(self):
        session, identifier = self._begin_confirmation("gxyuser", next="/workflows/list")
        response = self._submit_confirmation(session, identifier)
        self._assert_status_code_is(response, 200)
        assert response.json()["redirect_uri"] == "/galaxypf/workflows/list"

        session, response = self._login_via_keycloak(
            "gxyuser", KEYCLOAK_TEST_PASSWORD, expected_codes=[302], follow_callback=False, next="/workflows/list"
        )
        response = session.get(response.headers["Location"], allow_redirects=False)
        self._assert_status_code_is(response, 302)
        assert parse.urljoin(self.url, response.headers["Location"]) == f"{self.url}workflows/list"


class TestFixedDelegatedAuthIntegration(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    """
    Integration tests for fixed_delegated_auth functionality.

    Tests the complete authentication flow with different combinations of:
    - User logged in vs not logged in (trans.user)
    - Existing Galaxy user with matching email vs no user
    - fixed_delegated_auth enabled vs disabled

    This ensures the PSA implementation matches the original custos behavior.
    """

    provider_name = "keycloak"

    @classmethod
    def handle_galaxy_oidc_config_kwds(cls, config):
        config["enable_oidc"] = True
        config["oidc_config_file"] = os.path.join(os.path.dirname(__file__), "oidc_config.xml")
        config["oidc_backends_config_file"] = cls.backend_config_file
        config["enable_account_interface"] = False
        config["enable_notification_system"] = True
        # fixed_delegated_auth will be automatically computed as True when:
        # - There is exactly one OIDC provider (keycloak)
        # - There are no other authenticators configured
        # Use empty auth_config_file to ensure no authenticators are loaded
        config["auth_config_file"] = os.path.join(os.path.dirname(__file__), "auth_conf_empty.xml")

    def _get_profile_update_notifications(self):
        response = self._get("notifications")
        self._assert_status_code_is(response, 200)
        notifications = response.json()
        return [
            n
            for n in notifications
            if n.get("source") == "oidc" and n.get("content", {}).get("subject") == "Profile updated"
        ]

    def test_fixed_delegated_auth_with_existing_user_auto_associates(self):
        """
        Test: fixed_delegated_auth=True, user NOT logged in, existing user with matching email
        Expected: Auto-associate OIDC with existing user, redirect to root (not user/external_ids)

        This matches custos lines 236-237, 268-269:
        - if fixed_delegated_auth: user = existing_user
        - redirect to login_redirect_url (root)
        """
        # Pre-create a Galaxy user with matching email and username
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_fixed_auth@galaxy.org", username="gxyuser_fixed_auth")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        sa_session.commit()

        # Login via OIDC without being logged into Galaxy first
        _, response = self._login_via_keycloak("gxyuser_fixed_auth", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # Should auto-associate and redirect to root (not user/external_ids)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path, "Should redirect to root, not user/external_ids"

        # Should have notification about linking
        notification = parse.parse_qs(parsed_url.query).get("notification", [""])[0]
        assert "Your Keycloak identity has been linked" in notification

        # Verify user is logged in and associated
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_fixed_auth@galaxy.org"
        assert response.json()["username"] == "gxyuser_fixed_auth"
        # Clear any existing profile notifications before checking the re-sync login behavior.
        notifications = self._get_profile_update_notifications()
        for notification in notifications:
            self._delete(f"notifications/{notification['id']}")

    def test_fixed_delegated_auth_with_new_user_creates_account(self):
        """
        Test: fixed_delegated_auth=True, user NOT logged in, NO existing user
        Expected: Create new user, redirect to root

        This matches custos lines 251-254, 268-269:
        - Create user if no existing_user
        - redirect to login_redirect_url (root)
        """
        # Login via OIDC with a new user (no pre-existing Galaxy account)
        _, response = self._login_via_keycloak("gxyuser_brand_new", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # Should create user and redirect to root
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path, "Should redirect to root for fixed_delegated_auth"

        # Verify user was created and logged in
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_brand_new@galaxy.org"

    def test_fixed_delegated_auth_updates_profile_on_association(self):
        """
        Test: fixed_delegated_auth=True, existing user with matching email but different username
        Expected: Username is updated from OIDC and notification is created
        """
        # Pre-create a Galaxy user with matching email but a different username
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_fixed_assoc@galaxy.org", username="stale_username")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        sa_session.commit()

        # Login via OIDC without being logged into Galaxy first (association)
        _, response = self._login_via_keycloak("gxyuser_fixed_assoc", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path

        # Verify user is logged in and username is updated to OIDC preferred username
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_fixed_assoc@galaxy.org"
        assert response.json()["username"] == "gxyuser_fixed_assoc"

        notifications = self._get_profile_update_notifications()
        assert notifications, "Expected profile update notification"
        message = notifications[0]["content"]["message"]
        assert "public name" in message

    def test_fixed_delegated_auth_updates_profile_on_repeat_login(self):
        """
        Test: fixed_delegated_auth=True, user associated, local username changes, next login re-syncs
        Expected: Username is updated from OIDC and notification is created
        """
        # Pre-create a Galaxy user with matching email and username
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_fixed_relogin@galaxy.org", username="gxyuser_fixed_relogin")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        sa_session.commit()

        # First login to associate
        _, response = self._login_via_keycloak("gxyuser_fixed_relogin", KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path

        # Clear any existing profile notifications before checking the re-sync login behavior.
        notifications = self._get_profile_update_notifications()
        for notification in notifications:
            self._delete(f"notifications/{notification['id']}")

        # Clear any transactional state before mutating the user
        sa_session.rollback()
        user = sa_session.query(model.User).filter_by(email="gxyuser_fixed_relogin@galaxy.org").one()

        # Mutate local username after association
        user.username = "stale_username"
        sa_session.add(user)
        sa_session.commit()

        # Second login should re-sync username
        _, response = self._login_via_keycloak("gxyuser_fixed_relogin", KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path

        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["username"] == "gxyuser_fixed_relogin"

        notifications = self._get_profile_update_notifications()
        assert notifications, "Expected profile update notification"

    def test_fixed_delegated_auth_profile_update_notification_once_per_change(self):
        """
        Test: fixed_delegated_auth=True, profile update notification is shown once per actual profile change.
        Expected:
        - Login with changed username -> one profile update notification
        - Notification accepted (deleted), login again with no new change -> no new notification
        - Local username changed again, login -> profile update notification appears again
        """
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_fixed_notify@galaxy.org", username="stale_username")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        sa_session.commit()

        # First login applies username change from OIDC and creates one profile update notification.
        _, response = self._login_via_keycloak("gxyuser_fixed_notify", KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path

        notifications = self._get_profile_update_notifications()
        assert len(notifications) == 1
        assert notifications[0]["content"]["message"].endswith("public name.")

        # Accept/dismiss the message.
        self._delete(f"notifications/{notifications[0]['id']}")
        notifications = self._get_profile_update_notifications()
        assert len(notifications) == 0

        # Second login with no local changes should not create a new profile update notification.
        _, response = self._login_via_keycloak("gxyuser_fixed_notify", KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path
        notifications = self._get_profile_update_notifications()
        assert len(notifications) == 0

        # Change local username again, then login should re-sync and generate the notification again.
        sa_session.rollback()
        user = sa_session.query(model.User).filter_by(email="gxyuser_fixed_notify@galaxy.org").one()
        user.username = "stale_username_again"
        sa_session.add(user)
        sa_session.commit()

        _, response = self._login_via_keycloak("gxyuser_fixed_notify", KEYCLOAK_TEST_PASSWORD, save_cookies=True)
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" not in parsed_url.path
        notifications = self._get_profile_update_notifications()
        assert len(notifications) == 1
        assert notifications[0]["content"]["message"].endswith("public name.")


class TestWithoutFixedDelegatedAuth(AbstractTestCases.BaseKeycloakIntegrationTestCase):
    """
    Integration tests for behavior WITHOUT fixed_delegated_auth (default).

    This ensures we don't break the existing PSA behavior when fixed_delegated_auth=False.
    """

    provider_name = "keycloak"

    @classmethod
    def handle_galaxy_oidc_config_kwds(cls, config):
        config["enable_oidc"] = True
        config["oidc_config_file"] = os.path.join(os.path.dirname(__file__), "oidc_config.xml")
        config["oidc_backends_config_file"] = cls.backend_config_file
        # To ensure fixed_delegated_auth=False, we configure an additional authenticator
        # fixed_delegated_auth is computed as:
        #   len(oidc_providers) == 1 AND len(other_authenticators) == 0
        # By default, len(other_authenticators) > 1, so fixed_delegated_auth = True

    def test_without_fixed_delegated_auth_prompts_for_login(self):
        """
        Test: fixed_delegated_auth=False, user NOT logged in, existing user with matching email
        Expected: Redirect to login/start with connect_external_provider prompt

        This matches custos lines 238-247:
        - Show prompt to log in and link accounts
        - Redirect to login/start?connect_external_provider=...
        """
        # Pre-create a Galaxy user
        sa_session = self._app.model.session
        user = model.User(email="gxyuser_no_fixed_auth@galaxy.org", username="no_fixed_auth_user")
        user.set_password_cleartext("test123")
        sa_session.add(user)
        try:
            sa_session.commit()
        except Exception:
            pass

        # Try to login via OIDC without being logged into Galaxy
        _, response = self._login_via_keycloak("gxyuser_no_fixed_auth", KEYCLOAK_TEST_PASSWORD, save_cookies=False)

        # Should redirect to login/start with prompt
        parsed_url = parse.urlparse(response.url)
        assert "login/start" in parsed_url.path or "login/start" in response.url

        # Should have connect_external_provider parameters
        query_params = parse.parse_qs(parsed_url.query)
        assert "connect_external_provider" in query_params
        assert query_params["connect_external_provider"][0] == "keycloak"
        assert "connect_external_email" in query_params
        assert "gxyuser_no_fixed_auth@galaxy.org" in query_params["connect_external_email"][0]

        # User should NOT be logged in
        response = self._get("users/current")
        assert "id" not in response.json()

    def test_without_fixed_delegated_auth_redirects_to_external_ids(self):
        """
        Test: fixed_delegated_auth=False, new user created
        Expected: Redirect to user/external_ids with notification

        This matches custos lines 277-282:
        - Default redirect to user/external_ids
        """
        # Login via OIDC with a new user
        _, response = self._login_via_keycloak("gxyuser_new_no_fixed", KEYCLOAK_TEST_PASSWORD, save_cookies=True)

        # Should redirect to user/external_ids
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" in parsed_url.path or "user/external_ids" in response.url

        # Should have notification
        query_params = parse.parse_qs(parsed_url.query)
        assert "notification" in query_params
        notification = query_params["notification"][0]
        assert "Your Keycloak identity has been linked" in notification

        # Verify user was created
        response = self._get("users/current")
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "gxyuser_new_no_fixed@galaxy.org"

    def test_logged_in_user_links_identity_with_different_email(self):
        """
        Test: User is logged in, links OIDC identity with email matching a different user's account
        Expected: Identity linked to logged-in user, redirect includes email_exists parameter

        This tests the scenario where:
        1. User A is logged in
        2. User A links an OIDC identity
        3. The OIDC identity's email matches User B's email (different account)
        4. The identity gets linked to User A anyway (the logged-in user)
        5. The redirect URL includes email_exists parameter to warn the user
        """
        # Create User A manually - will be the logged-in user
        sa_session = self._app.model.session
        user_a = model.User(email="user_a@galaxy.org", username="user_a")
        user_a.set_password_cleartext("test123")
        sa_session.add(user_a)
        sa_session.commit()

        # Create User B manually - has email matching the OIDC identity
        # gxyuser_existing@galaxy.org already exists in Keycloak
        user_b = model.User(email="gxyuser_existing@galaxy.org", username="user_b")
        user_b.set_password_cleartext("test456")
        sa_session.add(user_b)
        sa_session.commit()

        # Establish a web session and log in as User A
        session = requests.Session()
        response = session.get(self._api_url("../login/start"))
        matches = self.REGEX_GALAXY_CSRF_TOKEN.search(response.text)
        assert matches
        session_csrf_token = str(matches.groups(1)[0])
        response = session.post(
            self._api_url("../user/login"),
            data={
                "login": "user_a@galaxy.org",
                "password": "test123",
                "session_csrf_token": session_csrf_token,
            },
        )

        # Verify we're logged in as User A
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "user_a@galaxy.org"
        assert response.json()["username"] == "user_a"

        # Now User A tries to link an OIDC identity using gxyuser_existing Keycloak account
        # which has email matching User B
        _, response = self._login_via_keycloak(
            "gxyuser_existing",  # This user's email matches user_b
            KEYCLOAK_TEST_PASSWORD,
            save_cookies=False,
            session=session,
        )

        # Should redirect to user/external_ids with both notification and email_exists
        parsed_url = parse.urlparse(response.url)
        assert "user/external_ids" in parsed_url.path or "user/external_ids" in response.url

        # Should have notification
        query_params = parse.parse_qs(parsed_url.query)
        assert "notification" in query_params
        notification = query_params["notification"][0]
        assert "Your Keycloak identity has been linked" in notification

        # Should have email_exists parameter warning about the email conflict
        assert "email_exists" in query_params
        email_exists = query_params["email_exists"][0]
        assert email_exists == "gxyuser_existing@galaxy.org"

        # Verify the identity was linked to User A (not User B)
        response = session.get(self._api_url("users/current"))
        self._assert_status_code_is(response, 200)
        assert response.json()["email"] == "user_a@galaxy.org"
        assert response.json()["username"] == "user_a"
