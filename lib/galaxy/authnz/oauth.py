"""OAuth2 behavior shared by Galaxy's PSA backends."""

from typing import Any

from requests.auth import (
    AuthBase,
    HTTPBasicAuth,
)
from social_core.backends.oauth import BaseOAuth2


class RefreshTokenClientAuthMixin(BaseOAuth2):
    """
    Authenticate the refresh request the same way as the authorization code exchange.

    PSA's base implementation always sends the client credentials in the request body
    (``client_secret_post``), even when the code exchange used HTTP Basic
    (``client_secret_basic``). Providers that expect a client to use one token endpoint
    authentication method consistently (e.g. CAS) then reject the refresh.
    """

    def refresh_token_params(self, token: str, *args: Any, **kwargs: Any) -> dict[str, str]:
        params = super().refresh_token_params(token, *args, **kwargs)
        if self.use_basic_auth():
            params.pop("client_id", None)
            params.pop("client_secret", None)
        return params

    def refresh_token_auth(self) -> AuthBase | None:
        if self.use_basic_auth():
            return HTTPBasicAuth(*self.get_key_and_secret())
        return super().refresh_token_auth()
