from types import SimpleNamespace

import pytest

from galaxy.auth.providers import ldap_ad

USER_DN = "uid=alice,dc=example,dc=org"
PASSWORD = "correct-password"


class InvalidCredentials(Exception):
    pass


class Directory:
    """
    Directory server that allows unauthenticated binds: a simple bind with a DN and
    an empty password succeeds and leaves the session anonymous (RFC 4513 5.1.2).
    """

    def __init__(self):
        self.binds = []
        self.authzid = f"dn:{USER_DN}"

    def bind(self, dn, password):
        """Return the authorization identity "Who am I?" reports for the session."""
        self.binds.append((dn, password))
        if not password:
            return ""
        if (dn, password) != (USER_DN, PASSWORD):
            raise InvalidCredentials(dn)
        return self.authzid


class PythonLdapConnection:
    def __init__(self, directory):
        self.directory = directory

    def simple_bind_s(self, who, cred):
        self.authzid = self.directory.bind(who, cred)

    def whoami_s(self):
        return self.authzid


class Ldap3Connection:
    def __init__(self, directory, user, password):
        self.authzid = directory.bind(user, password)
        self.extend = SimpleNamespace(standard=SimpleNamespace(who_am_i=lambda: self.authzid))

    def start_tls(self):
        pass

    def unbind(self):
        pass


@pytest.fixture
def directory():
    return Directory()


@pytest.fixture(params=["ldap", "ldap3"])
def login(request, monkeypatch, directory):
    if request.param == "ldap":
        library = SimpleNamespace(
            OPT_REFERRALS=0,
            PROTOCOL_ERROR=NotImplementedError,
            set_option=lambda *args: None,
            initialize=lambda server: PythonLdapConnection(directory),
        )
        provider = ldap_ad.LDAP()
    else:
        library = SimpleNamespace(
            ALL="ALL",
            AUTO_BIND_NO_TLS="NO_TLS",
            AUTO_BIND_TLS_BEFORE_BIND="TLS_BEFORE_BIND",
            Server=lambda *args, **kwargs: None,
            Connection=lambda server, user, password, auto_bind: Ldap3Connection(directory, user, password),
        )
        provider = ldap_ad.LDAP3()
    monkeypatch.setattr(ldap_ad, request.param, library)

    def login(password):
        options = {
            "server": "ldap://localhost",
            "login-use-username": "True",
            "bind-user": "uid={username},dc=example,dc=org",
            "bind-password": "{password}",
            "auto-register-email": "{username}@example.org",
            "auto-register-username": "{username}",
            "redact_username_in_logs": False,
        }
        return provider.authenticate(None, "alice", password, options, None)[0] is True

    return login


def test_correct_password_is_accepted(login, directory):
    assert login(PASSWORD)
    assert directory.binds == [(USER_DN, PASSWORD)]


def test_wrong_password_is_rejected(login):
    assert not login("wrong-password")


def test_empty_password_is_rejected_without_binding(login, directory):
    assert not login("")
    assert directory.binds == []


@pytest.mark.parametrize("anonymous_authzid", ["", None])
def test_session_without_identity_is_rejected(login, directory, anonymous_authzid):
    directory.authzid = anonymous_authzid
    assert not login(PASSWORD)
