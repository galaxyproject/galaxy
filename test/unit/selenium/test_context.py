"""Unit tests for context.py - GalaxySeleniumContextImpl outside the test framework."""

from unittest.mock import Mock

import pytest

from galaxy.selenium import (
    driver_factory,
    jupyter_context,
)
from galaxy.selenium.context import GalaxySeleniumContextImpl
from galaxy.selenium.navigates_galaxy import WAIT_TYPES
from .util import skip_unless_playwright_browser_cached

CONFIG = {"driver": {"backend_type": "playwright", "headless": True}, "timeout_multiplier": 3}


def test_jupyter_init_from_config(monkeypatch, tmp_path):
    # Runs without a browser: only the launch is stubbed, ConfiguredDriver is real.
    monkeypatch.setattr(driver_factory, "get_playwright_driver", lambda **kwds: Mock())
    # init() prefers a galaxy_selenium_context.yml in the working directory.
    monkeypatch.chdir(tmp_path)
    context = jupyter_context.init(CONFIG)
    assert isinstance(context, jupyter_context.JupyterContextImpl)
    assert context.wait_length(WAIT_TYPES.UX_RENDER) == WAIT_TYPES.UX_RENDER.default_length * 3


@skip_unless_playwright_browser_cached()
def test_context_from_dict():
    context = GalaxySeleniumContextImpl(CONFIG)
    try:
        assert context.configured_driver.backend_type == "playwright"
        assert context.wait_length(WAIT_TYPES.UX_RENDER) == WAIT_TYPES.UX_RENDER.default_length * 3
    finally:
        context.configured_driver.quit()


def context_without_browser(monkeypatch, **urls) -> GalaxySeleniumContextImpl:
    # Only the launch is stubbed, as in test_jupyter_init_from_config.
    monkeypatch.setattr(driver_factory, "get_playwright_driver", lambda **kwds: Mock())
    return GalaxySeleniumContextImpl({**CONFIG, **urls})


def test_build_url_uses_the_browser_or_local_base(monkeypatch):
    context = context_without_browser(
        monkeypatch, local_galaxy_url="http://localhost:8080/", selenium_galaxy_url="http://galaxy:8080/"
    )
    assert context.build_url("workflows/list") == "http://galaxy:8080/workflows/list"
    assert context.build_url("api/version", for_selenium=False) == "http://localhost:8080/api/version"
    assert context.build_url("") == "http://galaxy:8080/"


@pytest.mark.parametrize("base", ["https://example.org/galaxy", "https://example.org/galaxy/"])
def test_build_url_keeps_a_galaxy_path_prefix(monkeypatch, base):
    context = context_without_browser(monkeypatch, local_galaxy_url=base)
    assert context.build_url("api/users/current") == "https://example.org/galaxy/api/users/current"
    assert context.build_url("api/users/current", for_selenium=False) == "https://example.org/galaxy/api/users/current"
    assert context.build_url("") == base


def test_build_url_with_a_leading_slash_keeps_the_prefix(monkeypatch):
    context = context_without_browser(monkeypatch, local_galaxy_url="https://example.org/galaxy")
    assert context.build_url("/workflows/list") == "https://example.org/galaxy/workflows/list"
    assert context.build_url("/") == "https://example.org/galaxy/"
