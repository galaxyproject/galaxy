import contextlib
import ipaddress
from collections.abc import Callable

import pytest

from galaxy.exceptions import (
    MessageException,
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
    list_dir,
    list_root,
    realize_to_temp_file,
)

pytest.importorskip("huggingface_hub")

ROOT = "gxfiles://test_huggingface"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources], object]


def _file_sources(endpoint: str, file_sources_config: FileSourcePluginsConfig | None = None) -> ConfiguredFileSources:
    conf = {"type": "huggingface", "id": "test_huggingface", "endpoint": endpoint}
    return configured_file_sources([conf], file_sources_config)


def _list_repositories(file_sources: ConfiguredFileSources):
    return list_root(file_sources, ROOT, recursive=False)


def _list_files(file_sources: ConfiguredFileSources):
    return list_dir(file_sources, f"{ROOT}/organization/model", recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{ROOT}/organization/model/config.json")


@pytest.mark.parametrize("operation", [_list_repositories, _list_files, _download])
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_endpoint_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    # Listings report the refusal as the reason of a MessageException.
    with pytest.raises(MessageException, match="not permitted by server configuration"):
        operation(_file_sources(local_http_server.url(host, path="")))
    assert not local_http_server.requests


def test_refuses_endpoint_that_is_not_an_http_url(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    with pytest.raises(RequestParameterInvalidException):
        _list_repositories(_file_sources(f"internal.example:{local_http_server.port}"))
    assert not local_http_server.requests


def test_reaches_endpoint_on_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    file_sources = _file_sources(local_http_server.url("internal.example", path=""), LOOPBACK_ALLOWED)
    # The local server does not answer like the Hugging Face Hub, which the client reports after it has sent its request.
    with contextlib.suppress(Exception):
        _list_files(file_sources)
    assert local_http_server.requests_to("internal.example")
