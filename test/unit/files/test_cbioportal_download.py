import gzip
import ipaddress
import json
from collections.abc import Callable
from typing import cast

import pytest
import responses
from requests import Response

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.sources.cbioportal import CBioPortalFilesSource
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
)
from ._util import (
    configured_file_sources,
    list_dir,
    realize_to_temp_file,
)

ROOT = "cbioportal://test_cbioportal"
STUDY = f"{ROOT}/studies/acc_tcga"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources], object]


@pytest.mark.usefixtures("fake_public_dns")
@responses.activate
def test_cbioportal_streams_download_and_closes_response(tmp_path):
    url = "https://example.com/study.tar.gz"
    responses.add(
        responses.GET,
        url,
        body=gzip.compress(b"archive contents", mtime=0),
        headers={"Content-Encoding": "gzip"},
    )
    source = object.__new__(CBioPortalFilesSource)
    source._file_sources_config = FileSourcePluginsConfig()
    target = tmp_path / "study.tar.gz"

    source._stream_url_to_file(url, str(target))

    assert target.read_bytes() == b"archive contents"
    response = cast(Response, responses.calls[0].response)
    assert response.raw.closed


def _file_sources_at(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> ConfiguredFileSources:
    conf = {
        "type": "cbioportal",
        "id": "test_cbioportal",
        "api_url": server.url(host, "/api"),
        "datahub_url": server.url(host, "/datahub"),
    }
    return configured_file_sources([conf], file_sources_config)


def _list_studies(file_sources: ConfiguredFileSources):
    return list_dir(file_sources, f"{ROOT}/studies", recursive=False)


def _download_metadata(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{STUDY}/study.json")


def _download_archive(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{STUDY}/acc_tcga.tar.gz")


OPERATIONS = [_list_studies, _download_metadata, _download_archive]


def _serve_study(server: LocalServer) -> None:
    """Make ``server`` answer like a cBioPortal instance, and its DataHub, with one study."""
    server.reply_json("/api/studies", [{"studyId": "acc_tcga"}])
    server.reply_json("/api/studies/acc_tcga", {"studyId": "acc_tcga", "name": "A study"})


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_study(local_http_server)
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_studies, "/api/studies"),
        (_download_metadata, "/api/studies/acc_tcga"),
        (_download_archive, "/datahub/acc_tcga.tar.gz"),
    ],
)
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_study(local_http_server)
    local_http_server.redirect(redirected_path, local_http_server.url("internal.example"))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to("internal.example")


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_study(local_http_server)
    file_sources = _file_sources_at(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_studies(file_sources)] == ["acc_tcga"]
    assert json.loads(_download_metadata(file_sources))["studyId"] == "acc_tcga"
    assert _download_archive(file_sources) == LocalServer.BODY.decode()
