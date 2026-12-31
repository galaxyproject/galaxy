import ipaddress
import ssl
import urllib.error
import urllib.request

import pytest
import requests
import responses
from responses import matchers
from urllib3.exceptions import ProtocolError

from galaxy.exceptions import (
    AdminRequiredException,
    AuthenticationRequired,
    ConfigDoesNotAllowException,
    MessageException,
    ObjectNotFound,
    RequestParameterInvalidException,
)
from galaxy.files.uris import (
    get_checking_every_redirect,
    open_checking_every_redirect,
    refuse_a_private_address,
    resolve_allowed_addresses,
    validate_non_local,
    validate_uri_access,
    ValidatingHTTPHandler,
    ValidatingHTTPSHandler,
    ValidatingRedirectHandler,
    ValidatingSession,
)
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    TLS_HOSTNAME,
)

LOOPBACK = ipaddress.ip_address("127.0.0.1")
LOOPBACK_NET = ipaddress.ip_network("127.0.0.0/24")
TEN_NET = ipaddress.ip_network("10.0.0.0/8")
SHARED_NET = ipaddress.ip_network("100.64.0.0/10")


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url",
    [
        "http://example.org",
        "https://example.org/path?q=1",
        "http://example.org:8080/x",
        "https://user:pw@example.org/",
        "http://user@example.org:8443/",
        "http://Example.ORG/",
        "https://bücher.example/",
        "https://xn--bcher-kva.example/",
        "https://BÜCHER.example:8443/",
        "http://example.org./",
    ],
)
def test_validate_non_local_public_host_passes(url):
    assert validate_non_local(url, []) == url


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "https://127.0.0.1/",
        "http://10.1.2.3/",
        "http://127.0.0.1:8080/x",
        "http://user:pw@127.0.0.1/",
        "http://user@127.0.0.1:8080/",
        "http://example.org@127.0.0.1/",
        " http://127.0.0.1/",
        "HTTP://127.0.0.1/",
        "HtTpS://127.0.0.1/",
        "http://100.64.0.1/",
        "http://100.127.255.254:8080/x",
    ],
)
def test_validate_non_local_private_address_rejected(url):
    with pytest.raises(ConfigDoesNotAllowException):
        validate_non_local(url, [])


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url, allowlist",
    [
        ("http://127.0.0.1/", [LOOPBACK]),
        ("http://127.0.0.1/", [LOOPBACK_NET]),
        ("http://127.0.0.1:8080/", [LOOPBACK]),
        ("http://user:pw@127.0.0.1/", [LOOPBACK_NET]),
        ("http://10.1.2.3/", [TEN_NET]),
        ("http://10.1.2.3/", [LOOPBACK, TEN_NET]),
        ("http://100.64.0.1/", [SHARED_NET]),
    ],
)
def test_validate_non_local_allowlisted_private_address_passes(url, allowlist):
    assert validate_non_local(url, allowlist) == url


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url, allowlist",
    [
        ("http://10.1.2.3/", [LOOPBACK, LOOPBACK_NET]),
        ("http://127.0.0.1/", [TEN_NET]),
        ("http://100.64.0.1/", [TEN_NET]),
    ],
)
def test_validate_non_local_private_address_outside_allowlist_rejected(url, allowlist):
    with pytest.raises(ConfigDoesNotAllowException):
        validate_non_local(url, allowlist)


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url",
    [
        # Bracketed IPv6 literals do not verify.
        "http://[::1]/",
        "http://[::1]:8080/",
        "http://example.org:abc/",
        "http://[::1/",
        # urlparse reads example.org as the host here, requests connects to 127.0.0.1.
        "https://127.0.0.1\\@example.org/",
        "http://127.0.0.1:80\\@example.org/",
        "http://exa\nmple.org/",
        # DNS lookup (IDNA 2003) reads strasse.example, requests (IDNA 2008) xn--strae-oqa.example.
        "https://straße.example/",
        # requests decodes unreserved percent-escapes in hosts, DNS lookup does not.
        "http://ex%61mple.org/",
        # urllib decodes every percent-escape in hosts, requests keeps reserved ones.
        "http://ex%40mple.org/",
        "http://127.0.0.1%3A8080/",
    ],
)
def test_validate_non_local_unverifiable(url):
    with pytest.raises(RequestParameterInvalidException):
        validate_non_local(url, [])


@pytest.mark.parametrize(
    "uri",
    [
        "ftp://127.0.0.1/x",
        "file:///etc/hosts",
        "not a url",
        "",
        "127.0.0.1",
        "http",
        " HTTPS",
    ],
)
def test_validate_non_local_non_http_returned_unchanged(uri):
    assert validate_non_local(uri, []) == uri


@pytest.mark.usefixtures("fake_public_dns")
def test_redirect_handler_refuses_unchecked_scheme():
    handler = ValidatingRedirectHandler([])
    request = urllib.request.Request("https://example.org/a")
    with pytest.raises(RequestParameterInvalidException):
        handler.redirect_request(request, None, 302, "Found", {}, "ftp://example.org/README")


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url, redirect_url, keeps_credentials",
    [
        ("https://example.org/a", "https://example.org/b", True),
        ("https://example.org/a", "https://EXAMPLE.org:443/b", True),
        ("http://example.org/a", "https://example.org/b", True),
        ("http://example.org:80/a", "https://example.org:443/b", True),
        ("https://example.org/a", "https://storage.example.org/b", False),
        ("https://example.org/a", "https://example.org.other.example/b", False),
        ("https://example.org/a", "http://example.org/b", False),
        ("https://example.org/a", "https://example.org:8443/b", False),
        ("http://example.org:8080/a", "https://example.org:8443/b", False),
        ("http://example.org/a", "ftp://example.org/b", False),
    ],
)
def test_redirect_handler_keeps_credential_headers_on_same_origin_only(url, redirect_url, keeps_credentials):
    handler = ValidatingRedirectHandler([], schemes=("http", "https", "ftp"))
    credentials = {"Authorization": "Bearer token", "Cookie": "session=1", "Proxy-Authorization": "Basic cHJveHk="}
    request = urllib.request.Request(url, headers={**credentials, "X-Other": "kept"})
    redirected = handler.redirect_request(request, None, 302, "Found", {}, redirect_url)
    assert redirected.get_header("X-other") == "kept"
    sent = {name: redirected.get_header(name.capitalize()) for name in credentials}
    assert sent == (credentials if keeps_credentials else dict.fromkeys(credentials))


@pytest.mark.usefixtures("fake_public_dns")
@pytest.mark.parametrize(
    "url, expected",
    [
        ("  http://example.org/a", "http://example.org/a"),
        ("\thttp://example.org/a", "http://example.org/a"),
        ("http://example.org/a ", "http://example.org/a"),
        ("http://example.org/a\n", "http://example.org/a"),
        ("http://example.org\r\n", "http://example.org"),
    ],
)
def test_validate_non_local_whitespace(url, expected):
    assert validate_non_local(url, []) == expected


@pytest.mark.usefixtures("fake_public_dns")
def test_validate_local_ip_access():
    assert validates_as_non_local("http://google.com", [])
    assert not validates_as_non_local("http://127.0.0.1/secrets.txt", [])
    assert validates_as_non_local("http://127.0.0.1/secrets.txt", [ipaddress.ip_address("127.0.0.1")])
    assert validates_as_non_local("http://127.0.0.1/secrets.txt", [ipaddress.ip_network("127.0.0.0/24")])
    assert not validates_as_non_local("http://127.0.0.1/secrets.txt", [ipaddress.ip_network("127.0.0.0/32")])
    assert validates_as_non_local(
        "http://127.0.0.1/secrets.txt", [ipaddress.ip_network("127.0.0.0/32"), ipaddress.ip_network("127.0.0.1/32")]
    )


@pytest.mark.usefixtures("fake_public_dns")
def test_validate():
    # Check the non local ip address checks from above...
    assert validates("http://google.com", False, [])
    assert not validates("http://127.0.0.1/secrets.txt", False, [])
    assert validates("http://127.0.0.1/secrets.txt", False, [ipaddress.ip_address("127.0.0.1")])
    assert validates("http://127.0.0.1/secrets.txt", False, [ipaddress.ip_network("127.0.0.0/24")])
    assert not validates("http://127.0.0.1/secrets.txt", False, [ipaddress.ip_network("127.0.0.0/32")])
    assert validates(
        "http://127.0.0.1/secrets.txt",
        False,
        [ipaddress.ip_network("127.0.0.0/32"), ipaddress.ip_network("127.0.0.1/32")],
    )

    # check that only admins can acess files...
    assert not validates("file://foo/bar", False, [])
    assert validates("file://foo/bar", True, [])


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://.../SRR1957099.fastq.gz",
        "https://./foo",
        "https://..example.com/x",
        "https:///foo",
        "http:// /foo",
    ],
)
def test_validate_non_local_rejects_malformed_host(bad_url):
    with pytest.raises(RequestParameterInvalidException):
        validate_non_local(bad_url, [])


@pytest.mark.parametrize(
    "bad_url,shown_url",
    [
        ("https://user:secret@..example.com/x", "https://..example.com/x"),
        ("https://user:secret@example.org:notaport/x", "https://example.org:notaport/x"),
    ],
)
def test_validate_non_local_error_hides_userinfo(bad_url, shown_url):
    with pytest.raises(RequestParameterInvalidException) as exc_info:
        validate_non_local(bad_url, [])
    message = str(exc_info.value)
    assert "secret" not in message
    assert f"'{shown_url}'" in message


@pytest.mark.usefixtures("fake_public_dns")
def test_validate_non_local_strips_surrounding_whitespace():
    # Leading whitespace was already tolerated; trailing whitespace used to
    # slip through to getaddrinfo and raise an opaque error.
    assert validates_as_non_local("  http://google.com/x  ", [])
    assert validates_as_non_local("\thttp://google.com/x\n", [])


@pytest.mark.usefixtures("fake_public_dns")
def test_refuse_a_private_address_parses_the_url_as_requests_does():
    refuse_a_private_address("https://google.com/api", [], "Repo", "https://example.org/api")
    refuse_a_private_address("http://[::1]:8080/api", [ipaddress.ip_address("::1")], "Repo", "https://example.org/api")
    for private in ("HTTP://127.0.0.1/api", "http://[::1]:8080/api", " http://169.254.169.254/latest"):
        with pytest.raises(ConfigDoesNotAllowException, match="Repo points to .* fetch_url_allowlist"):
            refuse_a_private_address(private, [], "Repo", "https://example.org/api")
    for malformed in ("ftp://google.com/api", "google.com/api", "http:///api"):
        with pytest.raises(MessageException, match="Repo needs an http or https URL like https://example.org/api"):
            refuse_a_private_address(malformed, [], "Repo", "https://example.org/api")


@responses.activate
def test_get_checking_every_redirect_checks_each_hop_before_requesting_it():
    responses.get("http://a.test/start", status=302, headers={"Location": "http://b.test/next"})
    responses.get("http://b.test/next", status=302, headers={"Location": "/end"})
    responses.get("http://b.test/end", body=b"done")
    checked: list[str] = []

    def headers_for(url):
        return {"X-Origin": url.split("/")[2]}

    with get_checking_every_redirect("http://a.test/start", checked.append, headers_for) as response:
        assert response.content == b"done"
    assert checked == ["http://a.test/start", "http://b.test/next", "http://b.test/end"]
    assert [call.request.headers["X-Origin"] for call in responses.calls] == ["a.test", "b.test", "b.test"]

    def refuse_b(url):
        if "b.test" in url:
            raise ConfigDoesNotAllowException()

    with pytest.raises(ConfigDoesNotAllowException):
        with get_checking_every_redirect("http://a.test/start", refuse_b, headers_for):
            pass
    assert len(responses.calls) == 4
    with pytest.raises(requests.exceptions.TooManyRedirects):
        with get_checking_every_redirect("http://a.test/start", checked.append, headers_for, max_redirects=1):
            pass


@pytest.mark.parametrize(
    "status, error",
    [
        (422, RequestParameterInvalidException),
        (404, ObjectNotFound),
        (403, AuthenticationRequired),
        (500, MessageException),
    ],
)
@responses.activate
def test_open_checking_every_redirect_names_the_service_in_errors(status, error):
    responses.get("http://a.test/x", status=status)
    with pytest.raises(error, match="Repo"):
        with open_checking_every_redirect("http://a.test/x", "Repo", lambda url: None, lambda url: {}):
            pass


@responses.activate
def test_open_checking_every_redirect_reports_a_dropped_connection():
    responses.get("http://a.test/x", body=ProtocolError("Connection broken"))
    with pytest.raises(MessageException, match="Could not get http://a.test/x from Repo"):
        with open_checking_every_redirect("http://a.test/x", "Repo", lambda url: None, lambda url: {}):
            pass


@responses.activate
def test_open_checking_every_redirect_posts_a_body_and_never_sends_it_on():
    responses.post("http://a.test/search", json=[1], match=[matchers.json_params_matcher({"q": "x"})])
    with open_checking_every_redirect(
        "http://a.test/search",
        "Repo",
        lambda url: None,
        lambda url: {},
        max_redirects=0,
        method="POST",
        json={"q": "x"},
    ) as response:
        assert response.json() == [1]
    responses.post("http://a.test/moved", status=307, headers={"Location": "http://b.test/search"})
    with pytest.raises(MessageException, match="redirected to http://b.test/search, which it does not follow"):
        with open_checking_every_redirect(
            "http://a.test/moved", "Repo", lambda url: None, lambda url: {}, max_redirects=0, method="POST", json={}
        ):
            pass
    assert [call.request.url for call in responses.calls][-1] == "http://a.test/moved"
    with pytest.raises(ValueError):
        with get_checking_every_redirect("http://a.test/x", lambda url: None, lambda url: {}, json={}):
            pass


@pytest.mark.parametrize("uri", ["FILE:///x", " File://foo/bar"])
def test_validate_uri_access_file_requires_admin(uri):
    with pytest.raises(AdminRequiredException):
        validate_uri_access(uri, False, [])
    validate_uri_access(uri, True, [])


def test_validating_session_connects_only_to_checked_address(fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with ValidatingSession([]) as session:
        with pytest.raises(ConfigDoesNotAllowException):
            session.get(local_http_server.url("changing.example"), timeout=5)
    assert not local_http_server.requests


@pytest.mark.parametrize("address", ["100.64.0.1", "::ffff:100.64.0.1", "::ffff:10.1.2.3"])
def test_resolve_allowed_addresses_refuses_host_with_a_local_address(address: str, fake_dns: FakeDns):
    fake_dns.set("local.example", [address])
    with pytest.raises(ConfigDoesNotAllowException):
        resolve_allowed_addresses("local.example", 80, [])


def test_validating_session_refuses_host_with_a_private_address_among_others(
    fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("several.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS, PUBLIC_ADDRESS])
    with ValidatingSession([]) as session:
        with pytest.raises(ConfigDoesNotAllowException):
            session.get(local_http_server.url("several.example"), timeout=5)
    assert not local_http_server.requests


def test_validating_session_reaches_allowlisted_address_by_hostname(fake_dns: FakeDns, local_http_server: LocalServer):
    # A third lookup would name an address without a server: the connection uses the checked one.
    fake_dns.set("internal.example", [LOCAL_ADDRESS], [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with ValidatingSession([LOOPBACK]) as session:
        response = session.get(local_http_server.url("internal.example"), timeout=5)
    assert response.content == LocalServer.BODY
    assert [request.host for request in local_http_server.requests] == [f"internal.example:{local_http_server.port}"]


def test_validating_session_tries_every_address_of_a_host(fake_dns: FakeDns, local_http_server: LocalServer):
    # Nothing listens on the first address.
    fake_dns.set("internal.example", ["::1", LOCAL_ADDRESS])
    with ValidatingSession([LOOPBACK_NET, ipaddress.ip_address("::1")]) as session:
        response = session.get(local_http_server.url("internal.example"), timeout=5)
    assert response.content == LocalServer.BODY


def test_validating_session_leaves_lookup_to_outbound_proxy(fake_dns: FakeDns, local_http_server: LocalServer):
    # The local server stands in for a proxy on a private address, which is not checked against the allowlist.
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    with ValidatingSession([]) as session:
        session.proxies = {"http": local_http_server.url(path="")}
        response = session.get("http://public.example/data", timeout=5)
    assert response.content == LocalServer.BODY
    assert [request.path for request in local_http_server.requests] == ["http://public.example/data"]


def test_validating_session_verifies_certificate_for_hostname(fake_dns: FakeDns, local_https_server: LocalServer):
    fake_dns.set(TLS_HOSTNAME, [LOCAL_ADDRESS])
    fake_dns.set("other.example", [LOCAL_ADDRESS])
    with ValidatingSession([LOOPBACK]) as session:
        response = session.get(local_https_server.url(TLS_HOSTNAME), verify=local_https_server.ca_path, timeout=5)
        assert response.content == LocalServer.BODY
        with pytest.raises(requests.exceptions.SSLError):
            session.get(local_https_server.url("other.example"), verify=local_https_server.ca_path, timeout=5)
    assert local_https_server.server_names == [TLS_HOSTNAME, "other.example"]
    assert len(local_https_server.requests) == 1


def _validating_opener(ip_allowlist, *handlers) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(ValidatingHTTPHandler(ip_allowlist), *handlers)


def test_validating_handler_connects_only_to_checked_address(fake_dns: FakeDns, local_http_server: LocalServer):
    # The handler makes one lookup, for the connection; a second one would name a public address.
    fake_dns.set("changing.example", [LOCAL_ADDRESS], [PUBLIC_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        _validating_opener([]).open(local_http_server.url("changing.example"), timeout=5)
    assert not local_http_server.requests


def test_validating_handler_refuses_host_with_a_private_address_among_others(
    fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("several.example", [PUBLIC_ADDRESS, LOCAL_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        _validating_opener([]).open(local_http_server.url("several.example"), timeout=5)
    assert not local_http_server.requests


def test_validating_handler_tries_every_address_of_a_host(fake_dns: FakeDns, local_http_server: LocalServer):
    # Nothing listens on the first address.
    fake_dns.set("internal.example", ["::1", LOCAL_ADDRESS])
    opener = _validating_opener([LOOPBACK_NET, ipaddress.ip_address("::1")])
    with opener.open(local_http_server.url("internal.example"), timeout=5) as response:
        assert response.read() == LocalServer.BODY
    assert [request.host for request in local_http_server.requests] == [f"internal.example:{local_http_server.port}"]


def test_validating_handler_leaves_lookup_to_outbound_proxy(fake_dns: FakeDns, local_http_server: LocalServer):
    # The local server stands in for a proxy on a private address, which is not checked against the allowlist.
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    opener = _validating_opener([], urllib.request.ProxyHandler({"http": local_http_server.url(path="")}))
    with opener.open("http://public.example/data", timeout=5) as response:
        assert response.read() == LocalServer.BODY
    assert [request.path for request in local_http_server.requests] == ["http://public.example/data"]


def test_validating_handler_verifies_certificate_for_hostname(fake_dns: FakeDns, local_https_server: LocalServer):
    fake_dns.set(TLS_HOSTNAME, [LOCAL_ADDRESS])
    fake_dns.set("other.example", [LOCAL_ADDRESS])
    context = ssl.create_default_context(cafile=local_https_server.ca_path)
    opener = urllib.request.build_opener(ValidatingHTTPSHandler([LOOPBACK], context=context))
    with opener.open(local_https_server.url(TLS_HOSTNAME), timeout=5) as response:
        assert response.read() == LocalServer.BODY
    # The server is the same, but its certificate is not valid for this host.
    with pytest.raises(urllib.error.URLError, match="CERTIFICATE_VERIFY_FAILED"):
        opener.open(local_https_server.url("other.example"), timeout=5)
    assert local_https_server.server_names == [TLS_HOSTNAME, "other.example"]
    assert len(local_https_server.requests) == 1


def validates_as_non_local(uri: str, allow_list):
    try:
        validate_non_local(uri, allow_list)
    except ConfigDoesNotAllowException:
        return False
    return True


def validates(uri: str, is_admin, allow_list):
    try:
        validate_uri_access(uri, is_admin, allow_list)
    except (ConfigDoesNotAllowException, AdminRequiredException):
        return False
    return True
