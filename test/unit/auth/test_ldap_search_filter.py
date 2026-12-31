from types import SimpleNamespace

import pytest

from galaxy.auth.providers import ldap_ad


class SearchRecorder:
    """Connection for either LDAP client library that keeps what it was asked to search and bind with."""

    def __init__(self):
        self.filters = []
        self.bases = []
        self.bind_users = []
        self.response = []
        self.extend = SimpleNamespace(standard=SimpleNamespace(who_am_i=lambda: "dn:"))

    def simple_bind_s(self, *args):
        self.bind_users.extend(args[:1])

    def whoami_s(self):
        return "dn:"

    def start_tls(self):
        pass

    def unbind(self):
        pass

    def search_ext_s(self, base, scope, search_filter, attributes, **kwargs):
        self.bases.append(base)
        self.filters.append(search_filter)
        return []

    def search(self, search_base, search_filter, **kwargs):
        self.bases.append(search_base)
        self.filters.append(search_filter)


OPTIONS = {
    "server": "ldap://localhost",
    "login-use-username": "True",
    "search-fields": "uid,mail",
    "search-base": "dc=example,dc=com",
    "search-filter": "(&(objectClass=user)(uid={username}))",
    "bind-password": "{password}",
    "redact_username_in_logs": True,
}


@pytest.fixture
def connection():
    return SearchRecorder()


@pytest.fixture(params=["ldap", "ldap3"])
def provider(request, monkeypatch, connection):
    def connect(server, user=None, **kwargs):
        if user is not None:
            connection.bind_users.append(user)
        return connection

    if request.param == "ldap":
        library = SimpleNamespace(
            OPT_REFERRALS=0,
            SCOPE_SUBTREE=2,
            PROTOCOL_ERROR=RuntimeError,
            set_option=lambda *args: None,
            initialize=connect,
        )
        provider = ldap_ad.LDAP()
    else:
        library = SimpleNamespace(SUBTREE="SUBTREE", LDAPExtensionError=RuntimeError, Connection=connect)
        provider = ldap_ad.LDAP3()
        monkeypatch.setattr(provider, "get_server", lambda options, params: None)
        provider.server, provider.auto_bind, provider.ldap_tls = None, True, True
    monkeypatch.setattr(ldap_ad, request.param, library)
    return provider


@pytest.fixture
def search_filter(provider, connection):
    def search(username, template=OPTIONS["search-filter"]):
        provider.ldap_search(None, username, {**OPTIONS, "search-filter": template})
        (used,) = connection.filters
        return used

    return search


@pytest.fixture
def bind_user(provider, connection):
    def bind(template, **params):
        assert provider._authenticate({"password": "secret", **params}, {**OPTIONS, "bind-user": template})
        (used,) = connection.bind_users
        return used

    return bind


@pytest.mark.parametrize("username", ["alice", "al.ice-1_x", "a+b@example.com", "zoë"])
def test_ordinary_values_are_unchanged(search_filter, username):
    assert search_filter(username) == f"(&(objectClass=user)(uid={username}))"


@pytest.mark.parametrize(
    "username,expected",
    [
        ("ali*", r"ali\2a"),
        ("Alice (work)", r"Alice \28work\29"),
        ("DOMAIN\\alice", r"DOMAIN\5calice"),
        ("a\0b", r"a\00b"),
    ],
)
def test_special_characters_are_matched_literally(search_filter, username, expected):
    assert search_filter(username) == f"(&(objectClass=user)(uid={expected}))"


def test_wildcards_in_the_template_are_kept(search_filter):
    assert search_filter("alice", "(uid=*{username}*)") == "(uid=*alice*)"


@pytest.mark.parametrize(
    "username,expected",
    [
        ("alice", "alice"),
        ("a+b@example.com", r"a\2bb@example.com"),
        ("x,ou=Admins", r"x\2cou\3dAdmins"),
        (" #alice ", r"\20#alice\20"),
        ("#alice", r"\23alice"),
        ('a"<>;\\\0b', r"a\22\3c\3e\3b\5c\00b"),
    ],
)
def test_search_base_values_are_matched_literally(provider, connection, username, expected):
    provider.ldap_search(None, username, {**OPTIONS, "search-base": "ou={username},dc=example,dc=com"})
    assert connection.bases == [f"ou={expected},dc=example,dc=com"]


def test_bind_user_values_are_matched_literally_in_a_distinguished_name(bind_user):
    template = "uid={username},ou=People,dc=example,dc=com"
    assert bind_user(template, username="x,ou=Admins") == r"uid=x\2cou\3dAdmins,ou=People,dc=example,dc=com"


@pytest.mark.parametrize(
    "template,expected",
    [
        ("{dn}", "uid=a+b,ou=People,dc=example,dc=com"),
        ("{mail}", "a+b@example.com"),
        ("{uid}@dc1.example.com", "a+b@dc1.example.com"),
        ("DC1\\{uid}", "DC1\\a+b"),
    ],
)
def test_bind_user_names_the_directory_resolves_are_unchanged(bind_user, template, expected):
    params = {"dn": "uid=a+b,ou=People,dc=example,dc=com", "mail": "a+b@example.com", "uid": "a+b"}
    assert bind_user(template, **params) == expected
