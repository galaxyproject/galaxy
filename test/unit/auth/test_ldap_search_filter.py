from types import SimpleNamespace

import pytest

from galaxy.auth.providers import ldap_ad


class SearchRecorder:
    """Connection for either LDAP client library that keeps the filter it was asked to search with."""

    response: list = []

    def __init__(self):
        self.filters = []

    def simple_bind_s(self, *args):
        pass

    def start_tls(self):
        pass

    def unbind(self):
        pass

    def search_ext_s(self, base, scope, search_filter, attributes, **kwargs):
        self.filters.append(search_filter)
        return []

    def search(self, search_filter, **kwargs):
        self.filters.append(search_filter)


@pytest.fixture(params=["ldap", "ldap3"])
def search_filter(request, monkeypatch):
    connection = SearchRecorder()
    if request.param == "ldap":
        library = SimpleNamespace(
            OPT_REFERRALS=0,
            SCOPE_SUBTREE=2,
            set_option=lambda *args: None,
            initialize=lambda server: connection,
        )
        provider = ldap_ad.LDAP()
    else:
        library = SimpleNamespace(SUBTREE="SUBTREE", Connection=lambda server, **kwargs: connection)
        provider = ldap_ad.LDAP3()
        monkeypatch.setattr(provider, "get_server", lambda options, params: None)
        provider.server, provider.auto_bind, provider.ldap_tls = None, True, True
    monkeypatch.setattr(ldap_ad, request.param, library)

    def search(username, template="(&(objectClass=user)(uid={username}))"):
        options = {
            "server": "ldap://localhost",
            "login-use-username": "True",
            "search-fields": "uid,mail",
            "search-base": "dc=example,dc=com",
            "search-filter": template,
        }
        provider.ldap_search(None, username, options)
        (used,) = connection.filters
        return used

    return search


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
