"""Per-user governance of the inference Galaxy provides to browser plugins and AI agents."""

import logging
import math
import time
from typing import Any

from limits import parse_many
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter

from galaxy.config import GalaxyAppConfiguration
from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
    TooManyRequestsException,
)
from galaxy.model import User

log = logging.getLogger(__name__)

PLUGIN = "plugin"
AGENT = "agent"
ROUTER = "router"
DEFAULT_RATE_LIMITS = {PLUGIN: "30/minute"}


class InferenceDisabledException(InsufficientPermissionsException):
    """Raised when the configuration turns inference off for a plugin or agent."""


class InferenceGovernance:
    """Admits inference requests per user according to the ``inference_services`` configuration.

    Rate limits are counted in the memory of each web worker process.
    """

    def __init__(self, config: GalaxyAppConfiguration):
        self.config = config
        self.rate_limiter = FixedWindowRateLimiter(MemoryStorage())
        self._validate()

    def service_config(self, service: str, key: str, default: Any = None) -> Any:
        """Returns a service's setting from its own block, else the default block, else ``default``."""
        inference_services = getattr(self.config, "inference_services", None)
        if isinstance(inference_services, dict):
            for name in (service, "default"):
                block = inference_services.get(name)
                if isinstance(block, dict) and key in block:
                    return block[key]
        return default

    def check(self, user: User, kind: str, service: str) -> None:
        """Raises a 403 or 429 when the user may not send an inference request to the service now."""
        is_router = kind == AGENT and service == ROUTER
        if not is_router and not self.service_config(service, "enabled", True):
            raise InferenceDisabledException(f"Inference is disabled for {service}.")
        rate_limit = self.service_config(service, "rate_limit", DEFAULT_RATE_LIMITS.get(kind))
        if rate_limit:
            identifiers = (kind, service, str(user.id))
            for item in parse_many(rate_limit):
                if not self.rate_limiter.hit(item, *identifiers):
                    reset_time, _remaining = self.rate_limiter.get_window_stats(item, *identifiers)
                    error = TooManyRequestsException(f"Rate limit exceeded for {service}: {rate_limit}")
                    error.retry_after = max(1, math.ceil(reset_time - time.time()))
                    raise error

    def _validate(self) -> None:
        inference_services = getattr(self.config, "inference_services", None)
        if isinstance(inference_services, dict):
            for name, block in inference_services.items():
                if isinstance(block, dict):
                    if rate_limit := block.get("rate_limit"):
                        try:
                            parse_many(rate_limit)
                        except ValueError as e:
                            raise ConfigurationError(
                                f"Invalid value for inference_services.{name}.rate_limit ({rate_limit!r}): {e}"
                            ) from e
