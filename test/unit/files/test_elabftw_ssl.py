from types import SimpleNamespace
from typing import cast
from unittest import mock

from galaxy.files.models import FileSourcePluginsConfig
from galaxy.files.sources import elabftw


def test_async_session_uses_certifi_ssl_context():
    ssl_context = mock.Mock()
    connector = mock.Mock()
    session = mock.Mock()
    source = object.__new__(elabftw.eLabFTWFilesSource)
    source._file_sources_config = FileSourcePluginsConfig()
    config = cast(elabftw.eLabFTWFileSourceConfiguration, SimpleNamespace(api_key="secret"))

    with (
        mock.patch("galaxy.files.checked_http.create_ssl_context", return_value=ssl_context),
        mock.patch("galaxy.files.checked_http.aiohttp.TCPConnector", return_value=connector) as tcp_connector,
        mock.patch("galaxy.files.checked_http.aiohttp.ClientSession", return_value=session) as client_session,
    ):
        assert source._create_session_async(config) is session

    tcp_connector.assert_called_once()
    connector_options = tcp_connector.call_args.kwargs
    assert connector_options["limit"] == elabftw.MAX_CONCURRENT_REQUESTS
    assert connector_options["ssl"] is ssl_context
    client_session.assert_called_once_with(
        connector=connector,
        raise_for_status=True,
        headers={"Authorization": "secret", "Accept": "application/json"},
    )
