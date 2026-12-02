"""Shared pytest configuration for package unit tests.

Unit tests moved from ``test/unit`` into ``packages/*/tests``; this keeps the
upstream test-instance memory fix in scope for those suites while leaving
functional/API suites (which intentionally retain class-level state) alone.
"""

import unittest
from typing import Any

import pytest


def _is_package_unit_test(item: Any) -> bool:
    path = getattr(item, "path", None)
    if path is None:
        return False
    parts = path.parts
    return "packages" in parts and "tests" in parts


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item: Any) -> Any:
    try:
        return (yield)
    finally:
        # pytest keeps every test class instance referenced from its item until the
        # session ends (https://github.com/pytest-dev/pytest/issues/11374), so whatever
        # setup_method stored on self (often a whole mock Galaxy app) is never freed and
        # xdist workers grow by gigabytes over a unit test run. pytest already releases
        # unittest.TestCase instances itself. This is scoped to package tests because
        # other suites (e.g. the tool shed functional tests) keep using the first test
        # instance of a class through class-level helpers.
        cls = getattr(item, "cls", None)
        if cls is not None and not issubclass(cls, unittest.TestCase) and _is_package_unit_test(item):
            item.instance.__dict__.clear()
