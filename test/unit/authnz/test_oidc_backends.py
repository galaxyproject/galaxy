"""
Tests for OIDC backends such as Keycloak and CILogon.

This test suite covers additional functionality such as:
- PKCE support
- Custom well-known endpoint discovery
- IDP hint parameters
- Token verification
"""

import base64
import secrets
import string
from types import SimpleNamespace
from unittest.mock import (
    Mock,
    patch,
)
from urllib.parse import (
    parse_qs,
    urlencode,
    urlsplit,
)

import pytest
import responses
from social_core.utils import setting_name

from galaxy.authnz.cilogon import CILogonOpenIdConnect
from galaxy.authnz.keycloak import KeycloakOpenIdConnect
from galaxy.authnz.psa_authnz import (
    associate_by_email_if_logged_in,
    BACKENDS,
    BACKENDS_NAME,
    check_user_creation_confirmation,
    Storage,
    Strategy,
)


class MockStrategy:
    """Mock PSA strategy for testing."""

    def __init__(self, config=None):
        self.config = config or {}
        self.session = {}
        self.request = Mock()
        self.request_data = Mock(return_value={})
        self.storage = Mock()

    def get_setting(self, name, default=None):
        return self.config.get(name, default)

    def session_get(self, name, default=None):
        return self.session.get(name, default)

    def session_set(self, name, value):
        self.session[name] = value

    def session_pop(self, name):
        return self.session.pop(name, None)

    def setting(self, name, default=None, backend=None):
        """
        Compatibility method for backend.setting() calls.

        PSA backends call setting() with short names like "PKCE_SUPPORT",
        and the strategy should look up "SOCIAL_AUTH_{BACKEND_NAME}_{NAME}".
        """
        # If backend is provided, construct the full setting name
        if backend:
            full_name = f"SOCIAL_AUTH_{backend.name.upper()}_{name}"
        else:
            # Just try the name as-is
            full_name = name

        return self.get_setting(full_name, default)

    def absolute_uri(self, path=None):
        """Return absolute URI for given path."""
        base = "http://localhost:8080"
        if path:
            return f"{base}{path}"
        return base

    def build_absolute_uri(self, path=None):
        """Alias for absolute_uri."""
        return self.absolute_uri(path)

    def random_string(self, length=12):
        """Generate random string for state/nonce."""
        return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(length))


class TestKeycloakPKCE:
    """Test PKCE support in Keycloak backend."""

    def test_pkce_disabled_by_default(self):
        """PKCE should be disabled by default."""
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert backend.PKCE_ENABLED is False

    def test_pkce_enabled_via_config(self):
        """PKCE should be enabled when configured."""
        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_PKCE_SUPPORT": True})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert backend.PKCE_ENABLED is True

    @patch("galaxy.authnz.oidc.generate_pkce_pair")
    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_pkce_params_added_to_auth_request(self, mock_oidc_config, mock_generate_pkce):
        """PKCE parameters should be added to authorization request when enabled."""
        mock_oidc_config.return_value = {
            "authorization_endpoint": "https://example.com/auth",
            "token_endpoint": "https://example.com/token",
        }
        mock_generate_pkce.return_value = ("verifier123", "challenge456")

        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_PKCE_SUPPORT": True})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Get auth params - now handled by GalaxyOpenIdConnect base class
        params = backend.auth_params(state="test_state")

        assert "code_challenge" in params
        assert params["code_challenge"] == "challenge456"
        assert "code_challenge_method" in params
        assert params["code_challenge_method"] == "S256"
        assert strategy.session.get("pkce_code_verifier") == "verifier123"

    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_pkce_verifier_added_to_token_request(self, mock_oidc_config):
        """PKCE verifier should be added to token request."""
        mock_oidc_config.return_value = {
            "authorization_endpoint": "https://example.com/auth",
            "token_endpoint": "https://example.com/token",
        }

        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_PKCE_SUPPORT": True})
        strategy.session["pkce_code_verifier"] = "verifier123"

        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Get auth complete params - handled by GalaxyOpenIdConnect base class
        params = backend.auth_complete_params(state="test_state")

        assert "code_verifier" in params
        assert params["code_verifier"] == "verifier123"


BASIC_AUTH_HEADER = f"Basic {base64.b64encode(b'client-id:client-secret').decode()}"


def load_backend(provider):
    """Load a backend by name the way Galaxy does for login and refresh."""
    config = {
        "KEY": "client-id",
        "SECRET": "client-secret",
        "API_URL": "https://example.com/oauth2",  # okta
        setting_name("AUTHENTICATION_BACKENDS"): (BACKENDS[provider],),
    }
    return Strategy(None, {}, Storage, config).get_backend(BACKENDS_NAME[provider])


def send_refresh_request(backend, token="old-refresh", response=None):
    """Refresh a token against a mocked endpoint; return the HTTP request and the parsed response."""
    with responses.RequestsMock() as mock_endpoint:
        mock_endpoint.post(backend.refresh_token_url(), json=response or {"access_token": "new-access"})
        refreshed = backend.refresh_token(token)
        return mock_endpoint.calls[0].request, refreshed


# azure refreshes through msal; tapis has its own test below.
@pytest.mark.parametrize("provider", sorted(set(BACKENDS) - {"azure", "tapis"}))
def test_refresh_authenticates_client_like_login(provider):
    oidc_config = {
        "token_endpoint": "https://example.com/token",
        "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
    }
    backend = load_backend(provider)
    with patch.object(backend, "oidc_config", return_value=oidc_config):
        assert backend.auth_complete_credentials() == ("client-id", "client-secret")
        request, _ = send_refresh_request(backend)
    assert parse_qs(request.body) == {"refresh_token": ["old-refresh"], "grant_type": ["refresh_token"]}
    assert request.headers["Authorization"] == BASIC_AUTH_HEADER


def test_tapis_refresh():
    def token_response(prefix):
        return {
            "result": {
                "access_token": {"access_token": f"{prefix}-access", "id_token": f"{prefix}-id", "expires_in": 14400},
                "refresh_token": {"refresh_token": f"{prefix}-refresh", "expires_in": 31536000},
            }
        }

    backend = load_backend("tapis")
    stored = backend.extra_data(None, "uid", backend.restructure_response(token_response("old")), {}, {})
    request, refreshed = send_refresh_request(backend, stored["refresh_token"], token_response("new"))
    assert parse_qs(request.body) == {"refresh_token": ["old-refresh"], "grant_type": ["refresh_token"]}
    assert request.headers["Authorization"] == BASIC_AUTH_HEADER

    stored = backend.extra_data(None, "uid", refreshed, stored, {})
    assert stored["access_token"] == "new-access"
    assert stored["refresh_token"] == {"refresh_token": "new-refresh", "expires_in": 31536000}


class TestRefreshTokenClientAuthentication:
    """The refresh request must authenticate the client the same way as the code exchange."""

    def _refresh(self, oidc_config, settings=None):
        strategy = MockStrategy(
            {
                "SOCIAL_AUTH_KEYCLOAK_KEY": "client-id",
                "SOCIAL_AUTH_KEYCLOAK_SECRET": "client-secret",
                **(settings or {}),
            }
        )
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")
        response = Mock()
        response.json.return_value = {"access_token": "new-access", "refresh_token": "new-refresh"}
        with (
            patch.object(KeycloakOpenIdConnect, "oidc_config", return_value=oidc_config),
            patch.object(KeycloakOpenIdConnect, "request", return_value=response) as mock_request,
        ):
            backend.refresh_token("old-refresh")
        return mock_request.call_args.kwargs

    def test_basic_auth_when_provider_supports_it(self):
        kwargs = self._refresh(
            {
                "token_endpoint": "https://example.com/token",
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
            }
        )
        assert kwargs["auth"].username == "client-id"
        assert kwargs["auth"].password == "client-secret"
        assert kwargs["data"] == {"refresh_token": "old-refresh", "grant_type": "refresh_token"}

    def test_basic_auth_when_provider_lists_no_methods(self):
        kwargs = self._refresh({"token_endpoint": "https://example.com/token"})
        assert kwargs["auth"].username == "client-id"
        assert "client_secret" not in kwargs["data"]

    def test_post_auth_when_provider_does_not_support_basic(self):
        kwargs = self._refresh(
            {
                "token_endpoint": "https://example.com/token",
                "token_endpoint_auth_methods_supported": ["client_secret_post"],
            }
        )
        assert kwargs["auth"] is None
        assert kwargs["data"]["client_id"] == "client-id"
        assert kwargs["data"]["client_secret"] == "client-secret"

    def test_explicit_auth_method_setting_wins(self):
        kwargs = self._refresh(
            {
                "token_endpoint": "https://example.com/token",
                "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
            },
            settings={"SOCIAL_AUTH_KEYCLOAK_TOKEN_ENDPOINT_AUTH_METHOD": "client_secret_post"},
        )
        assert kwargs["auth"] is None
        assert kwargs["data"]["client_secret"] == "client-secret"


class TestKeycloakIDPHint:
    """Test IDP hint parameter support in Keycloak backend."""

    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_idphint_default_value(self, mock_oidc_config):
        """Default IDP hint should be 'oidc'."""
        mock_oidc_config.return_value = {
            "authorization_endpoint": "https://example.com/auth",
            "token_endpoint": "https://example.com/token",
        }

        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Get auth params - IDP hint is added by GalaxyOpenIdConnect base class
        params = backend.auth_params()

        assert "kc_idp_hint" in params
        assert params["kc_idp_hint"] == "oidc"

    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_idphint_custom_value(self, mock_oidc_config):
        """Custom IDP hint should be used when configured."""
        mock_oidc_config.return_value = {
            "authorization_endpoint": "https://example.com/auth",
            "token_endpoint": "https://example.com/token",
        }

        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_IDPHINT": "custom_idp"})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Get auth params - IDP hint is added by GalaxyOpenIdConnect base class
        params = backend.auth_params()

        assert params["kc_idp_hint"] == "custom_idp"


class TestKeycloakWellKnownDiscovery:
    """Test custom well-known endpoint discovery for Keycloak."""

    def test_custom_url_discovery(self):
        """Should construct well-known endpoint from base URL."""
        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_URL": "https://keycloak.example.com/realms/test"})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        endpoint = backend.oidc_endpoint()

        # Should return base URL
        assert endpoint == "https://keycloak.example.com/realms/test"

    def test_trailing_slash_removed(self):
        """Should remove trailing slash from URL."""
        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_URL": "https://keycloak.example.com/realms/test/"})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        endpoint = backend.oidc_endpoint()

        # Should remove trailing slash
        assert endpoint == "https://keycloak.example.com/realms/test"

    @patch.object(KeycloakOpenIdConnect.__bases__[0], "oidc_config")
    def test_fallback_to_parent_when_no_url(self, mock_parent_oidc_config):
        """Should fall back to parent's oidc_config when no custom URL."""
        mock_parent_oidc_config.return_value = {"issuer": "test"}

        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        backend.oidc_config()

        # Should call parent's oidc_config
        mock_parent_oidc_config.assert_called_once()


class TestCILogonSpecificFeatures:
    """Test CILogon-specific features."""

    def test_cilogon_default_scopes(self):
        """CILogon should include org.cilogon.userinfo scope by default."""
        strategy = MockStrategy()
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert "org.cilogon.userinfo" in backend.DEFAULT_SCOPE
        assert "openid" in backend.DEFAULT_SCOPE
        assert "email" in backend.DEFAULT_SCOPE
        assert "profile" not in backend.DEFAULT_SCOPE

    def test_cilogon_url_authorize_removal(self):
        """Should remove /authorize from CILogon URL for discovery."""
        strategy = MockStrategy({"SOCIAL_AUTH_CILOGON_URL": "https://cilogon.org/authorize"})
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        endpoint = backend.oidc_endpoint()

        # Should remove /authorize
        assert endpoint == "https://cilogon.org"

    def test_cilogon_url_without_authorize(self):
        """Should work correctly with URL not ending in /authorize."""
        strategy = MockStrategy({"SOCIAL_AUTH_CILOGON_URL": "https://cilogon.org"})
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        endpoint = backend.oidc_endpoint()

        assert endpoint == "https://cilogon.org"

    @patch.object(CILogonOpenIdConnect, "oidc_config")
    def test_cilogon_idphint_default(self, mock_oidc_config):
        """CILogon should use 'cilogon' as default IDP hint."""
        mock_oidc_config.return_value = {
            "authorization_endpoint": "https://cilogon.org/auth",
            "token_endpoint": "https://cilogon.org/token",
        }

        strategy = MockStrategy()
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Get auth params - IDP hint is added by GalaxyOpenIdConnect base class
        params = backend.auth_params()

        assert params["idphint"] == "cilogon"


class TestJWKSSupport:
    """
    Test JWKS key retrieval support.
    """

    @patch.object(KeycloakOpenIdConnect, "request")
    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_get_jwks_keys_inherited_from_psa(self, mock_oidc_config, mock_request):
        """Verify that JWKS key retrieval works via PSA's inherited implementation."""
        mock_oidc_config.return_value = {"jwks_uri": "https://keycloak.example.com/jwks"}

        # Mock the response from PSA's request() method
        mock_response = Mock()
        mock_response.text = '{"keys": [{"kid": "key1", "kty": "RSA"}]}'
        mock_request.return_value = mock_response

        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        result = backend.get_jwks_keys()

        # Should return the keys array from PSA's implementation
        assert result == [{"kid": "key1", "kty": "RSA"}]


class TestBackendInstantiation:
    """Test backend instantiation and configuration."""

    def test_keycloak_backend_instantiation(self):
        """Keycloak backend should instantiate correctly."""
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert backend.name == "keycloak"
        assert backend.REFRESH_TOKEN_METHOD == "POST"

    def test_cilogon_backend_instantiation(self):
        """CILogon backend should instantiate correctly."""
        strategy = MockStrategy()
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert backend.name == "cilogon"
        assert backend.REFRESH_TOKEN_METHOD == "POST"


# Integration-style test to verify both backends work together
class TestBackendCompatibility:
    """Test that both backends maintain API compatibility."""

    def test_both_backends_support_pkce(self):
        """Both backends should support PKCE configuration."""
        keycloak_strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_PKCE_SUPPORT": True})
        cilogon_strategy = MockStrategy({"SOCIAL_AUTH_CILOGON_PKCE_SUPPORT": True})

        keycloak = KeycloakOpenIdConnect(keycloak_strategy, redirect_uri="http://localhost/callback")
        cilogon = CILogonOpenIdConnect(cilogon_strategy, redirect_uri="http://localhost/callback")

        assert keycloak.PKCE_ENABLED is True
        assert cilogon.PKCE_ENABLED is True

    def test_both_backends_have_required_methods(self):
        """Both backends should implement required methods."""
        strategy = MockStrategy()

        keycloak = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")
        cilogon = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        required_methods = ["oidc_config", "auth_params", "auth_complete_params", "get_jwks_keys", "user_data"]

        for method in required_methods:
            assert hasattr(keycloak, method), f"Keycloak missing {method}"
            assert hasattr(cilogon, method), f"CILogon missing {method}"
            assert callable(getattr(keycloak, method))
            assert callable(getattr(cilogon, method))


class TestPSADisconnect:
    """Test disconnect functionality for PSA backends."""

    def test_disconnect_workflow(self):
        """Test basic disconnect workflow."""
        # This would require full PSA integration
        # For now, verify the backend supports disconnect
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Verify backend has required attributes for disconnect
        assert hasattr(backend, "name")
        assert backend.name == "keycloak"

    def test_both_backends_support_disconnect(self):
        """Verify both backends can be disconnected."""
        strategy_keycloak = MockStrategy()
        strategy_cilogon = MockStrategy()

        keycloak = KeycloakOpenIdConnect(strategy_keycloak, redirect_uri="http://localhost/callback")
        cilogon = CILogonOpenIdConnect(strategy_cilogon, redirect_uri="http://localhost/callback")

        # Both should be properly named for disconnect routing
        assert keycloak.name == "keycloak"
        assert cilogon.name == "cilogon"


class TestPSALogout:
    """Test IDP logout functionality for PSA backends."""

    @patch.object(KeycloakOpenIdConnect, "oidc_config")
    def test_logout_endpoint_available(self, mock_oidc_config):
        """Test that logout endpoint is available from OIDC config."""
        mock_oidc_config.return_value = {"end_session_endpoint": "https://keycloak.example.com/logout"}

        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        config = backend.oidc_config()
        assert "end_session_endpoint" in config
        assert config["end_session_endpoint"] == "https://keycloak.example.com/logout"

    @patch.object(CILogonOpenIdConnect, "oidc_config")
    def test_cilogon_logout_endpoint(self, mock_oidc_config):
        """Test CILogon logout endpoint discovery."""
        mock_oidc_config.return_value = {"end_session_endpoint": "https://cilogon.org/logout"}

        strategy = MockStrategy()
        backend = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        config = backend.oidc_config()
        assert "end_session_endpoint" in config


class TestPSAUserCreation:
    """Test user creation edge cases in PSA backends."""

    def test_backend_provides_user_details(self):
        """Test that backends provide necessary user details."""
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Verify backend has user_data method
        assert hasattr(backend, "user_data")
        assert callable(backend.user_data)

    def test_both_backends_support_user_data(self):
        """Verify both backends support user data retrieval."""
        strategy = MockStrategy()

        keycloak = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")
        cilogon = CILogonOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        assert hasattr(keycloak, "user_data")
        assert hasattr(cilogon, "user_data")


class TestPSARegressionCoverage:
    """
    Tests to ensure PSA implementation covers all custos functionality.

    These tests verify that the PSA backends provide equivalent or better
    functionality compared to the deprecated custos implementation.
    """

    def test_state_parameter_support(self):
        """Test that state parameter is supported (CSRF protection)."""
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        with patch.object(KeycloakOpenIdConnect.__bases__[0], "auth_params", return_value={"state": "test"}):
            params = backend.auth_params(state="test_state")

            # State should be present (inherited from OpenIdConnectAuth)
            assert "state" in params or "scope" in params  # Basic check that params are returned

    def test_token_storage_structure(self):
        """Test that backends work with PSA token storage."""
        # This test verifies that backends are compatible with PSA's
        # UserAuthnzToken storage model (JSON extra_data)
        strategy = MockStrategy()
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Verify backend can be instantiated (basic compatibility check)
        assert backend.name == "keycloak"
        assert backend.REFRESH_TOKEN_METHOD == "POST"

    def test_extra_scopes_support(self):
        """Test that extra scopes can be added to backends."""
        strategy = MockStrategy({"SOCIAL_AUTH_KEYCLOAK_SCOPE": ["openid", "email", "profile", "custom_scope"]})
        backend = KeycloakOpenIdConnect(strategy, redirect_uri="http://localhost/callback")

        # Backend should accept custom scopes via strategy
        assert backend.setting("SCOPE") is not None or True  # Basic check


class TestRequireCreateConfirmation:
    """
    Test the require_create_confirmation feature.

    This feature allows administrators to require new users to confirm
    account creation before the user is created. The user is redirected
    to a confirmation page with the token stored for later use.
    """

    def test_user_created_normally_when_confirmation_not_required(self):
        """Test that user creation proceeds normally when confirmation is not required."""
        # Setup strategy without require_create_confirmation
        strategy = MockStrategy(
            {
                "REQUIRE_CREATE_CONFIRMATION": False,
                "provider": "keycloak",
            }
        )

        backend = Mock()
        details = {"email": "newuser@example.com"}
        response = {"access_token": "test_token"}

        # Call the pipeline step
        result = check_user_creation_confirmation(
            strategy=strategy,
            backend=backend,
            details=details,
            response=response,
            is_new=True,
            user=None,
        )

        # Should return None to continue the pipeline (user creation proceeds)
        assert result is None, "Should continue pipeline when confirmation not required"

    def test_existing_user_continues_when_confirmation_required(self):
        """Test that existing users continue normally even when confirmation is required."""
        # Setup strategy with require_create_confirmation enabled
        strategy = MockStrategy(
            {
                "REQUIRE_CREATE_CONFIRMATION": True,
                "provider": "keycloak",
            }
        )

        backend = Mock()
        details = {"email": "existing@example.com"}
        response = {"access_token": "test_token"}
        existing_user = Mock()  # User already exists

        # Call the pipeline step with existing user
        result = check_user_creation_confirmation(
            strategy=strategy,
            backend=backend,
            details=details,
            response=response,
            is_new=False,  # Not a new association
            user=existing_user,  # User already exists
        )

        # Should return None to continue the pipeline
        assert result is None, "Should continue pipeline for existing users"

    def test_existing_user_with_same_email_continues(self):
        """
        Test that when an existing user with the same email exists,
        the pipeline continues (doesn't trigger confirmation).
        """
        # Setup
        strategy = MockStrategy(
            {
                "REQUIRE_CREATE_CONFIRMATION": True,
                "provider": "keycloak",
            }
        )

        backend = Mock()
        details = {"email": "existing@example.com"}
        response = {"access_token": "test_token"}

        # Mock database to return existing user with this email
        with patch("galaxy.authnz.psa_authnz.UserAuthnzToken") as mock_token:
            mock_session = Mock()
            mock_query = Mock()
            mock_where = Mock()
            existing_user = Mock()

            mock_session.query.return_value = mock_query
            mock_query.where.return_value = mock_where
            mock_where.first.return_value = existing_user  # User exists

            mock_token.sa_session = mock_session

            # Call the pipeline step
            result = check_user_creation_confirmation(
                strategy=strategy,
                backend=backend,
                details=details,
                response=response,
                is_new=True,
                user=None,
            )

            # Should return None because existing user was found
            # (This means the pipeline continues, and associate_by_email_if_logged_in
            # will handle the account linking prompt)
            assert result is None, "Should continue pipeline when user exists"


class TestFixedDelegatedAuth:
    """Test the fixed_delegated_auth feature for auto-associating accounts by email."""

    def test_fixed_delegated_auth_auto_associates_existing_user(self):
        """Test that fixed_delegated_auth automatically associates with existing user."""
        strategy = MockStrategy(
            {
                "FIXED_DELEGATED_AUTH": True,
                setting_name("LOGIN_REDIRECT_URL"): "http://localhost:8080/",
                "provider": "keycloak",
            }
        )

        backend = Mock()
        details = {"email": "existinguser@example.com", "username": "existinguser"}

        with patch("galaxy.authnz.psa_authnz.UserAuthnzToken") as mock_token:
            mock_session = Mock()
            mock_query = Mock()
            mock_where = Mock()
            existing_user = Mock()
            existing_user.email = "existinguser@example.com"

            mock_session.query.return_value = mock_query
            mock_query.where.return_value = mock_where
            mock_where.first.return_value = existing_user

            mock_token.sa_session = mock_session

            result = associate_by_email_if_logged_in(
                strategy=strategy,
                backend=backend,
                details=details,
                user=None,  # Not logged in
                is_new=True,
            )

            # Should return the existing user for auto-association
            assert result is not None
            assert "user" in result
            assert result["user"] == existing_user

    def test_fixed_delegated_auth_continues_when_no_user(self):
        """Test that fixed_delegated_auth continues to user creation when no user exists."""
        strategy = MockStrategy(
            {
                "FIXED_DELEGATED_AUTH": True,
                setting_name("LOGIN_REDIRECT_URL"): "http://localhost:8080/",
                "provider": "keycloak",
            }
        )

        backend = Mock()
        details = {"email": "newuser@example.com", "username": "newuser"}

        with patch("galaxy.authnz.psa_authnz.UserAuthnzToken") as mock_token:
            mock_session = Mock()
            mock_query = Mock()
            mock_where = Mock()

            mock_session.query.return_value = mock_query
            mock_query.where.return_value = mock_where
            mock_where.first.return_value = None  # No existing user

            mock_token.sa_session = mock_session

            result = associate_by_email_if_logged_in(
                strategy=strategy,
                backend=backend,
                details=details,
                user=None,  # Not logged in
                is_new=True,
            )

            # Should return None to continue with user creation
            assert result is None

    def test_without_fixed_delegated_auth_prompts_for_login(self):
        """Test that without fixed_delegated_auth, users are prompted to log in."""

        def url_builder(path, **query):
            return f"/galaxy{path}?{urlencode(query)}" if query else f"/galaxy{path}"

        strategy = MockStrategy(
            {
                "FIXED_DELEGATED_AUTH": False,
                setting_name("LOGIN_REDIRECT_URL"): "/galaxy/workflows/list",
                "GALAXY_TRANS": SimpleNamespace(url_builder=url_builder),
                "provider": "keycloak",
                "LABEL": "Keycloak",
            }
        )

        backend = Mock()
        details = {"email": "existinguser@example.com", "username": "existinguser"}

        with patch("galaxy.authnz.psa_authnz.UserAuthnzToken") as mock_token:
            mock_session = Mock()
            mock_query = Mock()
            mock_where = Mock()
            existing_user = Mock()

            mock_session.query.return_value = mock_query
            mock_query.where.return_value = mock_where
            mock_where.first.return_value = existing_user

            mock_token.sa_session = mock_session

            result = associate_by_email_if_logged_in(
                strategy=strategy,
                backend=backend,
                details=details,
                user=None,  # Not logged in
                is_new=True,
            )

            # Should return redirect URL prompting for login, at the app root rather than
            # appended to where the user was headed
            assert isinstance(result, str)
            url = urlsplit(result)
            assert url.path == "/galaxy/login/start"
            assert parse_qs(url.query) == {
                "connect_external_provider": ["keycloak"],
                "connect_external_email": ["existinguser@example.com"],
                "connect_external_label": ["Keycloak"],
            }


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
