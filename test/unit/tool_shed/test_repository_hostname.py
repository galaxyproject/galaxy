from typing import cast

from galaxy.util.bunch import Bunch
from tool_shed.context import ProvidesRepositoriesContext
from tool_shed.managers.repositories import deprecated_hostname
from tool_shed.structured_app import ToolShedApp


def _app(tool_shed_url=None):
    return cast(ToolShedApp, Bunch(config=Bunch(tool_shed_url=tool_shed_url)))


def test_hostname_uses_request_url_when_tool_shed_url_is_not_configured():
    trans = cast(ProvidesRepositoriesContext, Bunch(repositories_hostname="https://toolshed.example.org"))
    assert deprecated_hostname(_app(), trans) == "https://toolshed.example.org/"


def test_hostname_prefers_configured_tool_shed_url():
    trans = cast(ProvidesRepositoriesContext, Bunch(repositories_hostname="https://toolshed.example.org/"))
    assert deprecated_hostname(_app("https://public.example.org/"), trans) == "https://public.example.org/"
