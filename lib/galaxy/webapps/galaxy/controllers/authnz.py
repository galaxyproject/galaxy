"""
OAuth 2.0 and OpenID Connect Authentication and Authorization Controller.
"""

import datetime
import json
import logging
from functools import partial
from typing import (
    Any,
    TYPE_CHECKING,
)
from urllib.parse import quote

import jwt

from galaxy import (
    exceptions,
    web,
)
from galaxy.authnz.flow_state import InvalidFlow
from galaxy.authnz.psa_authnz import SESSION_LOGIN_COOKIE_NAME
from galaxy.util import (
    asbool,
    is_safe_local_redirect,
    is_safe_login_redirect,
    url_get,
    URL_SAFE_CHARACTERS,
)
from galaxy.web import url_for
from galaxy.webapps.base.controller import BaseUIController

if TYPE_CHECKING:
    from galaxy.webapps.base.webapp import GalaxyWebTransaction

log = logging.getLogger(__name__)

PROVIDER_COOKIE_NAME = "galaxy-oidc-provider"
LOGIN_NEXT_COOKIE_NAME = "galaxy-oidc-login-next"


def is_allowed_login_redirect(trans, target, base_url: str | None = None) -> bool:
    """Check a post-login destination against ``allowed_login_redirect_hosts``, logging refusals."""
    if is_safe_login_redirect(target, trans.app.config.allowed_login_redirect_hosts, base_url=base_url):
        return True
    log.warning("Ignoring post-login redirect target that is not allowed: %s", target)
    return False


def login_destination(trans) -> str:
    """The URL to send the user to once this OIDC login completes.

    The login-next cookie is set from a value the client sent, so it is checked against
    ``allowed_login_redirect_hosts`` before use.
    """
    login_next = trans.get_cookie(name=LOGIN_NEXT_COOKIE_NAME)
    # The cookie can hold the literal string 'None', which is not a destination.
    if not login_next or login_next == "None":
        return url_for("/")
    if not is_allowed_login_redirect(trans, login_next):
        return url_for("/")
    # The client sends the destination percent-decoded, and url_for and the Location
    # header both need it encoded.
    login_next = quote(login_next, safe=URL_SAFE_CHARACTERS)
    # Only paths on this server need galaxy_url_prefix.
    return url_for(login_next) if is_safe_local_redirect(login_next) else login_next


def remember_login(trans, provider: str, user) -> None:
    """Record the provider and login a session was started with, so logout can end the same one."""
    trans.set_cookie(value=provider, name=PROVIDER_COOKIE_NAME)
    # social-core sets social_user on the user it logs in. A user created after confirmation has
    # only one login and needs no id, but the cookie of an earlier session has to be cleared.
    login = getattr(user, "social_user", None)
    login_id = trans.app.security.encode_id(login.id) if login else ""
    trans.set_cookie(value=login_id, name=SESSION_LOGIN_COOKIE_NAME)


def json_response(trans, status: int, data: dict[str, Any]) -> str:
    trans.response.status = status
    trans.response.set_content_type("application/json")
    trans.response.headers["Cache-Control"] = "no-store"
    return json.dumps(data)


class OIDC(BaseUIController):
    @web.json
    @web.expose
    @web.require_login("list third-party identities")
    def index(self, trans: "GalaxyWebTransaction", **kwargs):
        """
        GET /authnz/
            returns a list of third-party identities associated with the user.

        :type  trans: galaxy.webapps.base.webapp.GalaxyWebTransaction
        :param trans: Galaxy web transaction.

        :param kwargs: empty dict

        :rtype: list of dicts
        :return: a list of third-party identities associated with the user account.
        """
        rtv = []

        # Process PSA tokens (unified authentication system)
        for authnz in trans.user.social_auth:
            # Name the provider as the configuration does, not by its PSA backend name
            # (e.g. "google", not "google-openidconnect").
            provider = trans.app.authnz_manager.unify_provider_name(authnz.provider) or authnz.provider
            token_info = {
                "id": trans.app.security.encode_id(authnz.id),
                "provider": provider,
                "email": authnz.uid,
            }

            # Add provider label if available
            provider_label = trans.app.authnz_manager.oidc_backends_config.get(provider, {}).get("label", provider)
            token_info["provider_label"] = provider_label

            # Try to extract expiration from id_token if available
            if authnz.extra_data and "id_token" in authnz.extra_data:
                try:
                    userinfo = jwt.decode(
                        authnz.extra_data["id_token"],
                        options={"verify_signature": False, "verify_aud": False, "verify_exp": False},
                    )
                    if "exp" in userinfo:
                        token_info["expiration"] = str(datetime.datetime.utcfromtimestamp(userinfo["exp"]))
                    # Update email from token if available and different
                    if "email" in userinfo:
                        token_info["email"] = userinfo["email"]
                except Exception:
                    # If token decoding fails, continue without expiration info
                    pass

            rtv.append(token_info)

        return rtv

    @web.json
    @web.expose
    def login(self, trans: "GalaxyWebTransaction", provider, idphint=None, next=None, redirect=None):
        if not trans.app.config.enable_oidc:
            msg = "Login to Galaxy using third-party identities is not enabled on this Galaxy instance."
            log.debug(msg)
            return trans.show_error_message(msg)
        if next:
            trans.set_cookie(value=next, name=LOGIN_NEXT_COOKIE_NAME, age=1)
        else:
            # If no next parameter is provided, ensure we unset any existing next cookie.
            trans.set_cookie(value="/", name=LOGIN_NEXT_COOKIE_NAME)
        success, message, redirect_uri = trans.app.authnz_manager.authenticate(provider, trans, idphint)
        if success:
            if redirect and redirect.lower() == "true":
                return trans.response.send_redirect(redirect_uri)
            else:
                return {"redirect_uri": redirect_uri}
        else:
            raise exceptions.AuthenticationFailed(message)

    @web.expose
    def callback(self, trans: "GalaxyWebTransaction", provider, idphint=None, **kwargs):
        user = trans.user.username if trans.user is not None else "anonymous"
        login_next = login_destination(trans)
        if not bool(kwargs):
            log.warning(f"OIDC callback received no data for provider `{provider}` and user `{user}`")
            return trans.show_error_message(
                f"Did not receive any information from the `{provider}` identity provider to complete user `{user}` authentication "
                "flow. Please try again, and if the problem persists, contact the Galaxy instance admin. Also note "
                "that this endpoint is to receive authentication callbacks only, and should not be called/reached by "
                "a user."
            )
        if "error" in kwargs:
            log.warning(
                "Error handling authentication callback from `{}` identity provider for user `{}` login request."
                " Error message: {}".format(provider, user, kwargs.get("error", "None"))
            )
            error_description = kwargs.get("error_description")
            if error_description:
                error_msg = error_description
            else:
                error_msg = (
                    f"Failed to handle authentication callback from {provider}. "
                    "Please try again, and if the problem persists, contact "
                    "the Galaxy instance admin."
                )
            redirect_to = trans.url_builder("/login/start", message=error_msg, status="danger")
            return trans.response.send_redirect(redirect_to)
        try:
            success, message, (redirect_url, user) = trans.app.authnz_manager.callback(
                provider,
                kwargs.get("state", " "),
                kwargs["code"],
                trans,
                login_redirect_url=login_next,
                idphint=idphint,
            )
        except exceptions.AuthenticationFailed:
            raise
        if success is False:
            return trans.show_error_message(message)
        if redirect_url is None:
            redirect_url = url_for("/")
        # The backend returns complete URLs, which already carry galaxy_url_prefix. A
        # login/start URL other than the destination means the login stopped for
        # account confirmation or linking.
        if redirect_url != login_next and redirect_url.startswith(f"{url_for('/login/start')}?"):
            return trans.response.send_redirect(redirect_url)

        user = user if user is not None else trans.user
        if user is None:
            return trans.show_error_message(
                f"An unknown error occurred when handling the callback from `{provider}` "
                "identity provider. Please try again, and if the problem persists, "
                "contact the Galaxy instance admin."
            )
        trans.handle_user_login(user)
        remember_login(trans, provider, user)
        # Clear the login next cookie back to default.
        trans.set_cookie(value="/", name=LOGIN_NEXT_COOKIE_NAME)
        return trans.response.send_redirect(redirect_url)

    @web.expose
    def create_user(self, trans: "GalaxyWebTransaction", provider=None, **kwargs):
        return self._complete_user_confirmation(trans, provider, kwargs)

    @web.expose
    def cancel_user_creation(self, trans: "GalaxyWebTransaction", provider=None, **kwargs):
        return self._complete_user_confirmation(trans, provider, kwargs, cancel=True)

    def _complete_user_confirmation(self, trans, provider, kwargs, cancel=False):
        respond = partial(json_response, trans)

        # Enforce these at the action, including the generic controller/action route.
        if trans.request.method != "POST":
            trans.response.headers["Allow"] = "POST"
            return respond(405, {"err_msg": "Account confirmation requires POST."})
        if not trans.app.config.enable_oidc or trans.user or not isinstance(provider, str) or not provider:
            return respond(400, {"err_msg": str(InvalidFlow())})
        payload = trans.request.POST
        if trans.check_csrf_token(payload):
            return respond(403, {"err_msg": "Invalid session token. Please reload the login page."})
        if any(key in kwargs for key in ("token", "provider_token", "callback", "jsonp")):
            return respond(400, {"err_msg": str(InvalidFlow())})
        try:
            confirmation_id = payload.get("confirmation_id")
            if cancel:
                trans.app.authnz_manager.cancel_user_creation(provider, confirmation_id, trans)
                return respond(200, {})
            success, message, (redirect_url, user) = trans.app.authnz_manager.create_user(
                provider, confirmation_id=confirmation_id, trans=trans, login_redirect_url=login_destination(trans)
            )
            if not success or user is None:
                return respond(400, {"err_msg": str(InvalidFlow())})
        except exceptions.AuthenticationFailed:
            return respond(400, {"err_msg": str(InvalidFlow())})
        trans.handle_user_login(user)
        remember_login(trans, provider, user)
        trans.set_cookie(value="/", name=LOGIN_NEXT_COOKIE_NAME)
        return respond(200, {"redirect_uri": redirect_url or url_for("/")})

    @web.expose
    def disconnect(self, trans: "GalaxyWebTransaction", provider, id=None, **kwargs):
        """
        DELETE /authnz/{provider}/disconnect/{id}
            unlinks one of the user's logins, identified by its id in ``GET /authnz``.
        """
        respond = partial(json_response, trans)

        # Enforce these at the action, including the generic controller/action route.
        if trans.request.method != "DELETE":
            trans.response.headers["Allow"] = "DELETE"
            return respond(405, {"err_msg": "Disconnecting a login requires DELETE."})
        if not trans.app.config.enable_oidc:
            return respond(400, {"err_msg": "Third-party logins are not enabled on this Galaxy instance."})
        if not trans.user:
            return respond(403, {"err_msg": "You must be logged in to disconnect a login."})
        if message := trans.check_csrf_token(kwargs):
            return respond(403, {"err_msg": message})
        if not id:
            return respond(400, {"err_msg": "The id of the login to disconnect is required."})
        try:
            login_id = trans.app.security.decode_id(id, object_name="login")
            trans.app.authnz_manager.disconnect(provider, trans, login_id)
        except exceptions.MessageException as e:
            return respond(e.status_code, {"err_msg": str(e)})
        return respond(200, {})

    @web.json
    @web.expose
    def logout(self, trans: "GalaxyWebTransaction", provider, logout_all=False, **kwargs):
        if not trans.app.config.enable_oidc:
            msg = "Login to Galaxy using third-party identities is not enabled on this Galaxy instance."
            log.debug(msg)
            return {"message": msg}
        logged_in = trans.user is not None
        if logged_in and (message := trans.check_csrf_token(kwargs)):
            trans.response.status = 403
            return {"err_msg": message}
        post_user_logout_href = trans.app.config.post_user_logout_href
        if post_user_logout_href is not None:
            post_user_logout_href = trans.request.base + url_for(post_user_logout_href)
        success, message, redirect_uri = trans.app.authnz_manager.logout(
            provider, trans, post_user_logout_href=post_user_logout_href
        )
        # A session without a user has nothing to end; only the IdP URL is needed then.
        if logged_in:
            trans.handle_user_logout(logout_all=asbool(logout_all))
        if success:
            return {"redirect_uri": redirect_uri}
        else:
            return {"message": message}

    @web.expose
    def get_logout_url(self, trans: "GalaxyWebTransaction", provider=None, logout_all=False, **kwargs):
        idp_provider = provider if provider else trans.get_cookie(name=PROVIDER_COOKIE_NAME)
        if idp_provider:
            params = {"controller": "authnz", "action": "logout", "provider": idp_provider, "logout_all": logout_all}
            if session_csrf_token := kwargs.get("session_csrf_token"):
                params["session_csrf_token"] = session_csrf_token
            return trans.response.send_redirect(url_for(**params))

    @web.expose
    @web.json
    def get_cilogon_idps(self, trans: "GalaxyWebTransaction", **kwargs):
        try:
            cilogon_idps = json.loads(url_get("https://cilogon.org/idplist/", params=dict(kwargs)))
        except Exception as e:
            raise Exception(f"Invalid server response. {str(e)}.")

        if allowed_idps := trans.app.authnz_manager.get_allowed_idps():
            validated_idps = list(filter(lambda idp: idp["EntityID"] in allowed_idps, cilogon_idps))

            if not (len(validated_idps) == len(allowed_idps)):
                validated_entity_ids = [entity["EntityID"] for entity in validated_idps]

                for idp in allowed_idps:
                    if idp not in validated_entity_ids:
                        log.debug(
                            "Invalid EntityID entered: %s. Use https://cilogon.org/idplist/ to find desired institution's EntityID.",
                            idp,
                        )

            return validated_idps
        else:
            return cilogon_idps
