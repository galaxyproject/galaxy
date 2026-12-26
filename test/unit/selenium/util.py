"""Pytest-specific utility functions and decorators for selenium unit tests."""

import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import (
    TypeVar,
    Union,
)

import pytest
from selenium import webdriver
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService
from typing_extensions import ParamSpec

from galaxy.selenium.availability import (
    check_playwright_cached,
    check_selenium_cached,
    is_playwright_browser_available,
    is_selenium_browser_available,
    PLAYWRIGHT_BROWSER_NOT_AVAILABLE_MESSAGE,
    SELENIUM_BROWSER_NOT_AVAILABLE_MESSAGE,
)

P = ParamSpec("P")
T = TypeVar("T")

CHROMEDRIVER_START_ATTEMPTS = 3


def start_chrome_driver(options: ChromeOptions, attempts: int = CHROMEDRIVER_START_ATTEMPTS) -> webdriver.Chrome:
    """Start Chrome, retrying with a new port when chromedriver exits during start-up.

    Selenium picks chromedriver's port by binding port 0 and closing the socket. Under
    pytest-xdist another process can take that port before chromedriver binds it, and
    chromedriver then exits with status 1. Each attempt uses a new Service, so a new port.
    If every attempt fails, the error includes chromedriver's output from each attempt.
    """
    failures = []
    for attempt in range(1, attempts + 1):
        log_fd, log_path = tempfile.mkstemp(prefix="chromedriver-", suffix=".log")
        try:
            # The Service closes the file when it stops, so read the log back by path. Don't pass
            # the bare fd: Service.stop() runs again from __del__ and would close a reused fd.
            log_file = os.fdopen(log_fd, "w")
            return webdriver.Chrome(options=options, service=ChromeService(log_output=log_file))
        except WebDriverException as e:
            if "unexpectedly exited" not in str(e.msg):
                raise
            failures.append(f"Attempt {attempt}: {e.msg}\nchromedriver output:\n{Path(log_path).read_text()}")
        finally:
            os.unlink(log_path)
    raise WebDriverException(f"chromedriver failed to start {attempts} times.\n" + "\n".join(failures))


def _identity(func: Callable[P, T]) -> Callable[P, T]:
    """Identity function that returns the input function unchanged."""
    return func


def skip_unless_selenium_browser() -> Union[Callable[[Callable[P, T]], Callable[P, T]], pytest.MarkDecorator]:
    """
    Skip test if Selenium Chrome browser is not available.

    Returns:
        Either identity function (if browser available) or pytest skip marker with instructions
    """
    if is_selenium_browser_available():
        return _identity
    return pytest.mark.skip(SELENIUM_BROWSER_NOT_AVAILABLE_MESSAGE)


def skip_unless_playwright_browser() -> Union[Callable[[Callable[P, T]], Callable[P, T]], pytest.MarkDecorator]:
    """
    Skip test if Playwright Chromium browser is not available.

    Returns:
        Either identity function (if browser available) or pytest skip marker with instructions
    """
    if is_playwright_browser_available():
        return _identity
    return pytest.mark.skip(PLAYWRIGHT_BROWSER_NOT_AVAILABLE_MESSAGE)


def skip_unless_selenium_browser_cached() -> Union[Callable[[Callable[P, T]], Callable[P, T]], pytest.MarkDecorator]:
    """
    Skip test if Selenium Chrome browser is not available (cached check).

    This version caches the browser availability check to avoid repeatedly
    launching browsers during test collection.

    Returns:
        Either identity function (if browser available) or pytest skip marker with instructions
    """
    if check_selenium_cached():
        return _identity
    return pytest.mark.skip(SELENIUM_BROWSER_NOT_AVAILABLE_MESSAGE)


def skip_unless_playwright_browser_cached() -> Union[Callable[[Callable[P, T]], Callable[P, T]], pytest.MarkDecorator]:
    """
    Skip test if Playwright Chromium browser is not available (cached check).

    This version caches the browser availability check to avoid repeatedly
    launching browsers during test collection.

    Returns:
        Either identity function (if browser available) or pytest skip marker with instructions
    """
    if check_playwright_cached():
        return _identity
    return pytest.mark.skip(PLAYWRIGHT_BROWSER_NOT_AVAILABLE_MESSAGE)


# Re-export the cached check functions for use in conftest.py and test files
__all__ = (
    "skip_unless_selenium_browser",
    "skip_unless_playwright_browser",
    "skip_unless_selenium_browser_cached",
    "skip_unless_playwright_browser_cached",
    "check_selenium_cached",
    "check_playwright_cached",
    "start_chrome_driver",
)
