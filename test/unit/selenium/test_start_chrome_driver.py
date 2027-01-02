"""Tests for start_chrome_driver: chromedriver losing its port to another process at start-up.

Selenium picks chromedriver's port with ``utils.free_port()``. These tests make it pick a port
that a socket here already listens on, so the real chromedriver fails to bind and exits.
"""

import socket
from collections.abc import Iterator

import pytest
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common import utils

from .util import (
    CHROMEDRIVER_START_ATTEMPTS,
    skip_unless_selenium_browser_cached,
    start_chrome_driver,
)


@pytest.fixture
def taken_port() -> Iterator[int]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


@skip_unless_selenium_browser_cached()
def test_retries_on_a_new_port_after_chromedriver_exits(monkeypatch, chrome_options, taken_port):
    real_free_port = utils.free_port
    picked_ports: list[int] = []

    def free_port_taken_once() -> int:
        port = taken_port if not picked_ports else real_free_port()
        picked_ports.append(port)
        return port

    monkeypatch.setattr(utils, "free_port", free_port_taken_once)
    driver = start_chrome_driver(chrome_options)
    try:
        assert driver.execute_script("return 1 + 1") == 2
    finally:
        driver.quit()
    # The first attempt lost the taken port, the second started on a new one.
    assert len(picked_ports) == 2


@skip_unless_selenium_browser_cached()
def test_reports_chromedriver_output_when_every_attempt_fails(monkeypatch, chrome_options, taken_port):
    monkeypatch.setattr(utils, "free_port", lambda: taken_port)
    with pytest.raises(WebDriverException) as exc_info:
        start_chrome_driver(chrome_options)
    message = str(exc_info.value.msg)
    assert f"chromedriver failed to start {CHROMEDRIVER_START_ATTEMPTS} times" in message
    assert message.count("unexpectedly exited") == CHROMEDRIVER_START_ATTEMPTS
    assert "Address already in use" in message
