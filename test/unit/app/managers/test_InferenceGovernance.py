from typing import (
    cast,
    TYPE_CHECKING,
)

import pytest

from galaxy.exceptions import (
    ConfigurationError,
    InsufficientPermissionsException,
    TooManyRequestsException,
)
from galaxy.managers.inference import (
    AGENT,
    InferenceGovernance,
    PLUGIN,
)
from galaxy.util.bunch import Bunch

if TYPE_CHECKING:
    from galaxy.config import GalaxyAppConfiguration


def _user(user_id=1):
    return Bunch(id=user_id)


def _governance(inference_services=None):
    return InferenceGovernance(cast("GalaxyAppConfiguration", Bunch(inference_services=inference_services)))


def test_service_config_cascade():
    governance = _governance({"default": {"rate_limit": "5/minute", "x": 1}, "olit": {"rate_limit": "9/minute"}})
    assert governance.service_config("olit", "rate_limit") == "9/minute"
    assert governance.service_config("jupyterlite", "rate_limit") == "5/minute"
    assert governance.service_config("olit", "x") == 1
    assert governance.service_config("olit", "missing", "fallback") == "fallback"
    assert _governance(None).service_config("olit", "rate_limit", "fallback") == "fallback"


def test_rate_limit_counted_per_user_and_service():
    governance = _governance({"default": {"rate_limit": "1/minute"}})
    governance.check(_user(1), PLUGIN, "olit")
    governance.check(_user(2), PLUGIN, "olit")
    governance.check(_user(1), PLUGIN, "jupyterlite")
    governance.check(_user(1), AGENT, "olit")
    with pytest.raises(TooManyRequestsException) as exc_info:
        governance.check(_user(1), PLUGIN, "olit")
    assert 1 <= (exc_info.value.retry_after or 0) <= 60


def test_default_rate_limits():
    governance = _governance()
    for _ in range(30):
        governance.check(_user(), PLUGIN, "olit")
    with pytest.raises(TooManyRequestsException):
        governance.check(_user(), PLUGIN, "olit")
    for _ in range(40):
        governance.check(_user(), AGENT, "router")


def test_rate_limit_disabled():
    governance = _governance({"olit": {"rate_limit": None}})
    for _ in range(40):
        governance.check(_user(), PLUGIN, "olit")


def test_disabled_plugin():
    governance = _governance({"olit": {"enabled": False}})
    with pytest.raises(InsufficientPermissionsException):
        governance.check(_user(), PLUGIN, "olit")
    governance.check(_user(), PLUGIN, "jupyterlite")


def test_disabled_agent():
    governance = _governance({"error_analysis": {"enabled": False}})
    with pytest.raises(InsufficientPermissionsException):
        governance.check(_user(), AGENT, "error_analysis")
    governance.check(_user(), AGENT, "custom_tool")


def test_router_cannot_be_disabled():
    governance = _governance({"default": {"enabled": False}})
    governance.check(_user(), AGENT, "router")
    with pytest.raises(InsufficientPermissionsException):
        governance.check(_user(), AGENT, "workflow_report")


def test_invalid_rate_limit():
    with pytest.raises(ConfigurationError, match="inference_services.olit.rate_limit"):
        _governance({"olit": {"rate_limit": "30/min"}})


def test_valid_configuration_with_other_keys():
    _governance({"static_responses": "static.yml", "default": {"rate_limit": "10/second;100/hour"}})
