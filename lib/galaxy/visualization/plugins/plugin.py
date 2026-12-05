"""
Visualization plugins: instantiate/deserialize data and models
from a query string and render a webpage based on those data.
"""

import json
import logging
import os
from typing import Any

from galaxy.exceptions import ConfigurationError

log = logging.getLogger(__name__)


class VisualizationPlugin:
    """
    A plugin that instantiates resources, serves static files.
    """

    def __init__(self, path: str, name: str, config: dict[str, Any], url_prefix: str = "") -> None:
        self.path = path
        self.name = name
        self.config = config
        self.url_prefix = url_prefix
        self.static_path = os.path.join("/static/plugins/visualizations/", name, "static")
        self._ai_tools = self._read_ai_tools()
        self._set_logo()

    def ai_tools(self) -> dict[str, dict[str, Any]]:
        """Returns the function tools, by name, the plugin registers."""
        return self._ai_tools

    def _read_ai_tools(self) -> dict[str, dict[str, Any]]:
        """Reads the function tools, by name, from ``static/ai_tools.json`` if the plugin has one."""
        path = os.path.join(self.path, "static", "ai_tools.json")
        tools: dict[str, dict[str, Any]] = {}
        if os.path.isfile(path):
            try:
                with open(path) as f:
                    definitions = json.load(f)
            except (OSError, ValueError) as e:
                raise ConfigurationError(f"Failed to read tool definitions of plugin {self.name}: {e}") from e
            if not isinstance(definitions, list):
                raise ConfigurationError(f"Tool definitions of plugin {self.name} must be a list.")
            for definition in definitions:
                function = definition.get("function") if isinstance(definition, dict) else None
                name = function.get("name") if isinstance(function, dict) else None
                if not (isinstance(name, str) and definition.get("type") == "function") or name in tools:
                    raise ConfigurationError(
                        f"Tool definitions of plugin {self.name} must be function tools with unique names."
                    )
                tools[name] = definition
        return tools

    def to_dict(self):
        return {
            "name": self.name,
            "description": self.config.get("description"),
            "data_sources": self.config.get("data_sources"),
            "embeddable": self.config.get("embeddable"),
            "entry_point": self.config.get("entry_point"),
            "html": self.config.get("name"),
            "href": self.url_prefix + self.static_path,
            "help": self.config.get("help"),
            "logo": self.config.get("logo"),
            "params": self.config.get("params"),
            "tags": self.config.get("tags"),
            "tests": self.config.get("tests"),
            "title": self.config.get("title"),
            "tracks": self.config.get("tracks"),
            "settings": self.config.get("settings"),
            "specs": self.config.get("specs"),
        }

    def _set_logo(self):
        if self.static_path:
            supported_formats = ["png", "svg"]
            for file_format in supported_formats:
                logo_path = os.path.join(f".{self.static_path}", f"logo.{file_format}")
                if os.path.isfile(logo_path):
                    self.config["logo"] = logo_path
                    return
