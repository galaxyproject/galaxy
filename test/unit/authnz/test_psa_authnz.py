import base64
import secrets
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import (
    datetime,
    timedelta,
)
from types import SimpleNamespace
from typing import (
    cast,
    Optional,
    TYPE_CHECKING,
)
from unittest.mock import (
    MagicMock,
    patch,
)

import jwt
import pytest

# Tools from hazmat should only be used for testing!
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    RSAPublicKey,
)
from jwt import (
    InvalidAudienceError,
    InvalidIssuerError,
    InvalidSignatureError,
)
from social_core.backends.open_id_connect import OpenIdConnectAuth
from social_core.pipeline.social_auth import social_user
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from galaxy import (
    exceptions,
    model,
)
from galaxy.authnz.cilogon import CILogonOpenIdConnect
from galaxy.authnz.managers import AuthnzManager
from galaxy.authnz.oidc_utils import decode_access_token as decode_access_token_oidc
from galaxy.authnz.psa_authnz import (
    apply_user_activation_policy,
    AUTH_PIPELINE,
    AuthUserDeleted,
    create_and_activate_oidc_user,
    create_user_and_activate,
    decode_access_token,
    on_the_fly_config,
    PSAAuthnz,
    reject_deleted_user,
    remove_purged_user_association,
    Storage,
    sync_user_profile,
)

if TYPE_CHECKING:
    from galaxy.managers.context import ProvidesAppContext


@pytest.fixture(scope="module")
def engine():
    return create_engine("sqlite:///:memory:")


@pytest.fixture(scope="module")
def db_session(engine):
    model.mapper_registry.metadata.create_all(engine)
    session = Session(bind=engine)
    yield session
    session.rollback()
    session.close()


@pytest.fixture
def mock_oidc_backend_config_file(tmp_path):
    config = """<?xml version="1.0"?>
    <OIDC>
        <provider name="oidc">
            <url>login.example.com</url>
            <client_id>gxyclient</client_id>
            <client_secret>dummyclientsecret</client_secret>
            <redirect_uri>$galaxy_url/authnz/$provider_name/callback</redirect_uri>
            <enable_idp_logout>true</enable_idp_logout>
            <accepted_audiences>gxyclient</accepted_audiences>
            <domain>example.com</domain>
        </provider>
    </OIDC>
    """
    filename = tmp_path / "oidc_backends_config.xml"
    filename.write_text(config)
    return filename


@pytest.fixture
def mock_oidc_config_file(tmp_path):
    config = """<?xml version="1.0"?>
    <OIDC>
        <Setter Property="VERIFY_SSL" Value="False" Type="bool"/>
        <Setter Property="REQUESTS_TIMEOUT" Value="3600" Type="float"/>
        <Setter Property="ID_TOKEN_MAX_AGE" Value="3600" Type="float"/>
    </OIDC>
    """
    filename = tmp_path / "oidc_config.xml"
    filename.write_text(config)
    return filename


@dataclass
class AuthTokenData:
    """
    Stores all the information needed to generate an access token and
    test that it can be decoded.
    """

    private_key: RSAPrivateKey
    public_key: RSAPublicKey
    access_token_str: str
    access_token_data: dict
    key_id: str


def create_access_token(
    email: str = "user@example.com",
    roles: Optional[list[str]] = None,
    iss: str = "https://issuer.example.com",
    sub: Optional[str] = None,
    iat: Optional[int] = None,
    exp: Optional[int] = None,
    aud: str = "https://audience.example.com",
    scope: Optional[list[str]] = None,
    azp: Optional[str] = None,
    permissions: Optional[list[str]] = None,
    algorithm: str = "RS256",
    public_key_id: str = "example-key",
) -> AuthTokenData:
    """
    Create an OIDC access token along with a dummy private and public key
    for signing it. Each field of the payload can be set, but otherwise
    will get a sensible default (e.g. expiry time in the future).
    """
    if roles is None:
        roles = []
    # Generate a random alphanumeric ID
    if sub is None:
        sub = uuid.uuid4().hex
    if iat is None:
        iat = int(datetime.now().strftime("%s"))
    if exp is None:
        exp = int((datetime.now() + timedelta(hours=1)).strftime("%s"))
    if azp is None:
        azp = uuid.uuid4().hex
    if permissions is None:
        permissions = []

    payload = {
        "email": email,
        "biocommons.org.au/roles": roles,
        "iss": iss,
        "sub": sub,
        "aud": [aud],
        "iat": iat,
        "exp": exp,
        "scope": scope,
        "azp": azp,
        "permissions": permissions,
    }
    public_key, private_key = generate_public_private_key_pair()
    access_token_encoded = jwt.encode(
        payload,
        key=private_key,
        algorithm=algorithm,
        headers={"kid": public_key_id},
    )
    return AuthTokenData(
        private_key=private_key,
        public_key=public_key,
        access_token_str=access_token_encoded,
        access_token_data=payload,
        key_id=public_key_id,
    )


def generate_public_private_key_pair():
    # Code from https://fmpm.dev/mocking-auth0-tokens
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    return public_key, private_key


def get_jwk_data(public_key: RSAPublicKey):
    """
    Format an RSAPublicKey into the structure PyJWK expects.
    """

    def base64url_uint(val: int) -> str:
        """Base64url encode a big integer."""
        b = val.to_bytes((val.bit_length() + 7) // 8, "big")
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")

    numbers = public_key.public_numbers()
    return {"kty": "RSA", "n": base64url_uint(numbers.n), "e": base64url_uint(numbers.e)}


def test_decode_access_token():
    """
    Test we can decode a valid access token.
    """
    # Set up dummy data/mocks
    dummy_access_token = create_access_token()
    mock_social = MagicMock()
    mock_social.extra_data.get.return_value = dummy_access_token.access_token_str
    # Create a mock backend that's recognized as an OIDC backend
    mock_backend = MagicMock()
    public_key_data = get_jwk_data(dummy_access_token.public_key)
    mock_backend.find_valid_key.return_value = public_key_data
    mock_backend.strategy.config = {"accepted_audiences": dummy_access_token.access_token_data["aud"]}
    mock_backend.id_token_issuer.return_value = dummy_access_token.access_token_data["iss"]
    # Make isinstance() checks pass by setting __class__ after configuring the mock
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    # Check that access token is decoded successfully to return the original data
    data = decode_access_token(social=mock_social, backend=mock_backend)
    assert data["access_token"] == dummy_access_token.access_token_data


def test_decode_access_token_invalid_key():
    """
    Test that decoding fails when an invalid key is provided.
    """
    # Set up example data and mocks
    dummy_access_token = create_access_token()
    incorrect_public_key, incorrect_private_key = generate_public_private_key_pair()
    mock_social = MagicMock()
    mock_social.extra_data.get.return_value = dummy_access_token.access_token_str
    # Create a mock backend that's recognized as an OIDC backend
    mock_backend = MagicMock()
    incorrect_public_key_data = get_jwk_data(incorrect_public_key)
    mock_backend.find_valid_key.return_value = incorrect_public_key_data
    mock_backend.strategy.config = {"accepted_audiences": dummy_access_token.access_token_data["aud"]}
    mock_backend.id_token_issuer.return_value = dummy_access_token.access_token_data["iss"]
    # Make isinstance() checks pass by setting __class__ after configuring the mock
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    # Test that the decode function returns None for the access token
    result = decode_access_token(social=mock_social, backend=mock_backend)
    assert result["access_token"] is None
    # Test the actual decoding raises expected error
    with pytest.raises(InvalidSignatureError):
        decode_access_token_oidc(token_str=dummy_access_token.access_token_str, backend=mock_backend)


def test_decode_access_token_invalid_issuer():
    """
    Test that a token with an invalid issuer (doesn't match what we expect)
    is not decoded/returned
    """
    # Set up example data and mocks
    dummy_access_token = create_access_token(iss="https://invalid.url")
    mock_social = MagicMock()
    mock_social.extra_data.get.return_value = dummy_access_token.access_token_str
    # Create a mock backend that's recognized as an OIDC backend
    mock_backend = MagicMock()
    public_key_data = get_jwk_data(dummy_access_token.public_key)
    mock_backend.find_valid_key.return_value = public_key_data
    mock_backend.strategy.config = {"accepted_audiences": dummy_access_token.access_token_data["aud"]}
    mock_backend.id_token_issuer.return_value = "https://validissuer.com"
    # Make isinstance() checks pass by setting __class__ after configuring the mock
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    # Test that the decode function returns None for the access token
    result = decode_access_token(social=mock_social, backend=mock_backend)
    assert result["access_token"] is None
    # Test the actual decoding raises expected error
    with pytest.raises(InvalidIssuerError):
        decode_access_token_oidc(token_str=dummy_access_token.access_token_str, backend=mock_backend)


def test_decode_access_token_other_provider_without_matching_key():
    """
    Test that a token from another provider reads as an issuer mismatch even when this
    provider has no key for it, so the next configured provider gets to try it
    """
    dummy_access_token = create_access_token(iss="https://other-provider.url")
    mock_backend = MagicMock()
    mock_backend.find_valid_key.return_value = None
    mock_backend.strategy.config = {"accepted_audiences": dummy_access_token.access_token_data["aud"]}
    mock_backend.id_token_issuer.return_value = "https://validissuer.com"
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    with pytest.raises(InvalidIssuerError):
        decode_access_token_oidc(token_str=dummy_access_token.access_token_str, backend=mock_backend)
    mock_backend.find_valid_key.assert_not_called()


def test_decode_access_token_no_matching_key():
    """
    Test that a token from this provider with no matching signing key is an invalid token
    rather than an unexpected error
    """
    dummy_access_token = create_access_token()
    mock_backend = MagicMock()
    mock_backend.find_valid_key.return_value = None
    mock_backend.strategy.config = {"accepted_audiences": dummy_access_token.access_token_data["aud"]}
    mock_backend.id_token_issuer.return_value = dummy_access_token.access_token_data["iss"]
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    with pytest.raises(InvalidSignatureError):
        decode_access_token_oidc(token_str=dummy_access_token.access_token_str, backend=mock_backend)


def test_decode_access_token_invalid_audience():
    """
    Test that a token with an invalid audience (doesn't match what we expect)
    is not decoded/returned
    """
    # Set up example data and mocks
    dummy_access_token = create_access_token(aud="https://invalidaudience.url")
    mock_social = MagicMock()
    mock_social.extra_data.get.return_value = dummy_access_token.access_token_str
    # Create a mock backend that's recognized as an OIDC backend
    mock_backend = MagicMock()
    public_key_data = get_jwk_data(dummy_access_token.public_key)
    mock_backend.find_valid_key.return_value = public_key_data
    mock_backend.strategy.config = {"accepted_audiences": ["https://validaudience.url"]}
    mock_backend.id_token_issuer.return_value = dummy_access_token.access_token_data["iss"]
    # Make isinstance() checks pass by setting __class__ after configuring the mock
    mock_backend.__class__ = OpenIdConnectAuth  # type: ignore[assignment]
    # Test that the decode function returns None for the access token
    result = decode_access_token(social=mock_social, backend=mock_backend)
    assert result["access_token"] is None
    # Test the actual decoding raises expected error
    with pytest.raises(InvalidAudienceError):
        decode_access_token_oidc(token_str=dummy_access_token.access_token_str, backend=mock_backend)


def test_decode_access_token_opaque_token():
    """
    Test that when the access token is opaque (e.g.
    those returned by Google Auth), we don't decode
    and just return None
    """

    def generate_google_style_token():
        prefix = "ya29"
        part1 = secrets.token_urlsafe(32)
        part2 = secrets.token_urlsafe(64)
        return f"{prefix}.{part1}{part2}"

    opaque_token = generate_google_style_token()
    mock_social = MagicMock()
    mock_social.extra_data.get.return_value = opaque_token
    result = decode_access_token(social=mock_social, backend=MagicMock())
    assert result["access_token"] is None


def test_oidc_config_custom_auth_pipeline(mock_oidc_config_file, mock_oidc_backend_config_file):
    custom_auth_pipeline = ("custom", "auth", "steps")
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=custom_auth_pipeline,
        oidc_auth_pipeline_extra=None,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )
    psa_authnz = PSAAuthnz(
        provider="oidc",
        oidc_config=manager.oidc_config,
        oidc_backend_config=manager.oidc_backends_config,
        app_config=mock_app.config,
    )
    assert psa_authnz.config["SOCIAL_AUTH_PIPELINE"] == custom_auth_pipeline


def test_oidc_backend_config_file_parsing(mock_oidc_config_file, mock_oidc_backend_config_file):
    """Basic test of backend config XML parsing"""
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=None,
        oidc_auth_pipeline_extra=None,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )

    parsed = manager.oidc_backends_config["oidc"]
    assert parsed["url"] == "login.example.com"
    assert parsed["client_id"] == "gxyclient"
    assert parsed["client_secret"] == "dummyclientsecret"
    assert parsed["redirect_uri"] == "$galaxy_url/authnz/$provider_name/callback"
    assert parsed["enable_idp_logout"] is True
    assert parsed["accepted_audiences"] == "gxyclient"
    assert parsed["domain"] == "example.com"


def test_oidc_config_auth_pipeline_extra(mock_oidc_config_file, mock_oidc_backend_config_file):
    """
    Test that the oidc_auth_pipeline_extra config option is used to extend the auth pipeline.
    """
    custom_auth_pipeline_extra = ["extra", "auth", "steps"]
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=None,
        oidc_auth_pipeline_extra=custom_auth_pipeline_extra,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )
    psa_authnz = PSAAuthnz(
        provider="oidc",
        oidc_config=manager.oidc_config,
        oidc_backend_config=manager.oidc_backends_config,
        app_config=mock_app.config,
    )
    assert psa_authnz.config["SOCIAL_AUTH_PIPELINE"] == AUTH_PIPELINE + tuple(custom_auth_pipeline_extra)


def test_oidc_config_custom_auth_pipeline_and_extra(mock_oidc_config_file, mock_oidc_backend_config_file):
    """
    Test that the oidc_auth_pipeline_extra config option is used to extend the auth pipeline,
    when a custom auth pipeline is also specified in the config file.
    """
    custom_auth_pipeline = ("custom", "auth", "steps")
    custom_auth_pipeline_extra = ["extra", "auth", "steps"]
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=custom_auth_pipeline,
        oidc_auth_pipeline_extra=custom_auth_pipeline_extra,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )
    psa_authnz = PSAAuthnz(
        provider="oidc",
        oidc_config=manager.oidc_config,
        oidc_backend_config=manager.oidc_backends_config,
        app_config=mock_app.config,
    )
    assert psa_authnz.config["SOCIAL_AUTH_PIPELINE"] == custom_auth_pipeline + tuple(custom_auth_pipeline_extra)


def make_psa_authnz(mock_oidc_config_file, mock_oidc_backend_config_file):
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=None,
        oidc_auth_pipeline_extra=None,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )
    return PSAAuthnz(
        provider="oidc",
        oidc_config=manager.oidc_config,
        oidc_backend_config=manager.oidc_backends_config,
        app_config=mock_app.config,
    )


@pytest.mark.parametrize(
    "global_activation, require_user_activation, expected_active, expected_emails",
    [
        (True, False, True, 0),
        (True, True, False, 1),
        (False, False, True, 0),
        (False, True, True, 0),
    ],
)
def test_apply_user_activation_policy(global_activation, require_user_activation, expected_active, expected_emails):
    user = SimpleNamespace(email="new@example.com", username="newuser", active=False)
    session = MagicMock()
    user_manager = MagicMock()
    trans = SimpleNamespace(
        app=SimpleNamespace(config=SimpleNamespace(user_activation_on=global_activation), user_manager=user_manager),
        sa_session=session,
    )

    apply_user_activation_policy(cast("ProvidesAppContext", trans), cast(model.User, user), require_user_activation)

    assert user.active is expected_active
    session.add.assert_called_once_with(user)
    session.commit.assert_called_once()
    assert user_manager.send_activation_email.call_count == expected_emails


def test_create_user_and_activate_only_applies_activation_policy_to_new_users(monkeypatch):
    new_user = SimpleNamespace(email="new@example.com", username="newuser", active=False)
    social_create = MagicMock(return_value={"is_new": True, "user": new_user})
    monkeypatch.setattr("galaxy.authnz.psa_authnz.social_create_user", social_create)
    session = MagicMock()
    user_manager = MagicMock()
    trans = SimpleNamespace(
        app=SimpleNamespace(config=SimpleNamespace(user_activation_on=True), user_manager=user_manager),
        sa_session=session,
    )
    strategy = SimpleNamespace(config={"GALAXY_TRANS": trans, "REQUIRE_USER_ACTIVATION": False})

    result = create_user_and_activate(strategy=strategy, details={}, backend=MagicMock())

    assert result == {"is_new": True, "user": new_user}
    assert new_user.active is True
    user_manager.send_activation_email.assert_not_called()

    existing_user = SimpleNamespace(email="existing@example.com", username="existing", active=False)
    social_create.return_value = {"is_new": False}
    result = create_user_and_activate(strategy=strategy, details={}, backend=MagicMock(), user=existing_user)

    assert result == {"is_new": False}
    assert existing_user.active is False
    assert session.add.call_count == 1
    assert session.commit.call_count == 1
    user_manager.send_activation_email.assert_not_called()


@pytest.mark.parametrize(
    "require_user_activation, expected_trusted, expected_send",
    [(True, False, True), (False, True, False)],
)
def test_create_and_activate_oidc_user_delegates_to_user_manager(
    require_user_activation, expected_trusted, expected_send
):
    user_manager = MagicMock()
    trans = SimpleNamespace(app=SimpleNamespace(user_manager=user_manager), sa_session=MagicMock())

    user = create_and_activate_oidc_user(
        cast("ProvidesAppContext", trans), "new@example.com", "newuser", require_user_activation
    )

    assert user is user_manager.create.return_value
    user_manager.create.assert_called_once_with(
        email="new@example.com",
        username="newuser",
        trans=trans,
        trusted_email=expected_trusted,
        send_activation_email=expected_send,
    )


def test_sync_user_profile_skips_when_account_interface_enabled():
    manager = MagicMock()
    session = MagicMock()
    notify = MagicMock()
    app_config = SimpleNamespace(enable_account_interface=True, enable_notification_system=True)
    notification_manager = SimpleNamespace(send_notification_internal=notify)
    app = SimpleNamespace(config=app_config, user_manager=manager, notification_manager=notification_manager)
    trans = SimpleNamespace(app=app, sa_session=session)
    strategy = SimpleNamespace(config={"GALAXY_TRANS": trans, "FIXED_DELEGATED_AUTH": True})
    user = SimpleNamespace(id=1, preferences={})
    details = {"email": "new@example.com", "username": "newname"}

    sync_user_profile(strategy=strategy, details=details, user=user)

    manager.update_email.assert_not_called()
    manager.update_username.assert_not_called()
    session.commit.assert_not_called()
    notify.assert_not_called()


def test_sync_user_profile_skips_when_fixed_delegated_auth_disabled():
    manager = MagicMock()
    session = MagicMock()
    notify = MagicMock()
    app_config = SimpleNamespace(enable_account_interface=False, enable_notification_system=True)
    notification_manager = SimpleNamespace(send_notification_internal=notify)
    app = SimpleNamespace(config=app_config, user_manager=manager, notification_manager=notification_manager)
    trans = SimpleNamespace(app=app, sa_session=session)
    strategy = SimpleNamespace(config={"GALAXY_TRANS": trans, "FIXED_DELEGATED_AUTH": False})
    user = SimpleNamespace(id=2, email="old@example.com", username="oldname", preferences={})
    details = {"email": "new@example.com", "username": "newname"}

    sync_user_profile(strategy=strategy, details=details, user=user)

    manager.update_email.assert_not_called()
    manager.update_username.assert_not_called()
    session.commit.assert_not_called()
    notify.assert_not_called()


def test_sync_user_profile_updates_when_account_interface_disabled():
    manager = MagicMock()
    session = MagicMock()
    notify = MagicMock()
    app_config = SimpleNamespace(enable_account_interface=False, enable_notification_system=True)
    notification_manager = SimpleNamespace(notifications_enabled=True, send_notification_internal=notify)
    app = SimpleNamespace(config=app_config, user_manager=manager, notification_manager=notification_manager)
    trans = SimpleNamespace(app=app, sa_session=session)
    strategy = SimpleNamespace(config={"GALAXY_TRANS": trans, "FIXED_DELEGATED_AUTH": True})
    user = SimpleNamespace(id=2, email="old@example.com", username="oldname", preferences={})
    details = {"email": "new@example.com", "username": "newname"}

    sync_user_profile(strategy=strategy, details=details, user=user)

    manager.update_email.assert_called_once_with(
        trans, user, "new@example.com", commit=False, send_activation_email=False, asserted_by_identity_provider=True
    )
    manager.update_username.assert_called_once_with(trans, user, "newname", commit=False)
    assert session.commit.call_count == 1
    notify.assert_called_once()


def test_authenticate_with_extra_scopes_does_not_accumulate(tmp_path, mock_oidc_config_file):
    backend_config_file = tmp_path / "oidc_backends_config_extra_scopes.xml"
    backend_config_file.write_text("""<?xml version="1.0"?>
    <OIDC>
        <provider name="cilogon">
            <url>https://cilogon.org</url>
            <client_id>gxyclient</client_id>
            <client_secret>dummyclientsecret</client_secret>
            <redirect_uri>https://galaxy.example.com/authnz/cilogon/callback</redirect_uri>
            <extra_scopes>profile</extra_scopes>
        </provider>
    </OIDC>
    """)
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=None,
        oidc_auth_pipeline_extra=None,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=backend_config_file
    )
    psa_authnz = PSAAuthnz(
        provider="cilogon",
        oidc_config=manager.oidc_config,
        oidc_backend_config=manager.oidc_backends_config["cilogon"],
        app_config=mock_app.config,
    )
    original_default_scope = CILogonOpenIdConnect.DEFAULT_SCOPE
    expected_default_scope = list(original_default_scope)
    observed_scopes = []

    def fake_do_auth(backend):
        observed_scopes.append(sorted(backend.get_scope()))
        return MagicMock()

    trans = MagicMock()
    trans.request.host = "https://galaxy.example.com"
    try:
        with (
            patch("galaxy.authnz.psa_authnz.on_the_fly_config"),
            patch("galaxy.authnz.psa_authnz.FlowState"),
            patch("galaxy.authnz.psa_authnz.authentication_id"),
            patch("galaxy.authnz.psa_authnz.do_auth", side_effect=fake_do_auth),
        ):
            for _ in range(3):
                psa_authnz.authenticate(trans)

        expected_scope = sorted(expected_default_scope + ["profile"])
        assert observed_scopes == [expected_scope] * 3
        assert CILogonOpenIdConnect.DEFAULT_SCOPE is original_default_scope
        assert CILogonOpenIdConnect.DEFAULT_SCOPE == expected_default_scope
    finally:
        original_default_scope[:] = expected_default_scope
        CILogonOpenIdConnect.DEFAULT_SCOPE = original_default_scope


def _user_with_identity(db_session, name, uid, deleted=False, purged=False):
    user = model.User(email=f"{name}@example.org", username=name, password="secret")
    user.deleted = deleted
    user.purged = purged
    db_session.add(user)
    db_session.flush()
    db_session.add(model.UserAuthnzToken(provider="keycloak", uid=uid, user=user))
    db_session.commit()
    return user


def _keycloak_backend():
    return SimpleNamespace(name="keycloak", strategy=SimpleNamespace(storage=Storage))


def test_identity_of_purged_user_signs_up_as_new_user(db_session):
    on_the_fly_config(db_session)
    _user_with_identity(db_session, "purged_user", "purged-uid", deleted=True, purged=True)
    backend = _keycloak_backend()

    remove_purged_user_association(backend=backend, uid="purged-uid")

    assert model.UserAuthnzToken.get_social_auth("keycloak", "purged-uid") is None
    result = social_user(backend, "purged-uid", user=None)
    assert result["user"] is None
    assert result["is_new"]


def test_identity_of_deleted_user_is_kept_but_cannot_log_in(db_session):
    on_the_fly_config(db_session)
    deleted_user = _user_with_identity(db_session, "deleted_user", "deleted-uid", deleted=True)
    backend = _keycloak_backend()

    remove_purged_user_association(backend=backend, uid="deleted-uid")

    result = social_user(backend, "deleted-uid", user=None)
    assert result["user"] is deleted_user
    with pytest.raises(AuthUserDeleted, match="marked deleted"):
        reject_deleted_user(backend=backend, user=result["user"])


def test_identity_of_active_user_logs_in(db_session):
    on_the_fly_config(db_session)
    active_user = _user_with_identity(db_session, "active_user", "active-uid")
    backend = _keycloak_backend()

    remove_purged_user_association(backend=backend, uid="active-uid")

    result = social_user(backend, "active-uid", user=None)
    assert result["user"] is active_user
    reject_deleted_user(backend=backend, user=result["user"])


def test_purged_user_matched_by_email_is_told_account_is_gone(db_session):
    on_the_fly_config(db_session)
    purged_user = _user_with_identity(db_session, "purged_by_email", "purged-by-email-uid", deleted=True, purged=True)

    with pytest.raises(AuthUserDeleted, match="permanently deleted"):
        reject_deleted_user(backend=_keycloak_backend(), user=purged_user)


def _match_access_token(mock_oidc_config_file, mock_oidc_backend_config_file, user):
    mock_app = MagicMock()
    mock_app.config = SimpleNamespace(
        oidc_auth_pipeline=None,
        oidc_auth_pipeline_extra=None,
        oidc=defaultdict(dict),
        fixed_delegated_auth=False,
        oidc_scope_prefix="https://galaxyproject.org/api",
    )
    manager = AuthnzManager(
        app=mock_app, oidc_config_file=mock_oidc_config_file, oidc_backends_config_file=mock_oidc_backend_config_file
    )
    backend = MagicMock()
    backend.decode_user_access_token.return_value = (user, {"sub": "uid", "scope": "https://galaxyproject.org/api:*"})
    with patch.object(manager, "_get_authnz_backend", return_value=(True, "", backend)):
        return manager.match_access_token_to_user(MagicMock(), "access-token")


def test_access_token_of_deleted_user_is_rejected(mock_oidc_config_file, mock_oidc_backend_config_file):
    deleted_user = model.User(email="deleted_token_user@example.org", username="deleted_token_user")
    deleted_user.deleted = True

    with pytest.raises(exceptions.AuthenticationFailed, match="deactivated"):
        _match_access_token(mock_oidc_config_file, mock_oidc_backend_config_file, deleted_user)


def test_access_token_of_purged_user_asks_to_log_in(mock_oidc_config_file, mock_oidc_backend_config_file):
    purged_user = model.User(email="purged_token_user@example.org", username="purged_token_user")
    purged_user.deleted = True
    purged_user.purged = True

    with pytest.raises(exceptions.AuthenticationFailed, match="should log into Galaxy at least once"):
        _match_access_token(mock_oidc_config_file, mock_oidc_backend_config_file, purged_user)
