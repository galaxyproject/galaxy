"""Tests for the debug snapshots the Selenium test framework takes while a test runs."""

from pathlib import Path
from typing import cast

import pytest
from selenium.common.exceptions import (
    TimeoutException as SeleniumTimeoutException,
    WebDriverException,
)

from galaxy.selenium.has_driver_protocol import HasDriverProtocol
from galaxy.selenium.has_playwright_driver import PlaywrightTimeoutException
from galaxy_test.selenium import framework

PNG = b"\x89PNG\r\n\x1a\n"


class FakeDriver:
    """Driver whose screenshots either succeed or fail with ``screenshot_error``."""

    def __init__(self, screenshot_error=None):
        self.screenshot_error = screenshot_error

    def get_screenshot_as_png(self, *args, **kwds) -> bytes:
        if self.screenshot_error:
            raise self.screenshot_error
        return PNG

    def save_screenshot(self, path: str) -> None:
        if self.screenshot_error:
            raise self.screenshot_error
        Path(path).write_bytes(PNG)


class SnapshotTestCase(framework.TestWithSeleniumMixin):
    """The framework's test case mixin on top of a fake driver."""

    def __init__(self, screenshot_error=None, setup_error=None):
        self.snapshots = []
        self._fake_driver = FakeDriver(screenshot_error)
        self._setup_error = setup_error

    @property
    def _driver_impl(self) -> HasDriverProtocol:
        return cast(HasDriverProtocol, self._fake_driver)

    def setup_with_driver(self):
        self.snapshot("login-submitted")
        if self._setup_error:
            raise self._setup_error


@pytest.fixture
def errors_directory(tmp_path, monkeypatch):
    path = tmp_path / "test_errors"
    monkeypatch.setattr(framework, "GALAXY_TEST_ERRORS_DIRECTORY", str(path))
    return path


SCREENSHOT_ERRORS = [
    pytest.param(PlaywrightTimeoutException("Page.screenshot: Timeout 30000ms exceeded."), id="playwright-timeout"),
    pytest.param(SeleniumTimeoutException("timeout: Timed out receiving message from renderer"), id="selenium-timeout"),
    pytest.param(WebDriverException("unable to capture screenshot"), id="selenium-webdriver"),
]


@pytest.mark.parametrize("screenshot_error", SCREENSHOT_ERRORS)
def test_failing_screenshot_does_not_fail_test(screenshot_error, errors_directory, caplog):
    test_case = SnapshotTestCase(screenshot_error)
    test_case._try_setup_with_driver()
    assert [s.description for s in test_case.snapshots] == ["login-submitted"]
    assert not errors_directory.exists()
    assert "login-submitted" in caplog.text
    assert str(screenshot_error).strip() in caplog.text


@pytest.mark.parametrize("screenshot_error", SCREENSHOT_ERRORS)
def test_failing_screenshot_keeps_test_error_and_debug_files(screenshot_error, errors_directory):
    test_case = SnapshotTestCase(screenshot_error, setup_error=AssertionError("the real failure"))
    with pytest.raises(AssertionError, match="the real failure"):
        test_case._try_setup_with_driver()
    latest = errors_directory / "latest"
    assert "the real failure" in (latest / "stacktrace.txt").read_text()
    assert (latest / "0-login-submitted-traceback.txt").exists()
    assert "setup_with_driver" in (latest / "0-login-submitted-stack.txt").read_text()
    assert not (latest / "0-login-submitted-screenshot.png").exists()


def test_snapshot_writes_screenshot(errors_directory):
    test_case = SnapshotTestCase(setup_error=AssertionError("the real failure"))
    with pytest.raises(AssertionError, match="the real failure"):
        test_case._try_setup_with_driver()
    assert (errors_directory / "latest" / "0-login-submitted-screenshot.png").read_bytes() == PNG


def test_snapshot_traceback_is_not_the_screenshot_error():
    test_case = SnapshotTestCase(PlaywrightTimeoutException("Page.screenshot: Timeout 30000ms exceeded."))
    try:
        raise AssertionError("login failed")
    except AssertionError:
        test_case.snapshot("login-failed")
    (snapshot,) = test_case.snapshots
    assert "login failed" in snapshot.exc
    assert "Page.screenshot" not in snapshot.exc


def test_snapshot_does_not_hide_other_errors():
    test_case = SnapshotTestCase(TypeError("a bug in the driver code"))
    with pytest.raises(TypeError, match="a bug in the driver code"):
        test_case.snapshot("login-submitted")


def test_explicit_screenshot_still_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(framework, "GALAXY_TEST_SCREENSHOTS_DIRECTORY", str(tmp_path))
    test_case = SnapshotTestCase(PlaywrightTimeoutException("Page.screenshot: Timeout 30000ms exceeded."))
    with pytest.raises(PlaywrightTimeoutException):
        test_case.screenshot("explicit")
