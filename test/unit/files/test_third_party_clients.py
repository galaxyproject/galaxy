"""File sources that hand their server address to a third-party client check the address before they create the client.

The clients are replaced by a recorder here, so these tests run where the client packages are not installed.
"""

import contextlib
import ipaddress
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import pytest

from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.sources import (
    anvil,
    basespace,
    huggingface,
    onedata,
    rspace,
)
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
)
from ._util import (
    configured_file_sources,
    list_root,
)

LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])
REFUSAL = "not permitted by server configuration"


@dataclass
class Plugin:
    module: ModuleType
    source_class: str
    # The names the module binds to the classes of its client.
    clients: list[str]
    conf: dict[str, Any]
    # The option of the configuration that holds the address.
    address_option: str


PLUGINS = [
    Plugin(
        huggingface,
        "HuggingFaceFilesSource",
        ["HfFileSystem", "HfApi"],
        {"type": "huggingface", "endpoint": "https://internal.example"},
        "endpoint",
    ),
    Plugin(
        rspace,
        "RSpaceFilesSource",
        ["RSpaceGalleryFilesystem", "PatchedRSpaceGalleryFilesystem"],
        {"type": "rspace", "endpoint": "https://internal.example", "api_key": "key"},
        "endpoint",
    ),
    Plugin(
        onedata,
        "OnedataFilesSource",
        ["OnedataRESTFS"],
        {"type": "onedata", "onezone_domain": "internal.example", "access_token": "token"},
        "onezone_domain",
    ),
    Plugin(
        basespace,
        "BaseSpaceFilesSource",
        ["BASESPACEFS"],
        {"type": "basespace", "dir_path": "/", "basespace_server": "https://internal.example"},
        "basespace_server",
    ),
    Plugin(
        anvil,
        "AnVILFilesSource",
        ["AnVILFS"],
        {"type": "anvil", "namespace": "n", "workspace": "w", "api_url": "https://internal.example"},
        "api_url",
    ),
    Plugin(
        anvil,
        "AnVILFilesSource",
        ["AnVILFS"],
        {"type": "anvil", "namespace": "n", "workspace": "w", "drs_url": "https://internal.example"},
        "drs_url",
    ),
]


@pytest.fixture(params=PLUGINS, ids=lambda plugin: f"{plugin.conf['type']}-{plugin.address_option}")
def plugin(request: pytest.FixtureRequest) -> Plugin:
    return request.param


@pytest.fixture
def created_clients(plugin: Plugin, monkeypatch: pytest.MonkeyPatch, fake_dns: FakeDns) -> list[dict[str, Any]]:
    """Replace the client classes of the plugin and return the arguments each client was created with."""
    created: list[dict[str, Any]] = []

    class Client:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            created.append({"args": args, **kwargs})

    for name in plugin.clients:
        monkeypatch.setattr(plugin.module, name, Client, raising=False)
    monkeypatch.setattr(getattr(plugin.module, plugin.source_class), "required_module", Client)
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    return created


def _list(plugin: Plugin, file_sources_config: FileSourcePluginsConfig | None = None) -> None:
    file_sources = configured_file_sources([{"id": "test", **plugin.conf}], file_sources_config)
    list_root(file_sources, "gxfiles://test", recursive=False)


def test_creates_no_client_for_private_address(plugin: Plugin, created_clients: list[dict[str, Any]]):
    with pytest.raises(Exception, match=REFUSAL):
        _list(plugin)
    assert not created_clients


def test_creates_client_for_allowlisted_private_address(plugin: Plugin, created_clients: list[dict[str, Any]]):
    # The recorder is no client, which the listing reports after it has created one.
    with contextlib.suppress(Exception):
        _list(plugin, LOOPBACK_ALLOWED)
    assert created_clients
