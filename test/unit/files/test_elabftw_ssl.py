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

    # The session comes from galaxy.files.checked_http, which checks the addresses it connects to.
    with (
        mock.patch("galaxy.files.checked_http.create_ssl_context", return_value=ssl_context),
        mock.patch("galaxy.files.checked_http.aiohttp.TCPConnector", return_value=connector) as tcp_connector,
        mock.patch("galaxy.files.checked_http.aiohttp.ClientSession", return_value=session) as client_session,
    ):
        assert source._create_session_async(config) is session

    assert tcp_connector.call_args.kwargs["limit"] == elabftw.MAX_CONCURRENT_REQUESTS
    assert tcp_connector.call_args.kwargs["ssl"] is ssl_context
    assert client_session.call_args.kwargs["connector"] is connector
    assert client_session.call_args.kwargs["raise_for_status"] is True
    assert client_session.call_args.kwargs["headers"] == {"Authorization": "secret", "Accept": "application/json"}
