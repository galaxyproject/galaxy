"""Run the select_from_url example tool against a local server instead of the public URLs it names."""

import json
import os
from http.server import HTTPServer
from pathlib import Path
from typing import ClassVar

from galaxy.util.unittest_utils.mock_http_server import (
    MockHTTPRequestHandler,
    Route,
    start_mock_http_server,
)
from galaxy_test.base.populators import WorkflowPopulator
from galaxy_test.driver.integration_util import IntegrationTestCase

TOOL_ID = "select_from_url"
TOOL_PATH = Path(__file__).resolve().parents[1] / "functional/tools/select_from_url.xml"
GENOMES = [["unspecified (?)", "?"], ["D. melanogaster Aug. 2014 (BDGP Release 6 + ISO1 MT/dm6) (dm6)", "dm6"]]
DM6 = {"id": "dm6", "reference": True, "chrom_info": [{"chrom": "chr2L", "len": 23513712}]}
LOCAL_PATHS = {
    "https://raw.githubusercontent.com/galaxyproject/galaxy-test-data/refs/heads/master/genomes.json": "/genomes.json",
    "https://raw.githubusercontent.com/galaxyproject/galaxy-test-data/refs/heads/master/dm6.json": "/dm6.json",
    "https://usegalaxy.or": "/missing",
    "https://postman-echo.com/post": "/post",
}


class OptionsRequestHandler(MockHTTPRequestHandler):
    routes = {
        "/genomes.json": Route(body=json.dumps(GENOMES).encode()),
        "/dm6.json": Route(body=json.dumps(DM6).encode()),
    }

    def do_POST(self) -> None:
        """Echo the request headers and body like https://postman-echo.com/post."""
        request_body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        headers = {name.lower(): value for name, value in self.headers.items()}
        body = json.dumps({"headers": headers, "data": request_body}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TestSelectFromUrl(IntegrationTestCase):
    options_server: ClassVar[HTTPServer]
    options_server_url: ClassVar[str]

    @classmethod
    def setUpClass(cls):
        # The tool's URLs point at this server, so its port must be known before Galaxy loads the tool.
        cls.options_server, cls.options_server_url = start_mock_http_server(handler_class=OptionsRequestHandler)
        try:
            super().setUpClass()
        except BaseException:
            cls._stop_options_server()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            cls._stop_options_server()

    @classmethod
    def _stop_options_server(cls):
        cls.options_server.shutdown()
        cls.options_server.server_close()

    @classmethod
    def handle_galaxy_config_kwds(cls, config):
        super().handle_galaxy_config_kwds(config)
        tool = TOOL_PATH.read_text()
        for url, local_path in LOCAL_PATHS.items():
            assert f'from_url="{url}"' in tool
            tool = tool.replace(f'from_url="{url}"', f'from_url="{cls.options_server_url}{local_path}"')
        tool_dir = cls.temp_config_dir("select_from_url")
        os.makedirs(tool_dir, exist_ok=True)
        with open(os.path.join(tool_dir, "tool.xml"), "w") as f:
            f.write(tool)
        tool_conf = os.path.join(tool_dir, "tool_conf.xml")
        with open(tool_conf, "w") as f:
            f.write(f'<toolbox tool_path="{tool_dir}"><tool file="tool.xml"/></toolbox>')
        config["tool_config_file"] = tool_conf

    def test_tool(self):
        self._run_tool_test(TOOL_ID)

    def test_build_module_filter_dynamic_select(self):
        # Verify that filtering on parameters that depend on parameter and validators works
        # fine in workflow building mode.
        module = WorkflowPopulator(self.galaxy_interactor).build_module(step_type="tool", content_id=TOOL_ID)
        assert not module["errors"], module["errors"]
