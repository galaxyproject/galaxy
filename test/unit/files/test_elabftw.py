import ipaddress
import os
import tempfile
from collections.abc import Callable

import pytest

from galaxy.exceptions import ConfigDoesNotAllowException
from galaxy.files import ConfiguredFileSources
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.util.unittest_utils.local_hosts import (
    FakeDns,
    LOCAL_ADDRESS,
    LocalServer,
    PUBLIC_ADDRESS,
    Reply,
)
from ._util import (
    configured_file_sources,
    list_dir,
    write_from,
)

LOOPBACK_ALLOWED = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(LOCAL_ADDRESS)])

Operation = Callable[[ConfiguredFileSources, str], object]


def _file_sources(
    server: LocalServer, host: str, file_sources_config: FileSourcePluginsConfig | None = None
) -> tuple[ConfiguredFileSources, str]:
    """Return file sources with an eLabFTW source for ``server`` at ``host``, and the root URI of that source."""
    conf = {
        "type": "elabftw",
        "id": "test_elabftw",
        "endpoint": server.url(host, path=""),
        "api_key": "test-key",
        "writable": True,
    }
    return configured_file_sources([conf], file_sources_config), f"elabftw://{host}:{server.port}"


def _list_entity_types(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, root, recursive=False)


def _list_experiments(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, f"{root}/experiments", recursive=False)


def _list_attachments(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, f"{root}/experiments/1", recursive=False)


def _list_recursively(file_sources: ConfiguredFileSources, root: str):
    return list_dir(file_sources, root, recursive=True)


def _download(file_sources: ConfiguredFileSources, root: str):
    # The plugin removes the target of a download that fails, which a NamedTemporaryFile does not survive on
    # Python 3.10 and 3.11: it raises FileNotFoundError when it is closed.
    file_source_path = file_sources.get_file_source_path(f"{root}/experiments/1/7")
    with tempfile.TemporaryDirectory() as directory:
        target = os.path.join(directory, "download")
        file_source_path.file_source.realize_to(file_source_path.path, target)
        with open(target) as fh:
            return fh.read()


def _upload(file_sources: ConfiguredFileSources, root: str):
    return write_from(file_sources, f"{root}/experiments/1/a.txt", "content")


OPERATIONS = [_list_entity_types, _list_experiments, _list_attachments, _list_recursively, _download, _upload]


def _serve_experiment(server: LocalServer, host: str) -> None:
    """Make ``server`` answer like an eLabFTW instance at ``host`` with one experiment that has one attachment.

    The experiment is left out of the list of experiments, so a recursive listing ends with the entity types.
    """
    attachment = {"id": 7, "real_name": "a.txt", "filesize": 10, "created_at": "2026-01-01 00:00:00"}
    server.reply_json("/api/v2/info", {"elabftw_version": "5.0.0"})
    server.reply_json("/api/v2/experiments", [])
    server.reply_json("/api/v2/items", [])
    server.reply_json("/api/v2/experiments/1", {"uploads": [attachment]})
    server.replies["/api/v2/experiments/1/uploads"] = Reply(
        201, b"", {"Location": server.url(host, "/api/v2/experiments/1/uploads/8")}
    )


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_server_on_private_address(
    operation: Operation, host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, host)
    with pytest.raises(ConfigDoesNotAllowException):
        operation(*_file_sources(local_http_server, host))
    assert not local_http_server.requests


@pytest.mark.usefixtures("public_address_served_locally")
@pytest.mark.parametrize(
    "operation, redirected_path",
    [
        (_list_entity_types, "/api/v2/info"),
        (_list_experiments, "/api/v2/experiments"),
        (_list_attachments, "/api/v2/experiments/1"),
        (_list_recursively, "/api/v2/items"),
        (_download, "/api/v2/experiments/1/uploads/7"),
        (_upload, "/api/v2/experiments/1/uploads"),
    ],
)
@pytest.mark.parametrize("private_host", [LOCAL_ADDRESS, "internal.example"])
def test_refuses_redirect_to_private_address(
    operation: Operation, redirected_path: str, private_host: str, fake_dns: FakeDns, local_http_server: LocalServer
):
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "public.example")
    local_http_server.redirect(redirected_path, local_http_server.url(private_host))
    with pytest.raises(ConfigDoesNotAllowException):
        operation(*_file_sources(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to(private_host)


@pytest.mark.usefixtures("public_address_served_locally")
def test_listing_refuses_redirect_named_in_uri_header(fake_dns: FakeDns, local_http_server: LocalServer):
    # aiohttp follows the URI header when a redirect has no Location
    fake_dns.set("public.example", [PUBLIC_ADDRESS])
    _serve_experiment(local_http_server, "public.example")
    local_http_server.replies["/api/v2/experiments"] = Reply(302, b"", {"URI": local_http_server.url(LOCAL_ADDRESS)})
    with pytest.raises(ConfigDoesNotAllowException):
        _list_experiments(*_file_sources(local_http_server, "public.example"))
    assert local_http_server.requests_to("public.example")
    assert not local_http_server.requests_to(LOCAL_ADDRESS)


@pytest.mark.usefixtures("public_address_served_locally")
def test_download_refuses_server_whose_address_changes(fake_dns: FakeDns, local_http_server: LocalServer):
    # The first lookup is the one of the check that precedes the request.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "changing.example")
    with pytest.raises(ConfigDoesNotAllowException):
        _download(*_file_sources(local_http_server, "changing.example"))
    assert not local_http_server.requests


def test_listing_connects_to_the_address_it_checked(
    fake_dns: FakeDns, local_http_server: LocalServer, public_address_served_locally: list[int]
):
    # A listing looks the host up once: it checks the answer and connects to it.
    fake_dns.set("changing.example", [PUBLIC_ADDRESS], [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "changing.example")
    _list_entity_types(*_file_sources(local_http_server, "changing.example"))
    assert public_address_served_locally == [local_http_server.port]


def test_reaches_allowlisted_private_address(fake_dns: FakeDns, local_http_server: LocalServer):
    fake_dns.set("internal.example", [LOCAL_ADDRESS])
    _serve_experiment(local_http_server, "internal.example")
    file_sources, root = _file_sources(local_http_server, "internal.example", LOOPBACK_ALLOWED)

    assert [entry.name for entry in _list_entity_types(file_sources, root)] == ["Experiments", "Resources"]
    assert _download(file_sources, root) == LocalServer.BODY.decode()
    assert _upload(file_sources, root) == "/experiments/1/8"
