"""Deliver events to the targets users configure."""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from time import (
    sleep,
    time,
)
from typing import Any
from urllib.parse import urlparse

from requests.utils import check_header_validity

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    MessageException,
)
from galaxy.files.uris import refuse_a_private_address
from galaxy.util import requests
from galaxy.util.config_parsers import IpAllowedListEntryT
from .templates import (
    EventTargetConfiguration,
    GitHubDispatchEventTargetConfiguration,
    HttpEventTargetConfiguration,
)

log = logging.getLogger(__name__)

# The host is fixed so a GitHub target cannot be pointed at arbitrary URLs.
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_PAYLOAD_KEY = "galaxy"
# GitHub accepts at most 10 top-level client_payload properties; one is Galaxy's.
MAX_GITHUB_PAYLOAD_PROPERTIES = 9
GITHUB_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
GITHUB_REPOSITORY_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MAX_EVENT_TYPE_LENGTH = 100
STANDARD_WEBHOOKS_SECRET_PREFIX = "whsec_"
# At most about 3 minutes in all; the task that delivers the event retries it later with longer delays.
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY = 30
REQUEST_TIMEOUT = (10, 30)
# How much of an error response is reported to the target's owner; the rest is not read.
MAX_RESPONSE_EXCERPT = 500


class EventDeliveryError(Exception):
    """The event was not delivered.

    The message is stored with the invocation, which may be shared, so it never contains the target's URL,
    headers or secrets. Permanent errors cannot be fixed by sending the event again.
    """

    def __init__(self, message: str, *, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


@dataclass
class Event:
    # Identifies the event, the same for every attempt to deliver it.
    id: str
    # What happened, e.g. workflow_invocation.completed.
    type: str
    # What Galaxy reports about it.
    data: dict[str, Any]
    # Values the user asked to send along.
    payload: dict[str, Any]


def deliver(configuration: EventTargetConfiguration, event: Event, ip_allowlist: list[IpAllowedListEntryT]) -> None:
    """Send ``event`` to the target, retrying briefly on errors that may go away.

    Raises:
        EventDeliveryError: If the event was not delivered.
    """
    if isinstance(configuration, HttpEventTargetConfiguration):
        _deliver_http(configuration, event, ip_allowlist)
    else:
        _deliver_github_dispatch(configuration, event)


def validate_target(configuration: EventTargetConfiguration, ip_allowlist: list[IpAllowedListEntryT]) -> None:
    """Check that events can be sent with ``configuration``, without sending one.

    Raises:
        MessageException: If the configuration is not usable, with a message for the target's owner.
    """
    try:
        if isinstance(configuration, HttpEventTargetConfiguration):
            _validate_http_target(configuration)
            _check_address(configuration.url, ip_allowlist)
        else:
            _validate_github_target(configuration)
    except (EventDeliveryError, _AddressNotResolved) as e:
        raise MessageException(str(e)) from e


def validate_github_repository(repository: str) -> None:
    owner, separator, name = repository.partition("/")
    if not (
        separator
        and GITHUB_OWNER_RE.fullmatch(owner)
        and GITHUB_REPOSITORY_NAME_RE.fullmatch(name)
        and name not in (".", "..")
    ):
        raise ValueError(f"GitHub repository must be in the form '<owner>/<repo>', not '{repository}'")


def http_body(event: Event, timestamp: int) -> dict[str, Any]:
    return {"type": event.type, "timestamp": timestamp, "data": event.data, "payload": event.payload}


def standard_webhooks_signature(secret: str, message_id: str, timestamp: int, body: bytes) -> str:
    """The webhook-signature header of https://www.standardwebhooks.com/ for ``body``."""
    key = _signing_key(secret)
    signed = f"{message_id}.{timestamp}.".encode() + body
    return "v1," + base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()


def _signing_key(secret: str) -> bytes:
    if not secret.startswith(STANDARD_WEBHOOKS_SECRET_PREFIX):
        return secret.encode()
    try:
        return base64.b64decode(secret[len(STANDARD_WEBHOOKS_SECRET_PREFIX) :], validate=True)
    except binascii.Error as e:
        raise EventDeliveryError(
            f"The signing secret starts with {STANDARD_WEBHOOKS_SECRET_PREFIX} but is not valid base64", permanent=True
        ) from e


def _validate_http_target(configuration: HttpEventTargetConfiguration) -> None:
    """Raise a permanent EventDeliveryError for problems sending the event again cannot fix."""
    parsed = urlparse(configuration.url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise EventDeliveryError("The event target needs an http or https URL", permanent=True)
    for name, value in (configuration.headers or {}).items():
        try:
            check_header_validity((name, value))
        except requests.exceptions.InvalidHeader as e:
            # The exception's message would contain the value, which may be a secret.
            raise EventDeliveryError(
                f"The event target's header {name!r} has a name or value that is not valid, e.g. a line break",
                permanent=True,
            ) from e
    if configuration.signing_secret:
        _signing_key(configuration.signing_secret)


def _validate_github_target(configuration: GitHubDispatchEventTargetConfiguration) -> None:
    """Raise a permanent EventDeliveryError for problems sending the event again cannot fix."""
    try:
        validate_github_repository(configuration.repository)
    except ValueError as e:
        raise EventDeliveryError(str(e), permanent=True) from e
    if not configuration.event_type.strip() or len(configuration.event_type) > MAX_EVENT_TYPE_LENGTH:
        raise EventDeliveryError(
            f"GitHub event types must be nonempty and at most {MAX_EVENT_TYPE_LENGTH} characters long", permanent=True
        )
    try:
        check_header_validity(("Authorization", f"Bearer {configuration.token}"))
    except requests.exceptions.InvalidHeader as e:
        raise EventDeliveryError("The GitHub token is not valid, e.g. it contains a line break", permanent=True) from e


class _AddressNotResolved(Exception):
    pass


def _check_address(url: str, ip_allowlist: list[IpAllowedListEntryT]) -> None:
    """Refuse URLs on Galaxy's own network.

    Raises:
        EventDeliveryError: If the URL's host is a private address that is not allowed.
        _AddressNotResolved: If the host could not be resolved, which may change.
    """
    try:
        refuse_a_private_address(url, ip_allowlist, "the event target", "https://example.org/webhook")
    except ConfigDoesNotAllowException as e:
        raise EventDeliveryError(
            "The event target's address is on Galaxy's own network, which Galaxy does not send events to",
            permanent=True,
        ) from e
    except MessageException as e:
        raise _AddressNotResolved("the event target's host could not be resolved") from e


def _deliver_http(
    configuration: HttpEventTargetConfiguration, event: Event, ip_allowlist: list[IpAllowedListEntryT]
) -> None:
    _validate_http_target(configuration)
    url = configuration.url

    def request() -> requests.Response:
        # Checked before every attempt, so the host cannot resolve to a private address for a retry
        # after it passed the check for the first attempt.
        _check_address(url, ip_allowlist)
        timestamp = int(time())
        body = json.dumps(http_body(event, timestamp)).encode()
        headers = {**(configuration.headers or {}), "Content-Type": "application/json"}
        if configuration.signing_secret:
            headers["webhook-id"] = event.id
            headers["webhook-timestamp"] = str(timestamp)
            headers["webhook-signature"] = standard_webhooks_signature(
                configuration.signing_secret, event.id, timestamp, body
            )
        # A redirect could lead to an address on Galaxy's own network; report it instead of following it.
        return requests.post(
            url, data=body, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=False, stream=True
        )

    _send(request, f"Sending event {event.id}")


def _deliver_github_dispatch(configuration: GitHubDispatchEventTargetConfiguration, event: Event) -> None:
    _validate_github_target(configuration)
    repository = configuration.repository
    user_payload = {key: value for key, value in event.payload.items() if key != GITHUB_PAYLOAD_KEY}
    if len(user_payload) > MAX_GITHUB_PAYLOAD_PROPERTIES:
        raise EventDeliveryError(
            f"GitHub accepts at most {MAX_GITHUB_PAYLOAD_PROPERTIES} payload values besides Galaxy's", permanent=True
        )
    payload = {
        "event_type": configuration.event_type,
        "client_payload": {**user_payload, GITHUB_PAYLOAD_KEY: {"event": event.type, **event.data}},
    }
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {configuration.token}",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }
    url = f"{GITHUB_API_URL}/repos/{repository}/dispatches"

    def request() -> requests.Response:
        # Redirects, e.g. for a renamed repository, would resend the POST as a GET; report them instead.
        return requests.post(
            url, json=payload, headers=headers, timeout=REQUEST_TIMEOUT, allow_redirects=False, stream=True
        )

    _send(request, f"Sending event {event.id} to GitHub repository {repository}")


def _send(request: Callable[[], requests.Response], what: str) -> None:
    """Send ``request``, retrying briefly. ``what`` names the request in messages and must not contain secrets."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        backoff = 2 ** (attempt - 1)
        try:
            response = request()
        except _AddressNotResolved as e:
            problem = str(e)
            delay: float = backoff
        except requests.exceptions.RequestException as e:
            # Not the exception's message: it can contain the URL and header values.
            problem = f"the request failed ({type(e).__name__})"
            delay = backoff
        else:
            with response:
                if 200 <= response.status_code < 300:
                    log.info("%s succeeded", what)
                    return
                problem = f"the target responded {response.status_code}: {_excerpt(response)}"
                retry_delay = _retry_delay(response, backoff)
            if retry_delay is None:
                raise EventDeliveryError(f"{what}: rejected, {problem}", permanent=True)
            delay = retry_delay
        if attempt == MAX_ATTEMPTS or delay > MAX_RETRY_DELAY:
            break
        log.warning(
            "%s failed (attempt %d of %d), retrying in %s seconds: %s", what, attempt, MAX_ATTEMPTS, delay, problem
        )
        sleep(delay)
    raise EventDeliveryError(f"{what}: failed after {attempt} attempts, {problem}")


def _excerpt(response: requests.Response) -> str:
    """The start of the response's body, without reading the rest of a body that may never end."""
    try:
        chunk = next(response.iter_content(MAX_RESPONSE_EXCERPT), b"")
    except requests.exceptions.RequestException:
        return ""
    return chunk.decode("utf-8", "replace") if isinstance(chunk, bytes) else str(chunk)


def _retry_delay(response: requests.Response, default: float) -> float | None:
    """Seconds to wait before retrying the response's request, or None if retrying cannot succeed."""
    status = response.status_code
    headers = response.headers
    rate_limited = status == 429 or (
        status == 403 and ("retry-after" in headers or headers.get("x-ratelimit-remaining") == "0")
    )
    if not rate_limited:
        # Redirects and other client errors will not change on their own.
        return default if status >= 500 or status == 408 else None
    if retry_after := headers.get("retry-after"):
        try:
            return max(float(retry_after), default)
        except ValueError:
            return default
    if reset := headers.get("x-ratelimit-reset"):
        try:
            return max(float(reset) - time(), default)
        except ValueError:
            return default
    return default
