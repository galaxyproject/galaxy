import contextlib
import ipaddress
from collections.abc import Callable

import pytest

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
)
from ._util import (
    configured_file_sources,
    list_root,
    realize_to_temp_file,
)

pytest.importorskip("rspace_client.eln.fs")

ROOT = "gxfiles://test_rspace"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources], object]


def _file_sources(endpoint: str, file_sources_config: FileSourcePluginsConfig | None = None) -> ConfiguredFileSources:
    conf = {"type": "rspace", "id": "test_rspace", "endpoint": endpoint, "api_key": "test-key"}
    return configured_file_sources([conf], file_sources_config)


def _list_gallery(file_sources: ConfiguredFileSources):
    return list_root(file_sources, ROOT, recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{ROOT}/GF1/GL2")


@pytest.mark.parametrize("operation", [_list_gallery, _download])
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_endpoint_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources(local_http_server.url(host, path="")))
    assert not local_http_server.requests


def test_refuses_endpoint_that_is_not_an_http_url(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    with pytest.raises(RequestParameterInvalidException):
        _list_gallery(_file_sources(f"internal.example:{local_http_server.port}"))
    assert not local_http_server.requests


def test_reaches_endpoint_on_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    file_sources = _file_sources(local_http_server.url("internal.example", path=""), LOOPBACK_ALLOWED)
    # The local server does not answer like RSpace, which the client reports after it has sent its request.
    with contextlib.suppress(Exception):
        _list_gallery(file_sources)
    assert local_http_server.requests_to("internal.example")
