from types import SimpleNamespace

import pytest

from galaxy.app_unittest_utils.galaxy_mock import MockTrans
from galaxy.auth import AuthManager
from galaxy.auth.providers import AuthProvider
from galaxy.model import User


class AcceptsAnyPassword(AuthProvider):
    """Stands in for an external service that does not refuse an empty password itself."""

    plugin_type = "accepts_any_password"

    def __init__(self):
        self.asked_about = []

    def authenticate(self, email, username, password, options, request):
        self.asked_about.append(password)
        return True, email, username

    def authenticate_user(self, user, password, options, request):
        self.asked_about.append(password)
        return True


@pytest.fixture
def auth_manager(tmp_path):
    config = SimpleNamespace(
        redact_username_in_logs=False,
        auth_config_file=str(tmp_path / "auth_conf.xml"),
        is_set=lambda option: False,
    )
    # No auth_conf.xml, so this is the default local authenticator, which allows password changes
    manager = AuthManager(config)
    manager.authenticators = [
        authenticator._replace(plugin=AcceptsAnyPassword()) for authenticator in manager.authenticators
    ]
    return manager


@pytest.fixture
def provider(auth_manager):
    return auth_manager.authenticators[0].plugin


@pytest.fixture
def provider_options(auth_manager):
    return auth_manager.authenticators[0].options


@pytest.fixture
def user():
    return User(email="alice@example.org", username="alice")


@pytest.mark.parametrize("password", ["", None])
def test_check_password_refuses_empty_password(auth_manager, user, password):
    assert auth_manager.check_password(user, password, None) is False


def test_check_password_asks_providers_about_other_passwords(auth_manager, user):
    assert auth_manager.check_password(user, "secret", None) is True


@pytest.mark.parametrize("current_password", ["", None])
def test_check_change_password_refuses_empty_current_password(auth_manager, user, current_password):
    assert auth_manager.check_change_password(user, current_password, None) == "Invalid current password."


def test_check_change_password_asks_providers_about_other_passwords(auth_manager, user):
    assert auth_manager.check_change_password(user, "secret", None) is None


@pytest.mark.parametrize("password", ["", None])
def test_check_auto_registration_refuses_empty_password(auth_manager, provider, provider_options, password):
    provider_options["auto-register"] = "True"
    auth_return = auth_manager.check_auto_registration(MockTrans(), "alice@example.org", password)
    assert auth_return["auto_reg"] is False
    assert provider.asked_about == []


def test_check_auto_registration_asks_providers_about_other_passwords(auth_manager, provider, provider_options):
    provider_options["auto-register"] = "True"
    auth_return = auth_manager.check_auto_registration(MockTrans(), "alice@example.org", "secret")
    assert auth_return["auto_reg"] is True
    assert provider.asked_about == ["secret"]


@pytest.mark.parametrize("password", ["", None])
def test_check_registration_allowed_refuses_empty_challenge_password(
    auth_manager, provider, provider_options, password
):
    provider_options["allow-register"] = "challenge"
    message, status = auth_manager.check_registration_allowed("alice@example.org", "alice", password, None)
    assert (message, status) == ("Invalid email address/username or password.", "error")
    assert provider.asked_about == []


def test_check_registration_allowed_asks_providers_about_other_challenge_passwords(
    auth_manager, provider, provider_options
):
    provider_options["allow-register"] = "challenge"
    message, status = auth_manager.check_registration_allowed("alice@example.org", "alice", "secret", None)
    assert (message, status) == ("", "done")
    assert provider.asked_about == ["secret"]
