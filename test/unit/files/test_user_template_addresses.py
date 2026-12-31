import base64
import ipaddress

import pytest

from galaxy.exceptions import (
    ConfigDoesNotAllowException,
    RequestParameterInvalidException,
)
from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.uris import refuse_private_addresses
from ._util import configured_file_sources

INTERNAL = "169.254.169.254"
# optional packages some plugins need before they can be built
REQUIRED_MODULES = {
    "webdav": "webdav4",
    "rspace": "rspace_client",
    "huggingface": "huggingface_hub",
    "azure": "fs.azblob",
    "azureflat": "adlfs",
    "iiif": "iiif_fsspec",
    "ipfs": "ipfsspec",
}


@pytest.mark.parametrize(
    "conf",
    [
        {"type": "ftp", "host": INTERNAL},
        {"type": "s3fs", "endpoint_url": f"http://{INTERNAL}", "anon": True, "bucket": "b"},
        {"type": "webdav", "base_url": f"http://{INTERNAL}", "root": "/"},
        {"type": "dataverse", "url": f"http://{INTERNAL}"},
        {"type": "inveniordm", "url": f"http://{INTERNAL}"},
        {"type": "elabftw", "endpoint": f"http://{INTERNAL}", "api_key": "key"},
        {"type": "rspace", "endpoint": f"http://{INTERNAL}", "api_key": "key"},
        {"type": "huggingface", "endpoint": f"http://{INTERNAL}"},
        {"type": "iiif", "manifest_url": f"http://{INTERNAL}/manifest.json"},
        {"type": "cbioportal", "api_url": "https://cbioportal.example.org/api", "datahub_url": f"http://{INTERNAL}"},
        {
            "type": "ipfs",
            "root": "bafybeigdyrzt5sfp7udm7hu76uh7y26nf3efuylqabf3oclgtqy55fbzdi",
            "gateway_url": f"http://{INTERNAL}:8080",
        },
        {"type": "omero", "host": INTERNAL, "port": 4064, "username": "user", "password": "password"},
    ],
    ids=lambda conf: conf["type"],
)
@pytest.mark.usefixtures("fake_public_dns")
def test_user_template_source_refuses_this_servers_network(conf):
    if module := REQUIRED_MODULES.get(conf["type"]):
        pytest.importorskip(module)
    file_sources = configured_file_sources([{"id": "mine", "doc": "user source", "scheme": "gxuserfiles", **conf}])
    file_source = file_sources.get_file_source_path("gxuserfiles://mine/").file_source
    with pytest.raises(ConfigDoesNotAllowException, match="fetch_url_allowlist"):
        file_source.list("/")
    with pytest.raises(ConfigDoesNotAllowException, match="fetch_url_allowlist"):
        file_source.exists("/a")


def test_allowlisted_user_source_and_admin_source_connect(ftp_server, tmp_path):
    (ftp_server.root / "a.txt").write_text("a")
    conf = {"type": "ftp", "host": ftp_server.host, "port": ftp_server.port, "doc": "ftp"}
    allowlisted = FileSourcePluginsConfig(fetch_url_allowlist=[ipaddress.ip_address(ftp_server.host)])

    user_source = {"id": "mine", "scheme": "gxuserfiles", **conf}
    refused = configured_file_sources([user_source]).get_file_source_path("gxuserfiles://mine/").file_source
    with pytest.raises(ConfigDoesNotAllowException):
        refused.list("/")
    with pytest.raises(ConfigDoesNotAllowException):
        refused.realize_to("/a.txt", str(tmp_path / "a.txt"))
    entries, _ = (
        configured_file_sources([user_source], allowlisted)
        .get_file_source_path("gxuserfiles://mine/")
        .file_source.list("/")
    )
    assert [entry.name for entry in entries] == ["a.txt"]

    admin_source = {"id": "shared", **conf}
    entries, _ = configured_file_sources([admin_source]).get_file_source_path("gxfiles://shared/").file_source.list("/")
    assert [entry.name for entry in entries] == ["a.txt"]


@pytest.mark.parametrize("address", [f"http://{INTERNAL}\\@1.1.1.1/", "::1", "[::1]:21"])
def test_disguised_and_ipv6_addresses_refused(address):
    with pytest.raises(ConfigDoesNotAllowException):
        refuse_private_addresses([address], [], "test source")


@pytest.mark.parametrize("address", ["http:///latest", "/latest", "http://"])
def test_address_without_a_host_refused(address):
    with pytest.raises(RequestParameterInvalidException):
        refuse_private_addresses([address], [], "test source")


def _user_source(conf):
    file_sources = configured_file_sources([{"id": "mine", "doc": "user source", "scheme": "gxuserfiles", **conf}])
    return file_sources.get_file_source_path("gxuserfiles://mine/").file_source


@pytest.mark.parametrize("host", ["", " "])
def test_user_template_ftp_source_needs_a_host(host, ftp_server):
    # the server listens on localhost, where an FTP client given an empty host connects
    file_source = _user_source({"type": "ftp", "host": host, "port": ftp_server.port})
    with pytest.raises(RequestParameterInvalidException, match="host name"):
        file_source.list("/")


@pytest.mark.parametrize("plugin_type", ["azure", "azureflat"])
@pytest.mark.parametrize("account_name", ["169.254.169.254/x?", "internal.example.org#", "Account", "ab"])
def test_user_template_azure_source_refuses_account_name_that_is_not_one(plugin_type, account_name):
    pytest.importorskip(REQUIRED_MODULES[plugin_type])
    file_source = _user_source(
        {"type": plugin_type, "account_name": account_name, "container_name": "container", "account_key": "key"}
    )
    with pytest.raises(RequestParameterInvalidException, match="storage account name"):
        file_source.list("/")


def _iiif_path(resource_url):
    # iiif-fsspec names a manifest below the root by its URL, base64 encoded without padding
    token = base64.urlsafe_b64encode(resource_url.encode()).decode().rstrip("=")
    return f"/manifest-internal--{token}.json"


# a IIIF source from the file sources configuration has the scheme iiif
@pytest.mark.parametrize("scheme", ["gxuserfiles", "iiif"])
@pytest.mark.parametrize(
    "path",
    [
        _iiif_path(f"http://{INTERNAL}/latest/meta-data"),
        f"{_iiif_path(f'http://{INTERNAL}/latest/meta-data')}/canvas.jpg",
        f"/http://{INTERNAL}/manifest.json",
    ],
    ids=["manifest", "canvas", "url"],
)
def test_iiif_source_refuses_path_that_names_this_servers_network(scheme, path, tmp_path, fake_public_dns):
    pytest.importorskip(REQUIRED_MODULES["iiif"])
    # whoever names the path chooses the server, also in a source from the file sources configuration
    conf = {"type": "iiif", "id": "mine", "manifest_url": "https://iiif.example.org/manifest.json"}
    if scheme == "gxuserfiles":
        conf["scheme"] = scheme
    file_source = configured_file_sources([conf]).get_file_source_path(f"{scheme}://mine/").file_source
    with pytest.raises(ConfigDoesNotAllowException):
        file_source.list(path)
    with pytest.raises(ConfigDoesNotAllowException):
        file_source.realize_to(path, str(tmp_path / "canvas.jpg"))
