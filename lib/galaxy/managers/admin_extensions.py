"""Loading of Admin panel extensions."""

import logging
import os

import yaml
from pydantic import ValidationError

from galaxy.config import GalaxyAppConfiguration
from galaxy.schema.admin_extensions import AdminExtension
from galaxy.util import config_directories_from_setting
from galaxy.util.path import StrPath

log = logging.getLogger(__name__)

CONFIG_FILE_NAMES = ("config.yml", "config.yaml")


def load_extensions(directories_setting: str | None, galaxy_root: StrPath | None = None) -> list[AdminExtension]:
    """Load every valid extension found under the configured directories.

    :param directories_setting: comma-separated directories to search, each
        containing one subdirectory per extension.
    :param galaxy_root: the root path used to resolve relative directories.
    :returns: the extensions in the order found. An extension whose config is
        missing, unparseable or invalid is skipped and logged. An extension whose
        id duplicates one already loaded is skipped and logged.
    """
    extensions: list[AdminExtension] = []
    seen: set[str] = set()
    for base_dir in config_directories_from_setting(directories_setting, galaxy_root):
        if not os.path.isdir(base_dir):
            continue
        for name in sorted(os.listdir(base_dir)):
            extension_dir = os.path.join(base_dir, name)
            if not os.path.isdir(extension_dir):
                continue
            extension = _load_extension_dir(extension_dir)
            if extension is None:
                continue
            if extension.id in seen:
                log.error(
                    "Admin extension '%s' in %s duplicates an already loaded id, skipping", extension.id, extension_dir
                )
                continue
            seen.add(extension.id)
            extensions.append(extension)
    return extensions


def _load_extension_dir(extension_dir: str) -> AdminExtension | None:
    config_path = next(
        (os.path.join(extension_dir, n) for n in CONFIG_FILE_NAMES if os.path.isfile(os.path.join(extension_dir, n))),
        None,
    )
    if config_path is None:
        # Like webhooks, a directory without a config (e.g. the shipped sample) is not an extension.
        log.debug("Admin extension directory %s has no config.yml, skipping", extension_dir)
        return None
    try:
        with open(config_path) as fh:
            raw = yaml.safe_load(fh)
        return AdminExtension.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError):
        log.exception("Failed to load admin extension from %s", config_path)
        return None


class AdminExtensionsManager:
    """Registry of Admin panel extensions loaded at startup."""

    def __init__(self, config: GalaxyAppConfiguration) -> None:
        self._extensions = load_extensions(config.admin_extensions_dir, config.root)

    @property
    def extensions(self) -> list[AdminExtension]:
        """All loaded extensions."""
        return list(self._extensions)
