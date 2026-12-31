import contextlib
import ipaddress
import os
from typing import Optional

import pytest

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
)
from ._util import (
    assert_simple_file_realize,
    configured_file_sources,
    list_root,
    realize_to_temp_file,
)

SCRIPT_DIRECTORY = os.path.abspath(os.path.dirname(__file__))
FILE_SOURCES_CONF = os.path.join(SCRIPT_DIRECTORY, "onedata_file_sources_conf.yml")

skip_if_no_onedata_access_token = pytest.mark.skipif(
    not os.environ.get("GALAXY_TEST_ONEDATA_PROVIDER_HOST") or not os.environ.get("GALAXY_TEST_ONEDATA_ACCESS_TOKEN"),
    reason="GALAXY_TEST_ONEDATA_PROVIDER_HOST and GALAXY_TEST_ONEDATA_ACCESS_TOKEN not set",
)


@skip_if_no_onedata_access_token
def test_file_source():
    assert_simple_file_realize(FILE_SOURCES_CONF)


def _onedata_file_sources(
    onezone_domain: str, file_sources_config: Optional[FileSourcePluginsConfig] = None
) -> ConfiguredFileSources:
    pytest.importorskip("fs.onedatarestfs")
    conf = {
        "type": "onedata",
        "id": "test_onedata",
        "onezone_domain": onezone_domain,
        "access_token": "test-token",
        "disable_tls_certificate_validation": True,
    }
    return configured_file_sources([conf], file_sources_config)


def _list_spaces(file_sources: ConfiguredFileSources):
    return list_root(file_sources, "gxfiles://test_onedata", recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, "gxfiles://test_onedata/space/a.txt")


@pytest.mark.parametrize("operation", [_list_spaces, _download])
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example", "https://internal.example"])
def test_refuses_onezone_on_private_address(operation, host: str, fake_dns: FakeDns, local_https_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_onedata_file_sources(f"{host}:{local_https_server.port}"))
    assert not local_https_server.requests


def test_reaches_onezone_on_allowlisted_private_address(fake_dns: FakeDns, local_https_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    allowed = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])
    file_sources = _onedata_file_sources(f"internal.example:{local_https_server.port}", allowed)
    # The local server does not answer like Onezone, which the client reports after it has sent its request.
    with contextlib.suppress(Exception):
        _list_spaces(file_sources)
    assert local_https_server.requests_to("internal.example")
