import ipaddress
from collections.abc import Callable
from typing import Any

import pytest

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.sources.ckan import resource_to_remote_file
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
)
from ._util import (
    configured_file_sources,
    list_dir,
    list_root,
    realize_to_temp_file,
    write_from,
)

ROOT = "ckan://test_ckan"
TOKEN = "test-token"
LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources], object]


@pytest.mark.parametrize(
    "resource, expected_size",
    [
        ({"id": "1"}, None),
        ({"id": "1", "size": None}, None),
        ({"id": "1", "size": ""}, None),
        ({"id": "1", "size": 0}, 0),
        ({"id": "1", "size": "2048"}, 2048),
    ],
)
def test_ckan_resources_without_a_size_have_unknown_size(resource: dict[str, Any], expected_size):
    remote_file = resource_to_remote_file(resource, uri="gxfiles://ckan/dataset/1", path="/dataset/1")

    assert remote_file.size == expected_size


def _file_sources_at(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> ConfiguredFileSources:
    conf = {
        "type": "ckan",
        "id": "test_ckan",
        "doc": "Test CKAN",
        "url": server.url(host, path=""),
        "token": TOKEN,
        "writable": True,
    }
    return configured_file_sources([conf], file_sources_config)


def _list_datasets(file_sources: ConfiguredFileSources):
    return list_root(file_sources, ROOT, recursive=False)


def _list_resources(file_sources: ConfiguredFileSources):
    return list_dir(file_sources, f"{ROOT}/a-dataset", recursive=False)


def _download(file_sources: ConfiguredFileSources):
    return realize_to_temp_file(file_sources, f"{ROOT}/a-dataset/a.txt")


def _upload(file_sources: ConfiguredFileSources):
    return write_from(file_sources, f"{ROOT}/a-dataset/b.txt", "content")


OPERATIONS = [_list_datasets, _list_resources, _download, _upload]


def _serve_dataset(server: LocalServer, resource_url: str) -> None:
    """Make ``server`` answer like a CKAN instance with one dataset, which has one resource at ``resource_url``."""
    resource = {"id": "1", "name": "a.txt", "url": resource_url}
    dataset = {"name": "a-dataset", "title": "A dataset", "resources": [resource]}
    server.reply_json("/api/3/action/package_search", {"success": True, "result": {"count": 1, "results": [dataset]}})
    server.reply_json("/api/3/action/package_show", {"success": True, "result": dataset})
    server.reply_json("/api/3/action/resource_create", {"success": True, "result": {"id": "2"}})


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server, local_http_server.url(host))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_datasets, "/api/3/action/package_search"),
        (_list_resources, "/api/3/action/package_show"),
        (_download, "/data"),
        (_upload, "/api/3/action/resource_create"),
    ],
)
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server, local_http_server.url("public.example"))
    local_http_server.redirect(redirected_path, local_http_server.url("internal.example", "/private"))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(_file_sources_at(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to("internal.example")


@pytest.mark.usefixtures("public_address_served_locally")
def test_download_refuses_resource_on_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    # the dataset on the public server names where its resource is
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server, local_http_server.url("internal.example"))
    with pytest.raises(ConfigDoesNotAllowException):
        _download(_file_sources_at(local_http_server, "public.example"))
    assert not local_http_server.requests_to("internal.example")


@pytest.mark.usefixtures("public_address_served_locally")
def test_download_sends_token_to_the_ckan_server_only(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("storage.example", [PUBLIC_ADDRESS])
    _serve_dataset(local_http_server, local_http_server.url("public.example"))
    local_http_server.redirect("/data", local_http_server.url("storage.example", "/stored"))
    assert _download(_file_sources_at(local_http_server, "public.example")) == LocalServer.BODY.decode()

    def tokens(host: str) -> list[str | None]:
        return [
            {name.lower(): value for name, value in request.headers.items()}.get("authorization")
            for request in local_http_server.requests_to(host)
            if request.path in ("/data", "/stored")
        ]

    assert tokens("public.example") == [TOKEN]
    assert tokens("storage.example") == [None]


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_dataset(local_http_server, local_http_server.url("internal.example"))
    file_sources = _file_sources_at(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_datasets(file_sources)] == ["A dataset"]
    assert [entry.name for entry in _list_resources(file_sources)] == ["a.txt"]
    assert _download(file_sources) == LocalServer.BODY.decode()
    assert _upload(file_sources) == f"{ROOT}/a-dataset/b.txt"
