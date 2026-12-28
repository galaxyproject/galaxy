from types import SimpleNamespace

import pytest

from galaxy.auth import AuthManager
from galaxy.auth.providers import AuthProvider
from galaxy.model import User


class AcceptsAnyPassword(AuthProvider):
    """Stands in for an external service that does not refuse an empty password itself."""

    plugin_type = "accepts_any_password"

    def authenticate(self, email, username, password, options, request):
        return True, email, username

    def authenticate_user(self, user, password, options, request):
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
