"""
Base OpenID Connect backend for Galaxy.

This module provides GalaxyOpenIdConnect, a base class for all Galaxy OIDC backends
that extends PSA's OpenIdConnectAuth with Galaxy-specific features:
- PKCE support
- Localhost development mode
- Refresh token support
- Customizable IDP hints

Specific providers (Keycloak, CILogon, etc.) should inherit from this class.
"""

import logging

from pkce import generate_pkce_pair
from social_core.backends.open_id_connect import OpenIdConnectAuth

from .oauth import RefreshTokenClientAuthMixin
from .oidc_utils import (
    PKCE_CODE_VERIFIER_SESSION_KEY,
    PKCECodeVerifierMissing,
)

log = logging.getLogger(__name__)


class GalaxyOpenIdConnect(RefreshTokenClientAuthMixin, OpenIdConnectAuth):
    """
    Base OIDC backend for Galaxy with common enhancements.

    This class provides functionality common to all Galaxy OIDC providers:
    - PKCE (Proof Key for Code Exchange) support for enhanced security
    - Localhost development mode with relaxed SSL requirements
    - Refresh token support
    """

    EXTRA_DATA = [*OpenIdConnectAuth.EXTRA_DATA, "expires_in"]

    # Backend name - must be overridden in subclasses
    name = "oidc"

    # PKCE support - can be enabled via configuration
    PKCE_ENABLED = False

    # Support refresh tokens via POST method
    REFRESH_TOKEN_METHOD = "POST"

    def __init__(self, *args, **kwargs):
        """Initialize the backend and check for PKCE configuration."""
        super().__init__(*args, **kwargs)
        # Check if PKCE is enabled via strategy config
        self.PKCE_ENABLED = self.setting("PKCE_SUPPORT", False)

    def auth_params(self, state=None):
        """
        Add Galaxy-specific parameters to the authorization request.

        This method adds:
        - PKCE parameters (if enabled)
        """
        params = super().auth_params(state)

        # Add PKCE parameters if enabled
        if self.PKCE_ENABLED:
            # Generate PKCE challenge
            code_verifier, code_challenge = generate_pkce_pair(96)
            params["code_challenge"] = code_challenge
            params["code_challenge_method"] = "S256"
            # Store verifier in session for later use
            self.strategy.session_set(PKCE_CODE_VERIFIER_SESSION_KEY, code_verifier)

        return params

    def auth_complete_params(self, state=None):
        """
        Add PKCE code verifier to token request if PKCE is enabled.
        """
        params = super().auth_complete_params(state)

        # Add PKCE code verifier if it was used
        if self.PKCE_ENABLED:
            code_verifier = self.strategy.session_pop(PKCE_CODE_VERIFIER_SESSION_KEY)
            # Galaxy refuses the login itself, so it never depends on the IdP enforcing PKCE.
            if not code_verifier:
                raise PKCECodeVerifierMissing(self)
            params["code_verifier"] = code_verifier

        return params
