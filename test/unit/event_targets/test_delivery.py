"""Unit tests for delivering events to event targets."""

import io
import ipaddress
import json
from typing import Any

import pytest
import requests

from galaxy.event_targets.delivery import (
    deliver,
    Event,
    EventDeliveryError,
    standard_webhooks_signature,
)
from galaxy.event_targets.templates import (
    GitHubDispatchEventTargetConfiguration,
    HttpEventTargetConfiguration,
)
from galaxy.util.config_parsers import IpAllowedListEntryT

GITHUB = GitHubDispatchEventTargetConfiguration(
    type="github_dispatch", repository="galaxyproject/idc", token="github_pat_x", event_type="galaxy-done"
)
# example.org is not a private address, so the target passes the private address check.
WEBHOOK = HttpEventTargetConfiguration(type="http", url="https://example.org/hook", signing_secret="secret")
EVENT = Event(
    id="workflow-invocation-f2db41e1fa331b3e-completed",
    type="workflow_invocation.completed",
    data={"invocation_id": "f2db41e1fa331b3e", "invocation_state": "failed", "job_state_summary": {"error": 1}},
    payload={"request": "data-managers/x/1.yaml"},
)


def response(status: int, headers: dict[str, str] | None = None, text: str = "") -> requests.Response:
    rval = requests.Response()
    rval.status_code = status
    rval.headers.update(headers or {})
    rval.raw = io.BytesIO(text.encode())
    return rval


class FakeTarget:
    def __init__(self):
        self.outcomes: list[requests.Response | Exception] = []
        self.calls: list[dict[str, Any]] = []
        self.sleeps: list[float] = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeDns:
    """Resolves example.org without the network, to the addresses in ``addresses`` in turn."""

    def __init__(self):
        self.addresses = ["93.184.215.14"]

    def getaddrinfo(self, host, *args, **kwargs):
        if host == "localhost":
            address = "127.0.0.1"
        else:
            address = self.addresses.pop(0) if len(self.addresses) > 1 else self.addresses[0]
        return [(2, 1, 6, "", (address, 0))]


@pytest.fixture
def dns(monkeypatch):
    fake = FakeDns()
    monkeypatch.setattr("socket.getaddrinfo", fake.getaddrinfo)
    return fake


@pytest.fixture
def target(monkeypatch, dns):
    fake = FakeTarget()
    monkeypatch.setattr("galaxy.util.requests.post", fake.post)
    monkeypatch.setattr("galaxy.event_targets.delivery.sleep", fake.sleeps.append)
    monkeypatch.setattr("galaxy.event_targets.delivery.time", lambda: 1765280000)
    return fake


class TestGitHubDispatch:
    def test_sends_dispatch(self, target):
        target.outcomes = [response(204)]
        deliver(GITHUB, EVENT, [])
        [call] = target.calls
        assert call["url"] == "https://api.github.com/repos/galaxyproject/idc/dispatches"
        assert call["headers"]["Authorization"] == "Bearer github_pat_x"
        assert call["headers"]["Accept"] == "application/vnd.github+json"
        assert call["allow_redirects"] is False
        assert call["json"] == {
            "event_type": "galaxy-done",
            "client_payload": {
                "request": "data-managers/x/1.yaml",
                "galaxy": {"event": "workflow_invocation.completed", **EVENT.data},
            },
        }

    def test_galaxy_payload_is_not_overridden(self, target):
        target.outcomes = [response(204)]
        event = Event(id=EVENT.id, type=EVENT.type, data=EVENT.data, payload={"galaxy": "mine"})
        deliver(GITHUB, event, [])
        assert target.calls[0]["json"]["client_payload"]["galaxy"]["invocation_id"] == "f2db41e1fa331b3e"

    def test_invalid_repository_is_permanent(self, target):
        with pytest.raises(EventDeliveryError, match="<owner>/<repo>") as excinfo:
            deliver(GITHUB.model_copy(update={"repository": "https://evil.example/a/b"}), EVENT, [])
        assert excinfo.value.permanent
        assert target.calls == []

    def test_retries_transient_failures(self, target):
        target.outcomes = [
            requests.exceptions.ConnectionError("connection reset"),
            response(429, {"Retry-After": "7"}),
            response(204),
        ]
        deliver(GITHUB, EVENT, [])
        assert len(target.calls) == 3
        assert target.sleeps == [1, 7]

    def test_retries_secondary_rate_limit(self, target):
        target.outcomes = [response(403, {"Retry-After": "3"}, "secondary rate limit"), response(204)]
        deliver(GITHUB, EVENT, [])
        assert target.sleeps == [3]

    @pytest.mark.parametrize("status", [408, 502, 503])
    def test_gives_up_after_bounded_retries(self, target, status):
        target.outcomes = [response(status)] * 3
        with pytest.raises(EventDeliveryError, match="after 3 attempts") as excinfo:
            deliver(GITHUB, EVENT, [])
        assert not excinfo.value.permanent
        assert target.sleeps == [1, 2]

    def test_does_not_wait_out_long_rate_limits(self, target):
        target.outcomes = [response(429, {"Retry-After": "3600"})]
        with pytest.raises(EventDeliveryError, match="after 1 attempts") as excinfo:
            deliver(GITHUB, EVENT, [])
        assert not excinfo.value.permanent
        assert target.sleeps == []

    def test_token_is_not_reported(self, target):
        with pytest.raises(EventDeliveryError, match="GitHub token is not valid") as excinfo:
            deliver(GITHUB.model_copy(update={"token": "github_pat_secret\n"}), EVENT, [])
        assert excinfo.value.permanent
        assert "github_pat_secret" not in str(excinfo.value)
        assert target.calls == []

    def test_request_errors_are_reported_without_their_message(self, target):
        target.outcomes = [requests.exceptions.ConnectionError("https://api.github.com/?token=secret")] * 3
        with pytest.raises(EventDeliveryError, match="ConnectionError") as excinfo:
            deliver(GITHUB, EVENT, [])
        assert "secret" not in str(excinfo.value)

    @pytest.mark.parametrize("status", [301, 307, 401, 403, 404, 422])
    def test_redirects_and_client_errors_are_permanent(self, target, status):
        target.outcomes = [response(status, {"Location": "https://api.github.com/repositories/1/dispatches"})]
        with pytest.raises(EventDeliveryError, match=f"rejected, the target responded {status}") as excinfo:
            deliver(GITHUB, EVENT, [])
        assert excinfo.value.permanent
        assert len(target.calls) == 1


class TestHttp:
    def test_posts_signed_event(self, target):
        target.outcomes = [response(200)]
        deliver(WEBHOOK.model_copy(update={"headers": {"X-Api-Key": "k"}}), EVENT, [])
        [call] = target.calls
        assert call["url"] == "https://example.org/hook"
        assert call["allow_redirects"] is False
        body = call["data"]
        assert json.loads(body) == {
            "type": "workflow_invocation.completed",
            "timestamp": 1765280000,
            "data": EVENT.data,
            "payload": EVENT.payload,
        }
        headers = call["headers"]
        assert headers["X-Api-Key"] == "k"
        assert headers["Content-Type"] == "application/json"
        assert headers["webhook-id"] == EVENT.id
        assert headers["webhook-timestamp"] == "1765280000"
        assert headers["webhook-signature"] == standard_webhooks_signature("secret", EVENT.id, 1765280000, body)

    def test_unsigned_without_secret(self, target):
        target.outcomes = [response(204)]
        deliver(WEBHOOK.model_copy(update={"signing_secret": None}), EVENT, [])
        assert "webhook-signature" not in target.calls[0]["headers"]

    def test_errors_do_not_contain_the_url(self, target):
        url = "https://example.org/hooks/T000/B000/secret-path"
        target.outcomes = [response(404, text="no such hook")]
        with pytest.raises(EventDeliveryError, match="rejected, the target responded 404: no such hook") as excinfo:
            deliver(WEBHOOK.model_copy(update={"url": url}), EVENT, [])
        assert "secret-path" not in str(excinfo.value)

    def test_reads_only_the_start_of_an_error_response(self, target):
        target.outcomes = [response(400, text="x" * 10_000)]
        with pytest.raises(EventDeliveryError) as excinfo:
            deliver(WEBHOOK, EVENT, [])
        assert str(excinfo.value).endswith(": " + "x" * 500)
        assert target.calls[0]["stream"] is True

    @pytest.mark.parametrize(
        "update, message",
        [
            ({"url": "ftp://example.org/hook"}, "needs an http or https URL"),
            ({"headers": {"Authorization": "Bearer secret\n"}}, "header 'Authorization'"),
            ({"signing_secret": "whsec_not base64!"}, "not valid base64"),
        ],
    )
    def test_configuration_errors_are_permanent(self, target, update, message):
        with pytest.raises(EventDeliveryError, match=message) as excinfo:
            deliver(WEBHOOK.model_copy(update=update), EVENT, [])
        assert excinfo.value.permanent
        assert "secret" not in str(excinfo.value).replace("signing secret", "")
        assert target.calls == []

    def test_address_is_checked_before_every_attempt(self, target, dns):
        # The host resolves to a public address for the first attempt, then to Galaxy's own network.
        dns.addresses = ["93.184.215.14", "169.254.169.254"]
        target.outcomes = [response(429, {"Retry-After": "30"})]
        with pytest.raises(EventDeliveryError, match="own network") as excinfo:
            deliver(WEBHOOK, EVENT, [])
        assert excinfo.value.permanent
        assert len(target.calls) == 1

    def test_private_address_is_refused(self, target):
        with pytest.raises(EventDeliveryError, match="own network") as excinfo:
            deliver(WEBHOOK.model_copy(update={"url": "http://localhost:8080/hook"}), EVENT, [])
        assert excinfo.value.permanent
        assert target.calls == []

    def test_allowlisted_private_address_is_used(self, target):
        target.outcomes = [response(204)]
        allowlist: list[IpAllowedListEntryT] = [ipaddress.ip_address("127.0.0.1")]
        deliver(WEBHOOK.model_copy(update={"url": "http://localhost:8080/hook"}), EVENT, allowlist)
        assert target.calls[0]["url"] == "http://localhost:8080/hook"

    def test_redirect_is_permanent(self, target):
        target.outcomes = [response(302, {"Location": "http://169.254.169.254/"})]
        with pytest.raises(EventDeliveryError, match="rejected") as excinfo:
            deliver(WEBHOOK, EVENT, [])
        assert excinfo.value.permanent


def test_standard_webhooks_signature_matches_the_specification_example():
    # The test vector of the Standard Webhooks reference libraries.
    signature = standard_webhooks_signature(
        "whsec_MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw", "msg_p5jXN8AQM9LWM0D4loKWxJek", 1614265330, b'{"test": 2432232314}'
    )
    assert signature == "v1,g0hM9SsE+OTPJTGt/tmIKtSyZlE3uFJELVlNIOLJ1OE="
