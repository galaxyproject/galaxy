"""Playwright-backed implementation of the HasDriver abstraction layer.

This module provides a Playwright-based implementation that mirrors the API of
has_driver.py, allowing Galaxy tests to run with either Selenium or Playwright
backends with minimal code changes.

Overview
--------
HasPlaywrightDriver provides a high-level interface for browser automation using
Playwright, with the same API surface as HasDriver (Selenium-based). This allows
test code to be backend-agnostic - the same test can run against both Selenium
and Playwright implementations.

Key Features
------------
- Element finding and interaction (click, hover, drag-and-drop, etc.)
- Explicit wait methods for various element states (visible, clickable, absent, etc.)
- Frame/iframe switching and navigation
- JavaScript execution and page manipulation
- Form filling and submission
- Cookie management and local storage
- Accessibility testing with axe-core
- Exception handling and timeout management

Usage Example
-------------
To use this mixin, create a class that provides the required attributes:

    from playwright.sync_api import sync_playwright
    from galaxy.selenium.has_playwright_driver import HasPlaywrightDriver

    class MyTestClass(HasPlaywrightDriver):
        def __init__(self, page):
            self.page = page
            self.default_timeout = 10.0

        def timeout_for(self, **kwds):
            return kwds.get("timeout", self.default_timeout)

    # In your test
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        test = MyTestClass(page)

        # Use the high-level API
        test.navigate_to("https://example.com")
        test.click_selector("#my-button")
        test.wait_for_selector_visible(".result")
        element = test.find_element_by_id("content")

API Compatibility with HasDriver
---------------------------------
This implementation maintains API compatibility with HasDriver (Selenium), with
the following considerations:

**Fully Compatible Methods:**
- Element finding: find_element_by_id, find_element_by_selector, find_elements, etc.
- Waiting: wait_for_selector, wait_for_visible, wait_for_clickable, etc.
- Clicking: click_selector, click_xpath, click_label, etc.
- Navigation: navigate_to, re_get_with_query_params
- Assertions: assert_selector_absent_or_hidden, assert_disabled, etc.
- JavaScript: execute_script, execute_script_click, set_element_value
- Forms: fill, click_submit
- Frames: switch_to_frame, switch_to_default_content
- Accessibility: axe_eval (with context and write_to parameters)
- Cookies: get_cookies
- Storage: set_local_storage, remove_local_storage

Implementation Details
----------------------
**Locator Strategy:**
Playwright uses CSS selectors and XPath natively. This implementation automatically
converts Selenium locator strategies to Playwright selectors:
- By.ID → #id
- By.CLASS_NAME → .classname
- By.CSS_SELECTOR → direct use
- By.XPATH → direct use (Playwright supports XPath)
- By.LINK_TEXT → text=...
- By.NAME → [name="..."]

**Wait Strategy:**
Unlike Selenium's explicit WebDriverWait, Playwright has built-in auto-waiting for
most actions. This implementation uses page.wait_for_selector() with different
states: 'attached', 'detached', 'visible', 'hidden'.

**Element References:**
Returns WebElementProtocol-compatible PlaywrightElement wrappers around Playwright's
ElementHandle objects. This provides a consistent interface across both backends.

**Frame Handling:**
Playwright doesn't have Selenium's "switch to" concept. This implementation tracks
the current frame in _current_frame and uses _frame_or_page property to provide
transparent access to the correct context.

Thread Safety
-------------
This class is not thread-safe. Each Playwright Page should have its own
HasPlaywrightDriver instance, and should only be accessed from a single thread.

See Also
--------
- has_driver.py: The Selenium-based implementation with identical API
- web_element_protocol.py: The WebElementProtocol interface for element compatibility
- playwright_element.py: The PlaywrightElement wrapper implementation
- wait_methods_mixin.py: Shared wait method implementations
"""

import abc
import logging
from collections.abc import Sequence
from contextlib import (
    AbstractContextManager,
    contextmanager,
)
from typing import (
    Any,
    Generic,
    NamedTuple,
)

from playwright.sync_api import (
    Browser,
    ElementHandle,
    Error as PlaywrightError,
    Frame,
    FrameLocator,
    JSHandle,
    Page,
    Playwright,
    TimeoutError as PlaywrightTimeoutException,
)

from galaxy.navigation.components import Target
from galaxy.util.wait import (
    TimeoutAssertionError,
    wait_on,
)
from .axe_results import (
    AxeResults,
    NullAxeResults,
    RealAxeResults,
)
from .has_driver import (
    DEFAULT_AXE_SCRIPT_URL,
    get_axe_script,
    TimeoutMessageMixin,
)
from .has_driver_protocol import (
    BackendType,
    Cookie,
    HasElementLocator,
    HOVER_AWAY_OFFSET,
    TimeoutCallback,
    WaitTypeT,
)
from .keys import (
    Key,
    validate_key_press,
)
from .playwright_element import PlaywrightElement
from .wait_methods_mixin import WaitMethodsMixin
from .web_element_protocol import WebElementProtocol

# Innermost element the pointer is currently over, or null when only the page itself is.
HOVERED_ELEMENT_RECT_JS = """() => {
    const hovered = document.querySelectorAll(":hover");
    const target = hovered[hovered.length - 1];
    if (!target || target === document.body || target === document.documentElement) {
        return null;
    }
    const { x, y, width, height } = target.getBoundingClientRect();
    return { x, y, width, height };
}"""

logger = logging.getLogger(__name__)

UNSPECIFIED_TIMEOUT = object()

# How page.goto fails when the page starts a navigation of its own mid-flight.
LOST_NAVIGATION_RACE = ("ERR_ABORTED", "is interrupted by another navigation")
# One competing navigation can cancel one attempt and interrupt the next.
NAVIGATE_TO_ATTEMPTS = 3


class PlaywrightResources(NamedTuple):
    """
    Resources needed for Playwright driver lifecycle management.

    This bundles together all the Playwright objects needed to properly
    clean up a browser session.

    Attributes:
        playwright: Main Playwright instance (needs .stop() on cleanup)
        browser: Browser instance (needs .close() on cleanup)
        page: Page instance for browser automation
    """

    playwright: Playwright
    browser: Browser
    page: Page


class PlaywrightBy:
    """Locator strategy constants matching Selenium's By class."""

    ID = "id"
    XPATH = "xpath"
    LINK_TEXT = "link_text"
    PARTIAL_LINK_TEXT = "partial_link_text"
    NAME = "name"
    TAG_NAME = "tag_name"
    CLASS_NAME = "class_name"
    CSS_SELECTOR = "css_selector"


class HasPlaywrightDriver(TimeoutMessageMixin, WaitMethodsMixin, Generic[WaitTypeT]):
    """Playwright-backed implementation of HasDriver interface."""

    by: type[PlaywrightBy] = PlaywrightBy
    axe_script_url: str = DEFAULT_AXE_SCRIPT_URL
    axe_skip: bool = False
    _current_frame: Frame | FrameLocator | None = None
    _visiting_page: Page | None = None
    _playwright_resources: PlaywrightResources

    @property
    def page(self) -> Page:
        """Access the Playwright Page from resources."""
        # PlaywrightResources is a NamedTuple, so a visit to another window is
        # tracked here rather than by swapping the page it holds.
        return self._visiting_page or self._playwright_resources.page

    @property
    def backend_type(self) -> BackendType:
        """Identify this as the Playwright backend implementation."""
        return "playwright"

    @property
    @abc.abstractmethod
    def timeout_handler(self) -> TimeoutCallback:
        """Get timeout handler for application specific wait types."""
        ...

    def _selenium_locator_to_playwright_selector(self, by: str, value: str) -> str:
        """
        Convert Selenium By locator (with spaces) to Playwright selector.

        Args:
            by: Selenium locator strategy (e.g., 'class name', 'css selector')
            value: Locator value

        Returns:
            Playwright-compatible selector string
        """
        if by == "id":
            return f"#{value}"
        elif by == "css selector":
            return value
        elif by == "xpath":
            return f"xpath={value}"
        elif by == "class name":
            return f".{value}"
        elif by == "name":
            return f"[name='{value}']"
        elif by == "tag name":
            return value
        elif by == "link text":
            return f"text={value}"
        elif by == "partial link text":
            return f"text=/{value}/"
        else:
            raise ValueError(f"Unsupported Selenium locator strategy: {by}")

    def _target_to_playwright_selector(self, target: Target) -> str:
        """
        Convert a Target object to Playwright selector.

        Target objects use Selenium By constants, so we use the Selenium converter.

        Args:
            target: Target object with element_locator

        Returns:
            Playwright-compatible selector string
        """
        by, value = target.element_locator
        return self._selenium_locator_to_playwright_selector(by, value)

    @property
    def current_url(self) -> str:
        """
        Get the current page URL.

        page.url is a local mirror that only advances while a Playwright call
        pumps the event loop, so a Python poll reading nothing else never sees a
        history.pushState land. Ask the page, as Selenium's current_url does.

        Returns:
            The current URL
        """
        try:
            return str(self.page.evaluate("window.location.href"))
        except PlaywrightError:
            # Mid-navigation the execution context is gone; the mirror is then
            # the best available answer.
            return self.page.url

    @property
    def page_source(self) -> str:
        """
        Get the HTML source of the current page.

        Returns:
            The page HTML as a string
        """
        return self.page.content()

    @property
    def page_title(self) -> str:
        """
        Get the title of the current page.

        Returns:
            The page title as a string
        """
        return self.page.title()

    def navigate_to(self, url: str) -> None:
        """
        Navigate to a URL.

        Args:
            url: The URL to navigate to
        """
        # The page can navigate itself - an async form submit assigning
        # window.location, say - while goto is in flight. Selenium's get()
        # accepts wherever that leaves it; go where the caller asked instead.
        # goto fails with ERR_ABORTED when the browser cancels our navigation
        # for the page's, and as interrupted when the page's commits first -
        # but then ours carries on and commits later, interrupting the next
        # goto in turn. So go again only until a navigation of ours lands.
        for attempt in range(NAVIGATE_TO_ATTEMPTS):
            try:
                self.page.goto(url)
                return
            except PlaywrightError as e:
                if not any(reason in str(e) for reason in LOST_NAVIGATION_RACE):
                    raise
                if self.page.url == url:
                    self.page.wait_for_load_state()
                    return
                if attempt == NAVIGATE_TO_ATTEMPTS - 1:
                    raise

    def refresh(self) -> None:
        """Reload the current page."""
        self.page.reload()

    def re_get_with_query_params(self, params_str: str):
        """Add query parameters to current URL and reload."""
        current_url = self.page.url
        if "?" not in current_url:
            current_url += "?"
        new_url = current_url + params_str
        self.page.goto(new_url)

    def assert_xpath(self, xpath: str):
        """Assert element exists by XPath."""
        selector = f"xpath={xpath}"
        element = self._frame_or_page.locator(selector).first
        assert element.count() > 0, f"Element not found with xpath: {xpath}"

    def assert_selector(self, selector: str):
        """Assert element exists by CSS selector."""
        element = self._frame_or_page.locator(selector).first
        assert element.count() > 0, f"Element not found with selector: {selector}"

    def assert_selector_absent_or_hidden(self, selector: str):
        """Assert element is absent or hidden."""
        elements = self._frame_or_page.locator(selector).all()
        for element in elements:
            assert not element.is_visible()

    def assert_absent_or_hidden(self, selector_template: Target):
        """Assert element is absent or hidden using Target."""
        selector = self._target_to_playwright_selector(selector_template)
        elements = self._frame_or_page.locator(selector).all()
        for element in elements:
            assert not element.is_visible()

    def assert_absent_or_hidden_after_transitions(self, selector_template: Target, **kwds) -> None:
        """
        Assert element is absent or hidden (convenience method for subclasses to override with retry logic).

        This is a basic implementation that calls assert_absent_or_hidden.
        Subclasses may decorate or override this method with retry logic for handling
        transitions where elements may become stale.

        Args:
            selector_template: Target selector for the element
            **kwds: Additional keyword arguments
        """
        return self.assert_absent_or_hidden(selector_template, **kwds)

    def assert_disabled(self, selector_template: Target):
        """Assert element is disabled."""
        selector = self._target_to_playwright_selector(selector_template)
        elements = self._frame_or_page.locator(selector).all()
        assert len(elements) > 0, f"No elements found for {selector_template.description}"
        for element in elements:
            assert not element.is_enabled()

    def selector_is_displayed(self, selector: str) -> bool:
        """Check if element is displayed."""
        element = self._frame_or_page.locator(selector).first
        return element.is_visible()

    def is_displayed(self, selector_template: Target) -> bool:
        """Check if element is displayed using Target."""
        selector = self._target_to_playwright_selector(selector_template)
        element = self._frame_or_page.locator(selector).first
        return element.is_visible()

    def assert_selector_absent(self, selector: str):
        """Assert element is completely absent from DOM."""
        count = self._frame_or_page.locator(selector).count()
        assert count == 0, f"Expected 0 elements but found {count} for selector: {selector}"

    def find_elements(self, selector_template: Target) -> list[WebElementProtocol]:
        """
        Find all elements matching the Target selector.

        Args:
            selector_template: Target selector

        Returns:
            List of PlaywrightElement objects
        """
        selector = self._target_to_playwright_selector(selector_template)
        # One snapshot, like Selenium: count() then nth(i) waits out the default timeout if the list shrinks.
        handles = self._frame_or_page.locator(selector).element_handles()
        return [PlaywrightElement(handle, self) for handle in handles]

    def find_element(self, selector_template: HasElementLocator) -> WebElementProtocol:
        """
        Find first element matching selector template (no waiting).

        Args:
            selector_template: Either a Target or a (locator_type, value) tuple
        """
        # Dispatch on input type
        if isinstance(selector_template, Target):
            selector = self._target_to_playwright_selector(selector_template)
        else:
            # It's a tuple (locator_type, value)
            selector = self._selenium_locator_to_playwright_selector(*selector_template)
        element_handle = self._frame_or_page.locator(selector).first.element_handle()
        return PlaywrightElement(element_handle, self)

    def assert_absent(self, selector_template: Target) -> None:
        """Assert element is absent using Target."""
        elements = self.find_elements(selector_template)
        if len(elements) != 0:
            description = selector_template.description
            any_displayed = False
            for element in elements:
                # Check if visible
                any_displayed = any_displayed or element.is_displayed()
            msg = f"Expected DOM elements [{elements}] to be empty for selector target {description} - any actually displayed? [{any_displayed}]"
            raise AssertionError(msg)

    def element_absent(self, selector_template: Target) -> bool:
        """Check if element is absent."""
        return len(self.find_elements(selector_template)) == 0

    def find_element_by_link_text(self, text: str, element: ElementHandle | None = None) -> WebElementProtocol:
        """Find element by link text."""
        if element is not None:
            # Find within element context - need to use element as locator root
            raise NotImplementedError("Finding within element context not yet implemented")
        selector = f"text={text}"
        element_handle = self._frame_or_page.locator(selector).first.element_handle()
        return PlaywrightElement(element_handle, self)

    def find_element_by_xpath(self, xpath: str, element: ElementHandle | None = None) -> WebElementProtocol:
        """Find element by XPath."""
        if element is not None:
            raise NotImplementedError("Finding within element context not yet implemented")
        selector = f"xpath={xpath}"
        element_handle = self._frame_or_page.locator(selector).first.element_handle()
        return PlaywrightElement(element_handle, self)

    def find_element_by_id(self, id: str, element: ElementHandle | None = None) -> WebElementProtocol:
        """Find element by ID."""
        if element is not None:
            raise NotImplementedError("Finding within element context not yet implemented")
        selector = f"#{id}"
        element_handle = self._frame_or_page.locator(selector).first.element_handle()
        return PlaywrightElement(element_handle, self)

    def find_element_by_selector(self, selector: str, element: ElementHandle | None = None) -> WebElementProtocol:
        """Find element by CSS selector."""
        if element is not None:
            raise NotImplementedError("Finding within element context not yet implemented")
        element_handle = self._frame_or_page.locator(selector).first.element_handle()
        return PlaywrightElement(element_handle, self)

    def find_elements_by_selector(
        self, selector: str, element: ElementHandle | None = None
    ) -> list[WebElementProtocol]:
        """
        Find multiple elements by CSS selector.

        Args:
            selector: CSS selector string
            element: Optional parent element to search within (not yet implemented)

        Returns:
            List of WebElementProtocol elements
        """
        if element is not None:
            raise NotImplementedError("Finding within element context not yet implemented")
        element_handles = self._frame_or_page.locator(selector).all()
        return [PlaywrightElement(handle.element_handle(), self) for handle in element_handles]

    def get_input_value(self, element: WebElementProtocol) -> str:
        """
        Get the value of an input element.

        This provides a unified interface for getting input values across both
        Selenium and Playwright backends. For Playwright, this uses the
        PlaywrightElement's get_attribute("value") which internally uses
        input_value() for proper value retrieval.

        Args:
            element: The input element to get the value from

        Returns:
            The current value of the input element, or empty string if no value
        """
        # The PlaywrightElement.get_attribute("value") already handles the
        # special case of using input_value() for input elements
        value = element.get_attribute("value")
        return value if value is not None else ""

    def select_by_value(self, selector_template: HasElementLocator, value: str) -> None:
        """
        Select an option from a <select> element by its value attribute.

        Args:
            selector_template: Either a Target or a (locator_type, value) tuple for the select element
            value: The value attribute of the option to select
        """
        # Dispatch on input type
        if isinstance(selector_template, Target):
            selector = self._target_to_playwright_selector(selector_template)
        else:
            # It's a tuple (locator_type, value)
            selector = self._selenium_locator_to_playwright_selector(*selector_template)
        self._frame_or_page.locator(selector).first.select_option(value=value)

    def select_by_visible_text(self, selector_template: HasElementLocator, text: str) -> None:
        """
        Select an option from a <select> element by the text shown to the user.

        Args:
            selector_template: Either a Target or a (locator_type, value) tuple for the select element
            text: The visible text of the option to select
        """
        if isinstance(selector_template, Target):
            selector = self._target_to_playwright_selector(selector_template)
        else:
            selector = self._selenium_locator_to_playwright_selector(*selector_template)
        self._frame_or_page.locator(selector).first.select_option(label=text)

    def _timeout_in_ms(self, timeout=UNSPECIFIED_TIMEOUT, wait_type: WaitTypeT | None = None, **kwds) -> float:
        """
        Convert timeout from seconds to milliseconds.

        Returns:
            Timeout in milliseconds for Playwright
        """

        if timeout is UNSPECIFIED_TIMEOUT:
            timeout = self.timeout_handler(wait_type)

        return timeout * 1000

    # Implementation of WaitMethodsMixin abstract methods for Playwright
    def _wait_on_condition_present(self, locator_tuple: tuple, message: str, **kwds) -> WebElementProtocol:
        """Wait for element to be present in DOM."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        try:
            if self._current_frame is not None:
                frame_locator = self._frame_or_page
                frame_locator.locator(selector).wait_for(state="attached", timeout=timeout_ms)
                element_handle = frame_locator.locator(selector).first.element_handle()
            else:
                self._frame_or_page.wait_for_selector(selector, state="attached", timeout=timeout_ms)
                element_handle = self._frame_or_page.locator(selector).first.element_handle()
            return PlaywrightElement(element_handle, self)
        except PlaywrightTimeoutException as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e

    def _wait_on_condition_visible(self, locator_tuple: tuple, message: str, **kwds) -> WebElementProtocol:
        """Wait for element to be visible."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        try:
            if self._current_frame is not None:
                frame_locator = self._frame_or_page
                frame_locator.locator(selector).wait_for(state="visible", timeout=timeout_ms)
                element_handle = frame_locator.locator(selector).first.element_handle()
            else:
                self._frame_or_page.wait_for_selector(selector, state="visible", timeout=timeout_ms)
                element_handle = self._frame_or_page.locator(selector).first.element_handle()
            return PlaywrightElement(element_handle, self)
        except PlaywrightTimeoutException as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e

    def _wait_on_condition_clickable(self, locator_tuple: tuple, message: str, **kwds) -> WebElementProtocol:
        """Wait for element to be clickable."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        try:
            # Playwright doesn't have explicit "clickable" state, use visible + enabled
            all_locator = self._frame_or_page.locator(selector)
            locator = all_locator.first
            self._frame_or_page.wait_for_selector(selector, state="visible", timeout=timeout_ms)

            # Wait for element to be enabled; wait_on polls until the result is not None.
            def is_enabled() -> bool | None:
                return True if locator.is_enabled() else None

            wait_on(is_enabled, "locator to be enabled", timeout=timeout_ms / 1000)

            element_handle = locator.element_handle()
            return PlaywrightElement(element_handle, self, locator=locator)
        except TimeoutAssertionError as e:
            # found the element but it never became enabled, TODO: richer error message
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e
        except PlaywrightTimeoutException as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e

    def _wait_on_condition_invisible(self, locator_tuple: tuple, message: str, **kwds) -> None:
        """Wait for element to be invisible or absent."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        try:
            self._frame_or_page.wait_for_selector(selector, state="hidden", timeout=timeout_ms)
            return None
        except PlaywrightTimeoutException as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e

    def _wait_on_condition_absent(self, locator_tuple: tuple, message: str, **kwds) -> None:
        """Wait for element to be completely absent from DOM."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        try:
            self._frame_or_page.wait_for_selector(selector, state="detached", timeout=timeout_ms)
            return None
        except PlaywrightTimeoutException as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e

    def _wait_on_condition_count(self, locator_tuple: tuple, n: int, message: str, **kwds) -> None:
        """Wait for at least N elements."""
        timeout_ms = self._timeout_in_ms(**kwds)
        selector = self._selenium_locator_to_playwright_selector(*locator_tuple)
        locator = self._frame_or_page.locator(selector)

        # wait_on keeps polling only while the condition returns None.
        def enough_elements() -> bool | None:
            return True if locator.count() >= n else None

        try:
            wait_on(enough_elements, message, timeout=timeout_ms / 1000)
        except TimeoutAssertionError as e:
            raise PlaywrightTimeoutException(self._timeout_message(message)) from e
        return None

    # TODO: typevar here Any needs to be return type of condition_func thunk.
    def _wait_on_custom(self, condition_func, message: str, **kwds) -> Any:
        """Wait on custom condition function."""
        timeout = kwds.get("timeout", UNSPECIFIED_TIMEOUT)
        if timeout is UNSPECIFIED_TIMEOUT:
            timeout = self.timeout_handler(kwds.get("wait_type"))

        # Match Selenium's WebDriverWait, which keeps polling on any falsy result;
        # wait_on alone stops on anything but None.
        return wait_on(lambda: condition_func() or None, message, timeout)

    def _unwrap_element(self, element: WebElementProtocol) -> ElementHandle:
        """
        Unwrap a PlaywrightElement to get the underlying ElementHandle.

        Args:
            element: WebElementProtocol (PlaywrightElement wrapper)

        Returns:
            The underlying ElementHandle
        """
        if isinstance(element, PlaywrightElement):
            return element.element_handle
        # For type safety, this should always be a PlaywrightElement in this driver
        raise TypeError(f"Expected PlaywrightElement, got {type(element)}")

    def double_click(self, element: WebElementProtocol) -> None:
        """
        Double-click an element.

        Args:
            element: The element to double-click
        """
        self._double_click(self._unwrap_element(element))

    def _double_click(self, element: ElementHandle) -> None:
        """Internal implementation of double-click."""
        element.dblclick()

    def fire_mousedown(self, element: WebElementProtocol) -> None:
        """Dispatch a mousedown event on an element."""
        self._fire_mousedown(self._unwrap_element(element))

    def _fire_mousedown(self, element: ElementHandle) -> None:
        self.execute_script(
            "arguments[0].dispatchEvent(new MouseEvent('mousedown', {bubbles: true}));",
            element,
        )

    def click(self, selector_template: Target) -> None:
        """
        Click an element using Target selector.

        Args:
            selector_template: Target selector for the element
        """
        selector = self._target_to_playwright_selector(selector_template)
        self._frame_or_page.locator(selector).first.click()

    def click_xpath(self, xpath: str) -> None:
        """
        Click element by XPath.

        Args:
            xpath: XPath selector
        """
        selector = f"xpath={xpath}"
        self._frame_or_page.locator(selector).first.click()

    def click_label(self, text: str) -> None:
        """
        Click link by text.

        Args:
            text: Link text to click
        """
        selector = f"text={text}"
        self._frame_or_page.locator(selector).first.click()

    def click_selector(self, selector: str) -> None:
        """
        Click element by CSS selector.

        Args:
            selector: CSS selector
        """
        self._frame_or_page.locator(selector).first.click()

    def active_element(self) -> WebElementProtocol:
        handle = self._frame_or_page.evaluate_handle("document.activeElement").as_element()
        assert handle is not None, "No element currently has focus"
        return PlaywrightElement(handle, self)

    def press(
        self,
        *keys: Key | str,
        modifiers: Sequence[Key] = (),
        element: WebElementProtocol | None = None,
    ) -> None:
        validate_key_press(keys, modifiers)
        if not keys:
            return
        if element is not None:
            self._unwrap_element(element).focus()
        keyboard = self.page.keyboard
        held: list[Key] = []
        try:
            for modifier in modifiers:
                keyboard.down(modifier.value)
                held.append(modifier)
            for key in keys:
                keyboard.press(key.value if isinstance(key, Key) else key)
        finally:
            for modifier in reversed(held):
                keyboard.up(modifier.value)

    def send_enter(self, element: WebElementProtocol | None = None) -> None:
        """
        Send ENTER key.

        Args:
            element: Optional element to send key to. If None, sends to page.
        """
        self.press(Key.ENTER, element=element)

    def send_escape(self, element: WebElementProtocol | None = None) -> None:
        """
        Send ESCAPE key.

        Args:
            element: Optional element to send key to. If None, sends to page.
        """
        self.press(Key.ESCAPE, element=element)

    def send_backspace(self, element: WebElementProtocol | None = None) -> None:
        """
        Send BACKSPACE key.

        Args:
            element: Optional element to send key to. If None, sends to page.
        """
        self.press(Key.BACKSPACE, element=element)

    def aggressive_clear(self, element: WebElementProtocol) -> None:
        """
        Clear input element value using JavaScript and backspaces.

        This is useful when a simple .clear() doesn't work due to event handlers
        or framework-specific behavior.

        Args:
            element: The input element to clear
        """
        unwrapped = self._unwrap_element(element)
        # First clear via JavaScript
        self.page.evaluate("element => element.value = ''", unwrapped)
        # Then send backspaces to trigger any input events
        for _ in range(25):
            self.press(Key.BACKSPACE, element=element)

    def hover(self, element: WebElementProtocol) -> None:
        """
        Hover over an element (move mouse to element without clicking).

        Args:
            element: The element to hover over
        """
        self._hover(self._unwrap_element(element))

    def _hover(self, element: ElementHandle) -> None:
        """Internal implementation of hover."""
        # force=True bypasses actionability checks that fail when overlapping
        # UI elements (e.g. delete-terminal-button) intercept pointer events.
        # Hover is non-destructive so this is safe.
        element.hover(force=True)

    def hover_away(self) -> None:
        """
        Move the mouse off whatever element it is currently over.

        Used to dismiss hover-triggered UI such as tooltips. Playwright exposes no
        read of the current pointer position, so this cannot be the relative move the
        Selenium backend makes. Instead the page reports which element is hovered and
        the pointer moves clear of that element's box.
        """
        rect = self.page.evaluate(HOVERED_ELEMENT_RECT_JS)
        if rect is None:
            # nothing but the page itself is hovered - already away from everything
            return
        x = rect["x"] + rect["width"] + HOVER_AWAY_OFFSET
        y = rect["y"] + rect["height"] + HOVER_AWAY_OFFSET
        if (viewport := self.page.viewport_size) is not None:
            # past the far edge there is nowhere to land, so leave on the near side instead
            if x >= viewport["width"]:
                x = max(0.0, rect["x"] - HOVER_AWAY_OFFSET)
            if y >= viewport["height"]:
                y = max(0.0, rect["y"] - HOVER_AWAY_OFFSET)
        self.page.mouse.move(x, y)

    def move_to_and_click(self, element: WebElementProtocol) -> None:
        """
        Move to an element and click it.

        This is useful when a simple click doesn't work due to element positioning.

        Args:
            element: The element to move to and click
        """
        self._move_to_and_click(self._unwrap_element(element))

    def _move_to_and_click(self, element: ElementHandle) -> None:
        """Internal implementation of move_to_and_click."""
        element.hover(force=True)
        element.click(force=True)

    def drag_and_drop(self, source: WebElementProtocol, target: WebElementProtocol) -> None:
        """
        Drag and drop from source element to target element.

        Uses Playwright's drag and drop functionality via JavaScript.

        Args:
            source: The element to drag
            target: The element to drop onto
        """
        self._drag_release(self._drag_hold(self._unwrap_element(source), self._unwrap_element(target)))

    def drag_over(self, source: WebElementProtocol, target: WebElementProtocol):
        """
        Hold a drag of source over target, dropping on exit.

        See HasDriverProtocol.drag_over.
        """
        held = self._drag_hold(self._unwrap_element(source), self._unwrap_element(target))

        @contextmanager
        def _drag_over_context():
            try:
                yield
            finally:
                self._drag_release(held)

        return _drag_over_context()

    def _drag_hold(self, source: ElementHandle, target: ElementHandle) -> JSHandle:
        """
        Start a drag and leave it hanging over the target, returning its state.

        Fires dragenter and dragover, which a real drag does and which drop zones
        use to reveal themselves. The chain from target to document is collected
        now, before any handler runs: a zone that swaps its contents in response
        detaches the element the caller grabbed, and the drop then has to go to
        the nearest ancestor still in the document - the zone itself, which is
        where the handler lives - rather than to a node nothing can hear any more.

        Uses a real DataTransfer so setData/getData work across the sequence,
        unlike synthetic DragEvents where Chrome restricts getData to return empty.
        As in a real drag, dragenter comes a task after dragstart, once state that
        dragstart's handlers set asynchronously has landed.
        """
        return self._frame_or_page.evaluate_handle(
            """async ([source, target]) => {
                const dataTransfer = new DataTransfer();
                const drag = (element, type) =>
                    element.dispatchEvent(
                        new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer })
                    );
                const ancestors = [];
                for (let node = target; node; node = node.parentElement) {
                    ancestors.push(node);
                }

                source.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
                drag(source, "dragstart");
                await new Promise((resolve) => setTimeout(resolve));
                const over = ancestors.find((node) => node.isConnected) || ancestors[0];
                drag(over, "dragenter");
                drag(over, "dragover");
                return { source, ancestors, dataTransfer };
            }""",
            [source, target],
        )

    def _drag_release(self, held: JSHandle) -> None:
        """Drop what _drag_hold is holding, on the deepest target still in the document."""
        try:
            self._frame_or_page.evaluate(
                """({ source, ancestors, dataTransfer }) => {
                const drag = (element, type) =>
                    element.dispatchEvent(
                        new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer })
                    );

                drag(ancestors.find((node) => node.isConnected) || ancestors[0], "drop");
                drag(source, "dragend");
                source.dispatchEvent(new PointerEvent("pointerup", { bubbles: true }));
            }""",
                held,
            )
        finally:
            held.dispose()

    def action_chains(self):
        """
        Refuse to hand out an action chain builder.

        Selenium's ActionChains has no Playwright equivalent. Returning a stub let
        callers compose a chain whose methods then failed on this object, so raise
        something that names the alternative instead.
        """
        raise NotImplementedError(
            "action_chains() is Selenium-only - express the gesture instead: hover(), "
            "hover_away(), move_to_and_click(), double_click(), drag_and_drop() and drag_over() here, "
            "or shift_click(), send_keys_to_page() and mouse_drag() on NavigatesGalaxy."
        )

    def switch_to_frame(self, frame_reference: str | int | ElementHandle | PlaywrightElement = "frame"):
        """
        Switch to an iframe or frame.

        Playwright handles frames differently than Selenium - it doesn't have a "switch"
        concept. Instead, we store the frame reference so subsequent operations can
        use the appropriate frame context.

        Args:
            frame_reference: Can be:
                - str: frame name or id
                - int: frame index
                - ElementHandle: frame element
                - WebElementProtocol: PlaywrightElement wrapping a frame element

        Note: In Playwright, after calling this method, you should use the frame
        context for subsequent operations. This implementation updates the internal
        state to track the current frame.
        """
        if isinstance(frame_reference, str):
            # Find frame by name or id (matching Selenium's switch_to.frame behavior)
            frame = self.page.frame(name=frame_reference)
            if frame is not None:
                self._current_frame = frame
            else:
                # Selenium also matches by id — locate the iframe element and
                # resolve its content Frame so downstream code (axe_eval, etc.)
                # gets a proper Frame object rather than a FrameLocator.
                selector = f"iframe[name='{frame_reference}'], iframe[id='{frame_reference}']"
                iframe_el = self.page.query_selector(selector)
                if iframe_el is not None:
                    self._current_frame = iframe_el.content_frame()
                else:
                    # Last resort: use a FrameLocator (limited API)
                    self._current_frame = self.page.frame_locator(
                        f"[name='{frame_reference}'], [id='{frame_reference}']"
                    )
        elif isinstance(frame_reference, int):
            # Get frame by index
            frames = self.page.frames
            if frame_reference < len(frames):
                self._current_frame = frames[frame_reference]
            else:
                raise ValueError(f"Frame index {frame_reference} out of range")
        elif isinstance(frame_reference, PlaywrightElement):
            # Unwrap PlaywrightElement to get ElementHandle, then get frame
            element_handle = self._unwrap_element(frame_reference)
            self._current_frame = element_handle.content_frame()
        else:
            # Assume it's an ElementHandle representing a frame
            # Get the content_frame from the element
            self._current_frame = frame_reference.content_frame()
        return self._current_frame

    def switch_to_default_content(self):
        """
        Switch back to the default content (main page context).

        This exits any iframe/frame context and returns to the top-level page.
        """
        self._current_frame = None

    def visit_new_window(self):
        """
        Focus the window or tab the page just opened, closing it on exit.

        See HasDriverProtocol.visit_new_window. Playwright surfaces a new window
        as another Page on the same BrowserContext; expect_page() would have to
        be armed before the click, so the page that is already there is polled
        for instead.
        """
        original = self.page
        context = original.context

        def opened_page() -> Page | None:
            return next((page for page in context.pages if page is not original), None)

        def pump(seconds: float) -> None:
            # context.pages only grows while the sync driver is pumped, so the
            # poll has to sleep through Playwright rather than time.sleep.
            original.wait_for_timeout(seconds * 1000)

        try:
            new_page = wait_on(opened_page, "new window to open", timeout=self._timeout_in_ms() / 1000, sleep_=pump)
        except TimeoutAssertionError as e:
            raise PlaywrightTimeoutException(self._timeout_message("new window to open")) from e
        new_page.wait_for_load_state()
        self._visiting_page = new_page

        @contextmanager
        def _visit_new_window_context():
            try:
                yield
            finally:
                self._visiting_page = None
                new_page.close()

        return _visit_new_window_context()

    @property
    def _frame_or_page(self):
        """Get the current frame or page for operations."""
        return self._current_frame if hasattr(self, "_current_frame") and self._current_frame else self.page

    def execute_script(self, script: str, *args):
        """
        Execute JavaScript in the current browser context.

        Args:
            script: JavaScript code to execute
            *args: Arguments to pass to the script (accessible via arguments[0], arguments[1], etc.)

        Returns:
            The result of the script execution
        """
        # Playwright's evaluate() passes a single argument to the JS function
        # We need to make it look like Selenium's arguments object
        # The trick is to receive the array and make it available as 'arguments'
        wrapped_script = f"""
        (args) => {{
            const arguments = args || [];
            {script}
        }}
        """

        # Unwrap any PlaywrightElement wrappers to get ElementHandles
        unwrapped_args = [
            self._unwrap_element(arg) if isinstance(arg, (PlaywrightElement, WebElementProtocol)) else arg
            for arg in args
        ]

        if unwrapped_args:
            return self.page.evaluate(wrapped_script, unwrapped_args)
        else:
            return self.page.evaluate(wrapped_script, [])

    def set_local_storage(self, key: str, value: str) -> None:
        """
        Set a value in the browser's localStorage.

        Args:
            key: Storage key
            value: Value to store (will be JSON serialized)
        """
        self.execute_script(f"""window.localStorage.setItem("{key}", {value});""")

    def remove_local_storage(self, key: str) -> None:
        """
        Remove a key from the browser's localStorage.

        Args:
            key: Storage key to remove
        """
        self.execute_script(f"""window.localStorage.removeItem("{key}");""")

    def scroll_into_view(self, element: WebElementProtocol) -> None:
        """
        Scroll an element into view using JavaScript.

        Args:
            element: The element to scroll into view
        """
        self._scroll_into_view(self._unwrap_element(element))

    def _scroll_into_view(self, element: ElementHandle) -> None:
        """Internal implementation of scroll_into_view."""
        # Playwright has a built-in scroll_into_view_if_needed, but for consistency
        # with Selenium implementation, we'll use JavaScript
        self.execute_script('arguments[0].scrollIntoView({block: "center", inline: "nearest"});', element)

    def set_element_value(self, element: WebElementProtocol, value: str) -> None:
        """
        Set an element's value property directly using JavaScript.

        Args:
            element: The element to modify
            value: The value to set
        """
        self._set_element_value(self._unwrap_element(element), value)

    def _set_element_value(self, element: ElementHandle, value: str) -> None:
        """Internal implementation of set_element_value.

        The value is passed via ``arguments[1]`` (not interpolated into the JS
        string) so that values containing quotes or other special characters
        are handled correctly. Both ``input`` and ``change`` events are
        dispatched so that reactive frameworks (e.g. Vue) detect the change.
        """
        self.execute_script(
            "arguments[0].value = arguments[1];"
            "arguments[0].dispatchEvent(new Event('input', {bubbles: true}));"
            "arguments[0].dispatchEvent(new Event('change', {bubbles: true}));",
            element,
            value,
        )

    def execute_script_click(self, element: WebElementProtocol) -> None:
        """
        Click an element using JavaScript.

        Args:
            element: The element to click
        """
        self._execute_script_click(self._unwrap_element(element))

    def _execute_script_click(self, element: ElementHandle) -> None:
        """Internal implementation of execute_script_click."""
        self.execute_script("arguments[0].click();", element)

    def get_cookies(self) -> list[Cookie]:
        """
        Get all cookies for the current domain.

        Returns:
            List of cookie dictionaries
        """
        # Playwright stores cookies in the browser context
        # Playwright returns list[playwright._impl._api_structures.Cookie] which is
        # structurally compatible with our Cookie TypedDict but mypy sees them as
        # invariant types. This is safe because both have the same keys at runtime.
        return self.page.context.cookies()  # type: ignore[return-value]

    def fill(self, form: WebElementProtocol, info: dict) -> None:
        """
        Fill form fields with provided data.

        Args:
            form: The form element
            info: Dictionary mapping field names/IDs to values
        """
        for key, value in info.items():
            try:
                # Try by name first
                input_element = form.find_element("name", key)
            except Exception:
                # Fall back to ID
                input_element = form.find_element("id", key)
            input_element.send_keys(value)

    def click_submit(self, form: WebElementProtocol) -> None:
        """
        Click the submit button on a form.

        Args:
            form: The form element
        """
        submit_button = form.find_element("css selector", "input[type='submit']")
        submit_button.click()

    def accept_alert(self):
        """
        Return a context manager for accepting alerts.

        For Playwright, the dialog handler must be set up before the alert is triggered,
        so we set it up when entering the context.

        Usage:
            with driver.accept_alert():
                driver.click_selector("#button-that-shows-alert")
            # Alert is automatically accepted by the handler
        """

        @contextmanager
        def _accept_alert_context():
            # Set up the dialog handler before yielding
            def handle_dialog(dialog):
                dialog.accept()

            self.page.once("dialog", handle_dialog)
            try:
                yield
            finally:
                # Handler is automatically removed after one use (once())
                pass

        return _accept_alert_context()

    def prepend_timeout_message(
        self, timeout_exception: PlaywrightTimeoutException, message: str
    ) -> PlaywrightTimeoutException:
        """
        Prepend a custom message to a timeout exception.

        Args:
            timeout_exception: The original timeout exception
            message: Message to prepend

        Returns:
            New PlaywrightTimeoutException with prepended message
        """
        msg = message
        if hasattr(timeout_exception, "message") and timeout_exception.message:
            msg += f" {timeout_exception.message}"
        return PlaywrightTimeoutException(msg)

    def axe_eval(self, context: str | None = None, write_to: str | None = None) -> AxeResults:
        """
        Run axe-core accessibility tests on the current page.

        Args:
            context: Optional CSS selector to limit the scope of testing
            write_to: Optional file path to write results to

        Returns:
            AxeResults object with test results
        """
        if self.axe_skip:
            return NullAxeResults()

        # Load and inject axe-core script
        content = get_axe_script(self.axe_script_url)
        self.page.evaluate(content)

        if context is None and self._current_frame is not None:
            if isinstance(self._current_frame, Frame):
                context = f"iframe#{self._current_frame.name}"
            else:
                raise NotImplementedError("Playwright frame locators not yet supported for axe context")

        # Run axe with optional context
        # Playwright's evaluate() handles promises automatically
        if context:
            results = self.page.evaluate(f"axe.run({context!r})")
        else:
            results = self.page.evaluate("axe.run()")

        if write_to is not None:
            import json

            with open(write_to, "w") as f:
                json.dump(results, f, indent=2)

        return RealAxeResults(results)

    def save_screenshot(self, path: str) -> None:
        """
        Save a screenshot to the specified path.

        Args:
            path: File path where the screenshot should be saved
        """
        self.page.screenshot(path=path)

    def get_screenshot_as_png(self) -> bytes:
        """
        Capture a screenshot and return it as PNG bytes.

        Returns:
            PNG image data as bytes
        """
        return self.page.screenshot()

    def highlight_element(self, element: WebElementProtocol) -> AbstractContextManager[None]:
        """
        Return a context manager that draws a red border around an element.

        Args:
            element: The element to highlight

        Returns:
            Context manager restoring the previous border on exit
        """
        return self._highlight_element(self._unwrap_element(element))

    def _highlight_element(self, element: ElementHandle) -> AbstractContextManager[None]:
        """Internal implementation of highlight_element."""

        @contextmanager
        def _highlight_context():
            original_border = self.execute_script("return arguments[0].style.border;", element)
            try:
                self.execute_script("arguments[0].style.border = '3px solid red';", element)
                yield
            finally:
                self.execute_script("arguments[0].style.border = arguments[1];", element, original_border)

        return _highlight_context()

    def close(self) -> None:
        """Cleanup the current browser tab/page."""
        try:
            # A recorded video is only written out when the page's context closes.
            self._playwright_resources.page.context.close()
        finally:
            self._playwright_resources.browser.close()

    def quit(self) -> None:
        """
        Clean up and close the driver/browser.

        This closes all windows/tabs and releases all system resources.
        The driver cannot be used after calling this method.

        ``browser.close()`` can raise — in CI we've seen it time out or hit
        target-detached errors — and if the exception escapes before
        ``playwright.stop()`` runs, the per-instance asyncio loop is left
        registered as "running" on the main thread. Every subsequent test's
        ``sync_playwright().__enter__`` then refuses to start with "Playwright
        Sync API inside the asyncio loop", cascading the whole shard into
        errors. Always tear down the Playwright instance even if the browser
        close failed.
        """
        try:
            self.close()
        finally:
            try:
                self._playwright_resources.playwright.stop()
            except Exception:
                logger.exception("Error stopping Playwright instance during quit()")


__all__ = (
    "HasPlaywrightDriver",
    "PlaywrightResources",
    "PlaywrightTimeoutException",
)
