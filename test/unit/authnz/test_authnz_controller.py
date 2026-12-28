import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from webob import Request

from galaxy import model
from galaxy.app_unittest_utils.galaxy_mock import MockTrans
from galaxy.authnz.flow_state import InvalidFlow
from galaxy.authnz.managers import AuthnzManager
from galaxy.web.framework.base import Response
from galaxy.webapps.base.webapp import GalaxyWebTransaction
from galaxy.webapps.galaxy.controllers.authnz import OIDC


@pytest.fixture
def trans(monkeypatch):
    trans = SimpleNamespace(
        app=SimpleNamespace(
            config=SimpleNamespace(enable_oidc=True, allowed_login_redirect_hosts=[]),
            authnz_manager=Mock(spec=AuthnzManager),
        ),
        user=None,
        session_csrf_token="csrf",
        response=Response(),
        handle_user_login=Mock(),
        set_cookie=Mock(),
        get_cookie=Mock(return_value=None),
    )
    trans.check_csrf_token = GalaxyWebTransaction.check_csrf_token.__get__(trans)
    monkeypatch.setattr("galaxy.webapps.galaxy.controllers.authnz.url_for", lambda path: path)
    return trans


def request(trans, action, *, method="POST", csrf="csrf", **kwargs):
    fields = {"confirmation_id": "pending", "session_csrf_token": csrf, **kwargs}
    trans.request = Request.blank(
        f"/authnz/keycloak/{action}", method=method, POST=fields if method == "POST" else None
    )
    controller = object.__new__(OIDC)
    return json.loads(getattr(controller, action)(trans, "keycloak", **fields))


@pytest.mark.parametrize("action", ["create_user", "cancel_user_creation"])
@pytest.mark.parametrize("method,csrf,status", [("GET", "csrf", 405), ("POST", "", 403), ("POST", "wrong", 403)])
def test_confirmation_guards_reject_before_calling_manager(trans, action, method, csrf, status):
    result = request(trans, action, method=method, csrf=csrf)
    assert trans.response.status == status
    assert trans.response.get_content_type() == "application/json"
    assert trans.response.headers["Cache-Control"] == "no-store"
    assert "err_msg" in result
    if method == "GET":
        assert trans.response.headers["Allow"] == "POST"
    assert trans.app.authnz_manager.mock_calls == []
    trans.handle_user_login.assert_not_called()


@pytest.mark.parametrize("parameter", ["token", "provider_token", "callback", "jsonp"])
def test_confirmation_rejects_legacy_credentials_and_jsonp(trans, parameter):
    result = request(trans, "create_user", **{parameter: "untrusted"})
    assert trans.response.status == 400
    assert "err_msg" in result
    assert trans.app.authnz_manager.mock_calls == []
    trans.handle_user_login.assert_not_called()


@pytest.mark.parametrize("context", ["logged_in", "disabled"])
def test_confirmation_rejects_invalid_registration_context(trans, context):
    if context == "logged_in":
        trans.user = object()
    else:
        trans.app.config.enable_oidc = False
    result = request(trans, "create_user")
    assert trans.response.status == 400
    assert "err_msg" in result
    assert trans.app.authnz_manager.mock_calls == []


def test_invalid_confirmation_returns_error_without_login(trans):
    trans.app.authnz_manager.create_user.side_effect = InvalidFlow()
    result = request(trans, "create_user")
    assert trans.response.status == 400
    assert "err_msg" in result
    trans.handle_user_login.assert_not_called()
    trans.set_cookie.assert_not_called()


def test_cancellation_returns_empty_response_without_login(trans):
    result = request(trans, "cancel_user_creation")
    assert trans.response.status == 200
    assert result == {}
    trans.app.authnz_manager.cancel_user_creation.assert_called_once_with("keycloak", "pending", trans)
    trans.handle_user_login.assert_not_called()


def logout(trans, **kwargs):
    trans.request = Request.blank("/authnz/keycloak/logout")
    trans.debug = False
    trans.app.config.post_user_logout_href = None
    trans.handle_user_logout = Mock()
    trans.app.authnz_manager.logout.return_value = (True, "", "https://idp.example.org/logout")
    controller = object.__new__(OIDC)
    return json.loads(controller.logout(trans, "keycloak", **kwargs))


@pytest.mark.parametrize("csrf", [None, "", "wrong"])
def test_logout_requires_csrf_token_for_logged_in_user(trans, csrf):
    trans.user = object()
    kwargs = {} if csrf is None else {"session_csrf_token": csrf}
    result = logout(trans, **kwargs)
    assert trans.response.status == 403
    assert "err_msg" in result
    assert "redirect_uri" not in result and "message" not in result
    assert trans.app.authnz_manager.mock_calls == []
    trans.handle_user_logout.assert_not_called()


def test_logout_with_csrf_token_logs_user_out(trans):
    trans.user = object()
    result = logout(trans, session_csrf_token="csrf")
    assert trans.response.status == 200
    assert result == {"redirect_uri": "https://idp.example.org/logout"}
    trans.app.authnz_manager.logout.assert_called_once()
    trans.handle_user_logout.assert_called_once()


def test_logout_after_galaxy_logout_returns_idp_url_without_token(trans):
    # The client ends the Galaxy session first, so this request runs on a fresh anonymous session.
    result = logout(trans)
    assert trans.response.status == 200
    assert result == {"redirect_uri": "https://idp.example.org/logout"}
    trans.handle_user_logout.assert_not_called()


def test_get_logout_url_passes_csrf_token_to_logout(trans, monkeypatch):
    monkeypatch.setattr("galaxy.webapps.galaxy.controllers.authnz.url_for", lambda **kwargs: kwargs)
    trans.response.send_redirect = Mock()
    controller = object.__new__(OIDC)
    controller.get_logout_url(trans, provider="keycloak", session_csrf_token="csrf")
    trans.response.send_redirect.assert_called_once()
    redirect = trans.response.send_redirect.call_args.args[0]
    assert redirect["action"] == "logout"
    assert redirect["provider"] == "keycloak"
    assert redirect["session_csrf_token"] == "csrf"


@pytest.fixture
def linked(trans):
    """Two users, the first logged in with two Google logins and one Keycloak login."""
    mock_trans = MockTrans()
    trans.sa_session = mock_trans.sa_session
    trans.app.security = mock_trans.app.security
    manager = object.__new__(AuthnzManager)
    manager.oidc_backends_config = {"google": {"label": "Google Workspace"}, "keycloak": {}}
    trans.app.authnz_manager = manager
    trans.user = model.User(email="jane@example.org", username="jane", password="password")
    other_user = model.User(email="joe@example.org", username="joe", password="password")
    trans.sa_session.add_all([trans.user, other_user])
    trans.sa_session.flush()
    logins = {
        uid: model.UserAuthnzToken(provider, uid, user=user)
        for provider, uid, user in [
            ("google-openidconnect", "first", trans.user),
            ("google-openidconnect", "second", trans.user),
            ("keycloak", "sso", trans.user),
            ("google-openidconnect", "other", other_user),
        ]
    }
    trans.sa_session.add_all(logins.values())
    trans.sa_session.commit()
    trans.login_ids = {uid: trans.app.security.encode_id(login.id) for uid, login in logins.items()}
    return trans


def disconnect(trans, provider, id=None, *, method="DELETE", csrf: str | None = "csrf"):
    trans.request = Request.blank(f"/authnz/{provider}/disconnect/", method=method)
    kwargs = {} if csrf is None else {"session_csrf_token": csrf}
    controller = object.__new__(OIDC)
    return json.loads(controller.disconnect(trans, provider, id=id, **kwargs))


def remaining_logins(trans):
    return set(trans.sa_session.scalars(select(model.UserAuthnzToken.uid)))


ALL_LOGINS = {"first", "second", "sso", "other"}


def test_index_names_provider_as_configured(linked):
    linked.debug = False
    linked.get_user = lambda: linked.user
    controller = object.__new__(OIDC)
    login = {entry["id"]: entry for entry in json.loads(controller.index(linked))}[linked.login_ids["first"]]
    assert login["provider"] == "google"
    assert login["provider_label"] == "Google Workspace"


@pytest.mark.parametrize("provider", ["google", "google-openidconnect"])
@pytest.mark.parametrize("chosen", ["first", "second"])
def test_disconnect_deletes_only_the_chosen_login(linked, provider, chosen):
    result = disconnect(linked, provider, linked.login_ids[chosen])
    assert linked.response.status == 200
    assert result == {}
    assert remaining_logins(linked) == ALL_LOGINS - {chosen}


@pytest.mark.parametrize("provider", ["google", "google-openidconnect"])
def test_disconnect_login_of_provider_no_longer_configured(linked, provider):
    linked.app.authnz_manager.oidc_backends_config = {}
    disconnect(linked, provider, linked.login_ids["second"])
    assert linked.response.status == 200
    assert remaining_logins(linked) == ALL_LOGINS - {"second"}


@pytest.mark.parametrize(
    "provider,chosen",
    [("google", "other"), ("google", "sso"), ("keycloak", "first"), ("unknown", "first")],
)
def test_disconnect_refuses_login_of_other_user_or_provider(linked, provider, chosen):
    result = disconnect(linked, provider, linked.login_ids[chosen])
    assert linked.response.status == 404
    assert result == {"err_msg": "This login is not linked to your account."}
    assert remaining_logins(linked) == ALL_LOGINS


def test_disconnect_reports_login_that_is_already_gone(linked):
    disconnect(linked, "google", linked.login_ids["first"])
    result = disconnect(linked, "google", linked.login_ids["first"])
    assert linked.response.status == 404
    assert "err_msg" in result
    assert remaining_logins(linked) == ALL_LOGINS - {"first"}


@pytest.mark.parametrize("id", [None, "", "not-an-id", "jane@example.org", "abcd"])
def test_disconnect_requires_valid_id(linked, id):
    result = disconnect(linked, "google", id)
    assert linked.response.status == 400
    assert "err_msg" in result
    assert remaining_logins(linked) == ALL_LOGINS


@pytest.mark.parametrize(
    "method,csrf,status",
    [("GET", "csrf", 405), ("POST", "csrf", 405), ("DELETE", None, 403), ("DELETE", "", 403), ("DELETE", "wrong", 403)],
)
def test_disconnect_guards(linked, method, csrf, status):
    result = disconnect(linked, "google", linked.login_ids["first"], method=method, csrf=csrf)
    assert linked.response.status == status
    assert "err_msg" in result
    if status == 405:
        assert linked.response.headers["Allow"] == "DELETE"
    assert remaining_logins(linked) == ALL_LOGINS


def test_disconnect_requires_login(linked):
    linked.user = None
    result = disconnect(linked, "google", linked.login_ids["first"])
    assert linked.response.status == 403
    assert "err_msg" in result
    assert remaining_logins(linked) == ALL_LOGINS


def test_disconnect_when_oidc_is_disabled(linked):
    linked.app.config.enable_oidc = False
    linked.app.authnz_manager = None
    result = disconnect(linked, "google", linked.login_ids["first"])
    assert linked.response.status == 400
    assert "err_msg" in result
    assert remaining_logins(linked) == ALL_LOGINS
