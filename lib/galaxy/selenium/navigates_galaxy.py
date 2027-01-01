"""A mixin that extends a HasDriver class with Galaxy-specific utilities.

Implementer must provide a self.build_url method to target Galaxy.
"""

import collections
import contextlib
import json
import random
import string
import time
from abc import abstractmethod
from collections.abc import (
    Callable,
    Iterator,
)
from dataclasses import (
    dataclass,
    field,
)
from functools import (
    partial,
    wraps,
)
from typing import (
    Any,
    cast,
    Literal,
    NamedTuple,
    Protocol,
    TYPE_CHECKING,
    TypeVar,
)
from urllib.parse import (
    quote,
    urlencode,
    urljoin,
)

import yaml
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from typing_extensions import ParamSpec

from .keys import Key
from .selenium_keys import (
    SELENIUM_KEY_TO_PLAYWRIGHT,
    SELENIUM_MODIFIERS,
)

if TYPE_CHECKING:
    from selenium.webdriver.remote.webdriver import WebDriver

    from .has_playwright_driver import HasPlaywrightDriver

from galaxy.navigation.components import (
    Component,
    HasText,
    Target,
)
from galaxy.navigation.data import load_root_component
from galaxy.util import (
    DEFAULT_SOCKET_TIMEOUT,
    requests,
)
from galaxy.util.wait import (
    TimeoutAssertionError,
    wait_on,
)
from .clipboard import (
    ClipboardCapture,
    RecordedClipboard,
)
from .clipping import is_fully_clipped
from .has_driver import (
    exception_indicates_click_intercepted,
    exception_indicates_not_clickable,
    exception_indicates_playwright_timeout,
    exception_indicates_stale_element,
    SeleniumTimeoutException,
)
from .has_driver_proxy import HasDriverProxy
from .smart_components import (
    SmartComponent,
    SmartTarget,
)
from .tool_form import (
    tool_form_parameters_from_build,
    ToolFormParameter,
)
from .tool_form_filler import ToolFormFiller
from .web_element_protocol import WebElementProtocol

P = ParamSpec("P")
T = TypeVar("T")
ExceptionCheck = Callable[[Exception], bool]

# Test case data
DEFAULT_PASSWORD = "123456"

RETRY_DURING_TRANSITIONS_SLEEP_DEFAULT = 0.1
RETRY_DURING_TRANSITIONS_ATTEMPTS_DEFAULT = 10

GALAXY_MAIN_FRAME_ID = "galaxy_main"
GALAXY_VISUALIZATION_FRAME_ID = "galaxy_visualization"

WaitType = collections.namedtuple("WaitType", ["name", "default_length"])
EditorNodeReference = int | str  # order_index (int, from 0; changes on save) or label (str)
EditorTerminalReference = str | tuple[EditorNodeReference, str]  # "label#terminal" or (node, terminal)


def css_attribute_value(value: str) -> str:
    """Escape ``value`` for use inside a single-quoted CSS attribute selector."""
    return value.replace("\\", "\\\\").replace("'", "\\'")


class HistoryEntry(NamedTuple):
    id: str
    hid: str
    history_content_type: str


class FormField(NamedTuple):
    name: str
    label: str
    value: str


# Default wait times should make sense for a development server under low
# load. Wait times for production servers can be scaled up with a multiplier.
class WAIT_TYPES:
    # Rendering a form and registering callbacks, etc...
    UX_RENDER = WaitType("ux_render", 1)
    # Fade in, fade out, etc...
    UX_TRANSITION = WaitType("ux_transition", 5)
    # Toastr popup and dismissal, etc...
    UX_POPUP = WaitType("ux_popup", 15)
    # Creating a new history and loading it into the panel.
    DATABASE_OPERATION = WaitType("database_operation", 10)
    # Wait time for jobs to complete in default environment.
    JOB_COMPLETION = WaitType("job_completion", 45)
    # Wait time for a GIE to spawn.
    GIE_SPAWN = WaitType("gie_spawn", 30)
    # Wait time for toolshed search
    SHED_SEARCH = WaitType("shed_search", 30)
    # Wait time for repository installation
    REPO_INSTALL = WaitType("repo_install", 60)
    # History Polling Duration
    HISTORY_POLL = WaitType("history_poll", 3)


def galaxy_timeout_handler(timeout_multiplier: float = 1):

    def callback(wait_type: WaitType | None = None) -> float:
        if wait_type is None:
            wait_type = DEFAULT_WAIT_TYPE
        return wait_type.default_length * timeout_multiplier

    return callback


# Choose a moderate wait type for operations that don't specify a type.
DEFAULT_WAIT_TYPE = WAIT_TYPES.DATABASE_OPERATION


class TourCallbackProtocol(Protocol):
    def handle_step(self, step: dict[str, Any], step_index: int, element: WebElementProtocol | None = None) -> None:
        """Handle a tour step once it has been reached.

        ``element`` is the step's target, or None for a step that names neither an
        ``element`` selector nor a ``component``.
        """
        ...


class NullTourCallback(TourCallbackProtocol):
    def handle_step(self, step: dict[str, Any], step_index: int, element: WebElementProtocol | None = None) -> None:
        pass


def exception_seems_to_indicate_transition(e: Exception) -> bool:
    """True if exception seems to indicate the page state is transitioning.

    Galaxy features many different transition effects that change the page state over time.
    These transitions make it slightly more difficult to test Galaxy because atomic input
    actions take an indeterminate amount of time to be reflected on the screen. This method
    takes a Selenium assertion and tries to infer if such a transition could be the root
    cause of the exception. The methods that follow use it to allow retrying actions during
    transitions.

    Currently the kinds of exceptions that we say may indicate a transition are
    StaleElement exceptions (a DOM element grabbed at one step is no longer available),
    "not clickable" exceptions (so perhaps a popup modal is blocking a click), and
    Playwright TimeoutErrors (element not yet present/visible during a transition).
    """
    return (
        exception_indicates_stale_element(e)
        or exception_indicates_not_clickable(e)
        or exception_indicates_click_intercepted(e)
        or exception_indicates_playwright_timeout(e)
    )


def retry_call_during_transitions(
    f: Callable[[], T],
    attempts: int = RETRY_DURING_TRANSITIONS_ATTEMPTS_DEFAULT,
    sleep: float = RETRY_DURING_TRANSITIONS_SLEEP_DEFAULT,
    exception_check: ExceptionCheck = exception_seems_to_indicate_transition,
) -> T:
    previous_attempts = 0
    playwright_timeouts = 0
    while True:
        try:
            return f()
        except Exception as e:
            if previous_attempts > attempts:
                raise

            if not exception_check(e):
                raise

            # A Playwright timeout already spent a whole action timeout retrying; allow one more.
            if exception_indicates_playwright_timeout(e):
                playwright_timeouts += 1
                if playwright_timeouts > 1:
                    raise

            time.sleep(sleep)
            previous_attempts += 1


def retry_during_transitions(
    f: Callable[P, T],
    attempts: int = RETRY_DURING_TRANSITIONS_ATTEMPTS_DEFAULT,
    sleep: float = RETRY_DURING_TRANSITIONS_SLEEP_DEFAULT,
    exception_check: ExceptionCheck = exception_seems_to_indicate_transition,
) -> Callable[P, T]:
    @wraps(f)
    def _retry(*args: P.args, **kwds: P.kwargs) -> T:
        return retry_call_during_transitions(
            partial(f, *args, **kwds), attempts=attempts, sleep=sleep, exception_check=exception_check
        )

    return _retry


def retry_index_during_transitions():

    def exception_check(e):
        return exception_seems_to_indicate_transition(e) or isinstance(e, IndexError)

    return partial(retry_during_transitions, exception_check=exception_check)


def edit_details(f, scope=".history-index"):
    """Open the editor, run the edits, hit the save button"""

    @wraps(f)
    def func_wrapper(self, *args, **kwds):
        # open editor
        self.open_history_editor(scope=scope)
        # run edits
        result = f(self, *args, **kwds)
        # save edits
        self.history_click_editor_save()
        return result

    return func_wrapper


@dataclass
class ConfigTemplateParameter:
    form_element_type: Literal["string", "boolean", "integer"]
    name: str
    value: Any


@dataclass
class FileSourceInstance:
    template_id: str
    name: str
    description: str | None
    parameters: list[ConfigTemplateParameter] = field(default_factory=list)


@dataclass
class ObjectStoreInstance:
    template_id: str
    name: str
    description: str | None
    parameters: list[ConfigTemplateParameter] = field(default_factory=list)


@dataclass
class ColumnDefinition:
    name: str
    description: str
    # I wish these were set by value instead of by text in the text box but this is how select_set_value seems to work
    type: Literal["Text", "Integer", "Element Identifier"] = "Text"
    optional: bool = False
    default_value: str | None = None


def galaxy_url(base: str, path: str = "") -> str:
    """``path``, with or without a leading ``/``, under the Galaxy at ``base``, keeping a prefix such as ``/galaxy``."""
    return urljoin(base.rstrip("/") + "/", path.lstrip("/")) if path else base


def workflow_search_term(name: str) -> str:
    """The longest part of ``name`` free of ``:``, which the workflow list's search reads as ``key:value``."""
    return max((part.strip() for part in name.split(":")), key=len)


class NavigatesGalaxy(HasDriverProxy[WaitType]):
    """Class with helpers methods for driving components of the Galaxy interface.

    In most cases, methods for interacting with Galaxy components that appear in
    multiple tests or applications should be refactored into this class for now.
    Keep in mind that this class is used outside the context of ``TestCase`` s as
    well - so some methods more explicitly related to test data or assertion checking
    may make more sense in SeleniumTestCase for instance.

    Some day this class will likely be split up into smaller mixins for particular
    components of Galaxy, but until that day the best practice is to prefix methods
    for driving or querying the interface with the name of the component or page
    the method operates on. These serve as pseudo-namespaces until we decompose this
    class. For instance, the method for clicking an option in the workflow editor is
    workflow_editor_click_option instead of click_workflow_editor_option.
    """

    @property
    def driver(self) -> "WebDriver":
        """
        Access the underlying Selenium WebDriver.

        This property provides direct access to the Selenium driver when using
        the Selenium backend. For Playwright backend, this raises NotImplementedError.

        Returns:
            WebDriver: The Selenium WebDriver instance

        Raises:
            NotImplementedError: If using Playwright backend
        """
        if self._driver_impl.backend_type == "selenium":
            # Safe to access driver attribute when backend is Selenium
            return self._driver_impl.driver  # type: ignore[attr-defined]
        else:
            raise NotImplementedError("Functionality cannot be run with Playwright yet.")

    @property
    def page(self):
        """
        Access the underlying Playwright Page.

        This property provides direct access to the Playwright page when using
        the Playwright backend. For Selenium backend, this raises NotImplementedError.

        Returns:
            Page: The Playwright Page instance

        Raises:
            NotImplementedError: If using Selenium backend
        """
        if self._driver_impl.backend_type == "playwright":
            return cast("HasPlaywrightDriver", self._driver_impl).page
        else:
            raise NotImplementedError("Functionality cannot be run with Selenium yet.")

    @abstractmethod
    def build_url(self, url: str, for_selenium: bool = True) -> str:
        """Build URL to the target Galaxy."""

    @abstractmethod
    def screenshot(self, label: str) -> None:
        """Take a screenshot of the current browser with the specified label."""

    def screenshot_if(self, label: str | None) -> str | None:
        target = None
        if label:
            target = self.screenshot(label)
        return target

    default_password = DEFAULT_PASSWORD
    wait_types = WAIT_TYPES
    # set to True to reload each invocation (good for interactive test building)
    _interactive_components: bool = False
    _root_component: Component = load_root_component()

    def get(self, url: str = ""):
        """Expand supplied relative URL and navigate to page using Selenium driver."""
        full_url = self.build_url(url)
        return self.navigate_to(full_url)

    @property
    def navigation(self) -> Component:
        if self._interactive_components:
            return load_root_component()
        else:
            return self._root_component

    @property
    def components(self) -> SmartComponent:
        """Fetch root component describing the Galaxy DOM."""
        return SmartComponent(self.navigation, self)

    def wait_length(self, wait_type: WaitType) -> float:
        """Return the wait time specified by wait_type after applying `timeout_multipler`.

        `timeout_multiplier` is used in production CI tests to reduce transient failures
        in a uniform way across test suites to expand waiting.
        """
        return self.timeout_handler(wait_type)

    def sleep_for(self, wait_type: WaitType) -> None:
        """Sleep on the Python client side for the specified wait_type.

        This method uses `wait_length` to apply any `timeout_multiplier`.
        """
        self.sleep_for_seconds(self.wait_length(wait_type))

    def sleep_for_seconds(self, duration: float) -> None:
        """Sleep in the local thread for specified number of seconds.

        Ideally, we would be sleeping on the Selenium server instead of in the local client
        (e.g. test) thread.
        """
        time.sleep(duration)

    def home(self) -> None:
        """Return to root Galaxy page and wait for some basic widgets to appear."""
        self.get()
        try:
            self.wait_for_masthead()
        except SeleniumTimeoutException as e:
            raise ClientBuildException(e)

    def wait_for_masthead(self):
        self.components.masthead._.wait_for_visible()

    def go_to_workflow_landing(self, uuid: str, public: Literal["false", "true"], client_secret: str | None):
        path = f"workflow_landings/{uuid}?public={public}"
        if client_secret:
            path = f"{path}&client_secret={client_secret}"
        self.navigate_to(self.build_url(path))
        self.components.workflow_run.run_workflow.wait_for_visible()

    def go_to_tool_landing(
        self, uuid: str, public: Literal["false", "true"] = "true", client_secret: str | None = None
    ):
        path = f"tool_landings/{uuid}?public={public}"
        if client_secret:
            path = f"{path}&client_secret={client_secret}"
        self.navigate_to(self.build_url(path))

    def go_to_trs_search(self) -> None:
        self.navigate_to(self.build_url("workflows/trs_import"))
        self.components.masthead._.wait_for_visible()
        # The wizard auto-navigates to TRS method selection on mount
        # Clicking the "Search workflow registries" card auto-navigates to the search form
        self.components.workflows.import_trs_search_link.wait_for_and_click()

    def go_to_trs_by_id(self) -> None:
        self.navigate_to(self.build_url("workflows/trs_import"))
        self.components.masthead._.wait_for_visible()
        # The wizard auto-navigates to TRS method selection on mount
        # Clicking the TRS ID card auto-navigates to the TRS ID form
        self.components.workflows.import_trs_id_link.wait_for_and_click()

    def go_to_trs_by_url(self) -> None:
        self.navigate_to(self.build_url("workflows/trs_import"))
        self.components.masthead._.wait_for_visible()
        # The wizard auto-navigates to TRS method selection on mount
        # Clicking the TRS URL card auto-navigates to the TRS URL form
        self.components.workflows.import_trs_url_link.wait_for_and_click()
        # Wait for the URL input to be visible after wizard auto-navigates to the form
        self.components.trs_import.url_input.wait_for_visible()

    def go_to_workflow_sharing(self, workflow_id: str) -> None:
        self.navigate_to(self.build_url(f"workflows/sharing?id={workflow_id}"))

    def go_to_workflow_export(self, workflow_id: str) -> None:
        self.navigate_to(self.build_url(f"workflows/export?id={workflow_id}"))

    def go_to_page_sharing(self, page_id: str) -> None:
        self.navigate_to(self.build_url(f"pages/sharing?id={page_id}"))

    def go_to_history_sharing(self, history_id: str) -> None:
        self.navigate_to(self.build_url(f"histories/sharing?id={history_id}"))

    def go_to_collection_sheet(self, collection_id: str) -> None:
        self.navigate_to(self.build_url(f"collection/{collection_id}/sheet"))
        self.components.collection_sheet._.wait_for_present()

    def make_history_private(self):
        self.click_history_option_sharing()
        sharing = self.components.histories.sharing
        sharing.tab_make_private.wait_for_and_click()
        sharing.make_private.wait_for_and_click()

    def go_to_import_zip(self) -> None:
        self.navigate_to(self.build_url("import/zip"))
        self.components.masthead._.wait_for_visible()

    def switch_to_main_panel(self):
        self.switch_to_frame(GALAXY_MAIN_FRAME_ID)

    @contextlib.contextmanager
    def local_storage(self, key: str, value: float | str):
        """Method decorator to modify localStorage for the scope of the supplied context."""
        self.set_local_storage(key, value)
        try:
            yield
        finally:
            self.remove_local_storage(key)

    @contextlib.contextmanager
    def capture_clipboard(self) -> Iterator[ClipboardCapture]:
        """Record text the page copies to the clipboard for the scope of the context.

        Usage:
            with self.capture_clipboard() as clipboard:
                copy_button.wait_for_and_click()
                assert clipboard.wait_for_text() == expected_text
        """
        timeout = self.wait_length(WAIT_TYPES.UX_TRANSITION)
        with RecordedClipboard(self.execute_script, timeout) as clipboard:
            yield clipboard

    @contextlib.contextmanager
    def in_frame(self, frame_reference: str | int | Any = "frame"):
        """Context manager to operate within the context of an iframe."""
        try:
            self.switch_to_frame(frame_reference)
            yield
        finally:
            self.switch_to_default_content()

    @contextlib.contextmanager
    def main_panel(self):
        """Decorator to operate within the context of Galaxy's main frame."""
        with self.in_frame(GALAXY_MAIN_FRAME_ID):
            yield

    @contextlib.contextmanager
    def visualization_panel(self):
        """Decorator to operate within the context of Galaxy's visualization frame."""
        with self.in_frame(GALAXY_VISUALIZATION_FRAME_ID):
            yield

    def api_get(self, endpoint, data=None, raw=False):
        data = data or {}
        full_url = self.build_url(f"api/{endpoint}", for_selenium=False)
        response = requests.get(
            full_url, data=data, cookies=self.selenium_to_requests_cookies(), timeout=DEFAULT_SOCKET_TIMEOUT
        )
        return self._handle_response(response, raw)

    def api_post(self, endpoint, data=None):
        data = data or {}
        full_url = self.build_url(f"api/{endpoint}", for_selenium=False)
        response = requests.post(
            full_url, data=data, cookies=self.selenium_to_requests_cookies(), timeout=DEFAULT_SOCKET_TIMEOUT
        )
        return response.json()

    def api_delete(self, endpoint, raw=False):
        full_url = self.build_url(f"api/{endpoint}", for_selenium=False)
        response = requests.delete(
            full_url, cookies=self.selenium_to_requests_cookies(), timeout=DEFAULT_SOCKET_TIMEOUT
        )
        return self._handle_response(response, raw)

    def _handle_response(self, response: requests.Response, raw: bool = False):
        if raw:
            return response
        else:
            return response.json() if response.content else None

    def get_galaxy_session(self):
        for cookie in self.get_cookies():
            if cookie["name"] == "galaxysession":
                return cookie["value"]

    def selenium_to_requests_cookies(self):
        return {"galaxysession": self.get_galaxy_session()}

    def history_panel_name_element(self):
        component = self.history_element("name display")
        return component.wait_for_present()

    @retry_during_transitions
    def history_panel_name(self):
        return self.history_panel_name_element().text

    def history_panel_collection_rename(self, hid: int, new_name: str, assert_old_name: str | None = None):
        self.history_panel_rename(new_name)

    def history_panel_expand_collection(self, collection_hid: int) -> SmartComponent:
        self.history_panel_click_item_title(collection_hid)
        collection_view = self.components.history_panel.collection_view
        collection_view._.wait_for_present()
        return collection_view

    def history_panel_collection_name_element(self):
        title_element = self.history_element("name display").wait_for_present()
        return title_element

    def make_accessible_and_publishable(self):
        self.components.histories.sharing.make_accessible.wait_for_and_click()
        self.components.histories.sharing.make_publishable.wait_for_and_click()

    def history_contents(self, history_id=None, view="summary", datasets_only=True):
        if history_id is None:
            history_id = self.current_history_id()
        histories = self.api_get("histories?keys=id")
        if history_id not in [h["id"] for h in histories]:
            return {}
        if datasets_only:
            endpoint = f"histories/{history_id}/contents?view={view}"
        else:
            endpoint = f"histories/{history_id}?view={view}"
        return self.api_get(endpoint)

    def history_collection_names(self, history_id: str) -> list[str]:
        """Names of the collections in ``history_id``."""
        response = self.api_get(f"histories/{history_id}/contents?type=dataset_collection", raw=True)
        response.raise_for_status()
        return [item["name"] for item in response.json()]

    def current_history(self) -> dict[str, Any]:
        full_url = self.build_url("history/current_history_json", for_selenium=False)
        response = requests.get(full_url, cookies=self.selenium_to_requests_cookies(), timeout=DEFAULT_SOCKET_TIMEOUT)
        return response.json()

    def current_history_id(self) -> str:
        return self.current_history()["id"]

    def wait_for_current_history_id(self, history_id: str):
        """Wait until ``history_id`` is the user's current history."""
        self._wait_on(
            lambda: self.current_history_id() == history_id,
            f"history [{history_id}] to become current",
            wait_type=WAIT_TYPES.DATABASE_OPERATION,
        )

    def current_history_publish(self):
        self.click_history_option_sharing()
        self.make_accessible_and_publishable()

    def latest_history_entry(self):
        entry_dict = self._latest_history_item()
        if entry_dict is None:
            return None
        else:
            return HistoryEntry(
                id=entry_dict["id"],
                hid=entry_dict["hid"],
                history_content_type=entry_dict["history_content_type"],
            )

    def latest_history_item(self) -> dict[str, Any]:
        return_value = self._latest_history_item()
        assert return_value, "Attempted to get latest history item on empty history."
        return return_value

    def _latest_history_item(self) -> dict[str, Any] | None:
        history_contents = self.history_contents()
        if len(history_contents) > 0:
            entry_dict = history_contents[-1]
            return entry_dict
        else:
            return None

    def wait_for_history(self, assert_ok=True):
        def history_becomes_terminal(driver=None):
            current_history_id = self.current_history_id()
            history = self.api_get(f"histories/{current_history_id}?keys=state,contents_active")
            state = history["state"]
            # On Postgres a new item's hid is committed before its row; in between,
            # the history reports "ok" with no contents at all.
            if state in ["running", "queued", "new", "ready"] or not any(history["contents_active"].values()):
                return None
            return state

        final_state = self._wait_on_custom(
            history_becomes_terminal, "history to become terminal", wait_type=WAIT_TYPES.JOB_COMPLETION
        )
        if assert_ok:
            assert final_state == "ok", final_state
        return final_state

    def history_panel_create_new_with_name(self, name):
        """Create a new current history and wait until it is named ``name``."""
        self.history_panel_create_new()
        self.history_panel_rename(name)

        # A rename typed while the panel is still swapping histories is dropped silently,
        # leaving "Unnamed history" behind to fail a name lookup in some later test.
        def renamed(driver=None):
            return True if self.current_history()["name"] == name else None

        self._wait_on(renamed, f"current history name to become [{name}]", wait_type=WAIT_TYPES.DATABASE_OPERATION)

    def history_selector_modal_select(self, history_id: str):
        """Pick ``history_id`` in the open history selector modal and wait for it to close."""
        self.components.history_selector_modal.item(history_id=history_id).wait_for_and_click()
        self.components.history_selector_modal._.wait_for_absent_or_hidden()

    def history_panel_switch_to(self, history_id: str):
        """Make ``history_id`` current via the history panel's Switch to history modal."""
        self.components.history_panel.switch_history_button.wait_for_and_click()
        self.history_selector_modal_select(history_id)
        self._wait_on(
            lambda driver=None: True if self.current_history_id() == history_id else None,
            f"history {history_id} to become current",
            wait_type=WAIT_TYPES.DATABASE_OPERATION,
        )

    def history_panel_create_new(self):
        """Click create new and wait for the new history to become the current one."""
        previous_history_id = self.current_history_id()
        self.history_click_create_new()

        # Callers act on whichever history is current, so wait for the switch rather than
        # trusting a fixed render delay.
        def switched(driver=None):
            return True if self.current_history_id() != previous_history_id else None

        self._wait_on(
            switched, "current history to switch to the newly created history", wait_type=WAIT_TYPES.DATABASE_OPERATION
        )
        self.sleep_for(WAIT_TYPES.UX_RENDER)

    def history_panel_wait_for_hid_ok(self, hid, allowed_force_refreshes=0):
        return self.history_panel_wait_for_hid_state(hid, "ok", allowed_force_refreshes=allowed_force_refreshes)

    def history_panel_wait_for_hid_deferred(self, hid, allowed_force_refreshes=0):
        return self.history_panel_wait_for_hid_state(hid, "deferred", allowed_force_refreshes=allowed_force_refreshes)

    def wait_for_hid_ok_and_open_details(self, hid):
        self.history_panel_wait_for_hid_ok(hid, allowed_force_refreshes=1)
        self.history_panel_click_item_title(hid=hid)
        self.history_panel_item_view_dataset_details(hid)

    def history_panel_item_component(self, history_item=None, hid=None, multi_history_panel=False):
        assert hid
        return self.content_item_by_attributes(hid=hid, multi_history_panel=multi_history_panel)

    def _wait_on(
        self,
        f,
        on_str: str | None = None,
        timeout: float | None = None,
        wait_type: WaitType = WAIT_TYPES.JOB_COMPLETION,
    ):
        if timeout is None:
            timeout = self.wait_length(wait_type=wait_type)
        # Keep polling on any falsy result, like Selenium's WebDriverWait; wait_on alone
        # stops on anything but None, so a condition returning False would not wait at all.
        return wait_on(lambda: f() or None, on_str or "custom wait", timeout)

    def history_wait_for_new_collection(self, after_hid: int) -> dict[str, Any]:
        """Wait for a collection with a hid above ``after_hid`` in the current history; return the newest."""

        def new_collection():
            collections = [
                item
                for item in self.history_contents()
                if item["history_content_type"] == "dataset_collection" and item["hid"] > after_hid
            ]
            return collections[-1] if collections else None

        return self._wait_on(new_collection, f"a collection after hid {after_hid}")

    def wait_for_history_to_have_hid(self, history_id, hid):
        def get_hids():
            contents = self.api_get(f"histories/{history_id}/contents")
            if contents and isinstance(contents, dict) and "err_msg" in contents:
                raise Exception(f"Error getting history contents: {contents['err_msg']}")
            if not isinstance(contents, list):
                raise Exception(f"Expected list of contents, got {type(contents)} for {contents}")
            return [d["hid"] for d in contents]

        # Return None, not False, while the hid is missing: the Playwright backend polls
        # until the condition is not None, so a False would end the wait on the first poll.
        def history_has_hid(driver=None):
            return True if hid in get_hids() else None

        try:
            self._wait_on_custom(
                history_has_hid, f"history {history_id} to have hid {hid}", wait_type=WAIT_TYPES.JOB_COMPLETION
            )
        except (SeleniumTimeoutException, TimeoutAssertionError) as e:
            hids = get_hids()
            message = f"Timeout waiting for history {history_id} to have hid {hid} - have hids {hids}"
            raise self.prepend_timeout_message(e, message)

    def history_panel_wait_for_hid_visible(self, hid, allowed_force_refreshes=0, multi_history_panel=False):
        current_history_id = self.current_history_id()
        self.wait_for_history_to_have_hid(current_history_id, hid)
        # TODO: just use HID and stop resolving history_item -or- place history item in DOM.
        # I think Mason thought the first was cleaner based on recent changes, but I think duplicated
        # HIDs due to conversions and such make using the actual history item ID more robust.
        history_item = self.hid_to_history_item(hid, current_history_id=current_history_id)
        history_item_selector = self.history_panel_item_component(
            history_item, hid=hid, multi_history_panel=multi_history_panel
        )
        try:
            self.history_item_wait_for(history_item_selector, allowed_force_refreshes)
        except SeleniumTimeoutException as e:
            selector = self.navigation.history_panel.selectors.contents
            contents_elements = self.find_elements(selector)
            div_ids = [f"#{d.get_attribute('id')}" for d in contents_elements]
            template = "Failed waiting on history item %d to become visible, visible datasets include [%s]."
            message = template % (hid, ",".join(div_ids))
            raise self.prepend_timeout_message(e, message)
        return history_item_selector

    def hid_to_history_item(self, hid, current_history_id=None):
        if current_history_id is None:
            current_history_id = self.current_history_id()
        contents = self.api_get(f"histories/{current_history_id}/contents", raw=True)
        if contents.status_code != 200:
            raise Exception(
                f"Error getting history contents when searching for hid {hid}: {contents.status_code} {contents.content}"
            )
        contents_json = contents.json()
        matching_history_items = [d for d in contents_json if d["hid"] == hid]
        if len(matching_history_items) == 0:
            raise Exception(f"Failed to find hid {hid} in history {current_history_id} contents: {contents}.")
        history_item = matching_history_items[0]
        return history_item

    def history_item_wait_for(self, history_item_selector, allowed_force_refreshes):
        attempt = 0
        while True:
            try:
                rval = self.wait_for_visible(history_item_selector, wait_type=WAIT_TYPES.JOB_COMPLETION)
                break
            except SeleniumTimeoutException:
                if attempt >= allowed_force_refreshes:
                    raise

            attempt += 1
            self.history_panel_refresh_click()
        return rval

    def history_panel_wait_for_history_loaded(self):
        # Verify that the history has been loaded and is empty.
        self.wait_for_visible(
            self.navigation.history_panel.selectors.empty_message, wait_type=WAIT_TYPES.DATABASE_OPERATION
        )

    def history_panel_wait_for_hid_hidden(self, hid, multi_history_panel=False):
        history_item_selector = self.history_panel_item_component(hid=hid, multi_history_panel=multi_history_panel)
        self.wait_for_absent_or_hidden(history_item_selector, wait_type=WAIT_TYPES.JOB_COMPLETION)
        return history_item_selector

    def history_panel_wait_for_hid_state(self, hid, state, allowed_force_refreshes=0, multi_history_panel=False):
        history_item_selector = self.history_panel_wait_for_hid_visible(
            hid, allowed_force_refreshes=allowed_force_refreshes, multi_history_panel=multi_history_panel
        )
        history_item_selector_state = self.content_item_by_attributes(
            hid=hid, state=state, multi_history_panel=multi_history_panel
        )
        try:
            self.history_item_wait_for(history_item_selector_state, allowed_force_refreshes)
        except SeleniumTimeoutException as e:
            history_item = self.wait_for_visible(history_item_selector)
            current_state = "UNKNOWN"
            raw_class_str = history_item.get_attribute("class") or ""
            classes = raw_class_str.split(" ")
            for clazz in classes:
                if clazz.startswith("state-"):
                    current_state = clazz[len("state-") :]
            template = "Failed waiting on history item %d state to change to [%s] current state [%s]. "
            message = template % (hid, state, current_state)
            raise self.prepend_timeout_message(e, message)
        return history_item_selector_state

    def history_panel_wait_for_hid_datatype(self, hid: int, datatype: str):
        datatype_component = self.history_panel_item_component(hid=hid).datatype
        self._wait_on(lambda: datatype_component.wait_for_text() == datatype, f"hid {hid} datatype to be [{datatype}]")

    def history_panel_wait_for_hid_dbkey(self, hid: int, dbkey: str):
        dbkey_component = self.history_panel_item_component(hid=hid).dbkey
        self._wait_on(lambda: dbkey_component.wait_for_text() == dbkey, f"hid {hid} dbkey to be [{dbkey}]")

    def history_panel_wait_for_and_select(self, hids: list[int]):
        """
        Waits for uploads to pass through queued, running, ok. Not all the states are not guaranteed
        depending on how fast the upload goes compared to the history polling updates, it might just
        skip to the end for a really fast upload
        """
        for hid in hids:
            self.history_panel_wait_for_hid_ok(hid)
        self.history_panel_multi_operations_show()
        for hid in hids:
            self.history_panel_muli_operation_select_hid(hid)

    @retry_during_transitions
    def get_grid_entry_names(self, selector):
        self.sleep_for(self.wait_types.UX_RENDER)
        names = []
        grid = self.wait_for_selector(selector)
        for row in grid.find_elements(By.TAG_NAME, "tr"):
            td = row.find_elements(By.TAG_NAME, "td")
            name = td[1].text if td[0].text == "" else td[0].text
            names.append(name)
        return names

    def select_grid_operation(self, item_name, option_label):
        target_item = None
        grid = self.components.grids.body.wait_for_visible()
        for row in grid.find_elements(By.TAG_NAME, "tr"):
            for name_column in range(2):
                name_cell = row.find_elements(By.TAG_NAME, "td")[name_column]
                if item_name in name_cell.text:
                    target_item = name_cell
                    break
            if target_item is not None:
                break

        if target_item is None:
            raise AssertionError(f"Failed to find item with name [{item_name}]")

        popup_menu_button = target_item.find_element(By.CSS_SELECTOR, "button")
        popup_menu_button.click()
        popup_option = target_item.find_element(
            By.CSS_SELECTOR, f"[data-description='grid operation {option_label.lower()}']"
        )
        popup_option.click()

    def select_history_card_operation(self, card_name, action_selector, is_in_extra=False):
        target_card = self.get_history_card(card_name)

        if is_in_extra:
            # Bootstrap-vue keeps menu items in the DOM for every card, so look up the item
            # within target_card and wait for its dropdown to open before clicking it.
            target_card.find_element(By.CSS_SELECTOR, '[id^="g-card-extra-actions-history-"]').click()
            action_element = target_card.find_element(By.CSS_SELECTOR, action_selector)
            self._wait_on(
                lambda *_: True if action_element.is_displayed() else None,
                f"history card action [{action_selector}] to be displayed",
                wait_type=self.wait_types.UX_TRANSITION,
            )
            action_element.click()
            return

        action_element = target_card.find_element(By.CSS_SELECTOR, action_selector)
        # Hover over parent card first to activate hover state in headless mode
        self.hover(target_card)
        self.move_to_and_click(action_element)

    def edit_dataset_dbkey(self, dbkey_text):
        # precondition: need to be on the dataset edit component
        self.components.edit_dataset_attributes.dbkey_dropdown.wait_for_and_click()
        # choose database option from 'Database/Build' dropdown, that equals to dbkey_text
        self.components.edit_dataset_attributes.dbkey_dropdown_results.dbkey_dropdown_option(
            dbkey_text=dbkey_text
        ).wait_for_and_click()
        self.components.edit_dataset_attributes.save_button.wait_for_and_click()

    def edit_dataset_attribute_fields(self) -> list[FormField]:
        """On the dataset edit view, return the General tab's visible fields."""
        edit = self.components.edit_dataset_attributes
        edit.name_input.wait_for_visible()
        return [
            FormField(
                field.get_attribute("data-name") or "",
                field.get_attribute("data-label") or "",
                self.form_field_value(field),
            )
            for field in edit.attribute_field.all()
            if field.is_displayed()
        ]

    def edit_dataset_permission_roles(self) -> dict[str, list[str]]:
        """On the dataset edit view, open the Permissions tab; return its ``manage`` and ``access`` role names."""
        edit = self.components.edit_dataset_attributes
        edit.permissions_tab.wait_for_and_click()
        edit.permission_field(permission="DATASET_ACCESS").wait_for_visible()
        fields = {"manage": "DATASET_MANAGE_PERMISSIONS", "access": "DATASET_ACCESS"}
        return {
            key: [tag.text for tag in edit.permission_roles(permission=field).all()] for key, field in fields.items()
        }

    def edit_dataset_datatype(self, datatype: str):
        """On the dataset edit view, pick ``datatype`` as New Type on the Datatypes tab and Save."""
        edit = self.components.edit_dataset_attributes
        edit.datatypes_tab.wait_for_and_click()
        self.select_set_value(edit.datatype_dropdown, datatype)
        edit.datatype_save_button.wait_for_and_click()

    def edit_dataset_convert(self, datatype: str):
        """On the dataset edit view, pick ``datatype`` as Target datatype on the Datatypes tab and Create Dataset."""
        edit = self.components.edit_dataset_attributes
        edit.datatypes_tab.wait_for_and_click()
        # Options are labelled "csv (using 'Convert tabular to CSV')", so pick by value, not by text.
        edit.conversion_dropdown.wait_for_and_click()
        edit.conversion_option(datatype=datatype).wait_for_and_click()
        edit.convert_button.wait_for_and_click()

    def get_history_card(self, card_name):
        card_list = self.components.histories.history_cards.all()
        for card in card_list:
            if card_name in card.text:
                return card
        raise AssertionError(f"Failed to find card with name [{card_name}]")

    def get_history_titles(self, n_expected_histories):
        names = []

        if n_expected_histories:
            self.wait_for_selector(".history-card-list")

            history_names = self.components.histories.history_card_title.all()

            for hn in history_names:
                if hn.text.strip():
                    names.append(hn.text.strip())
        else:
            self.wait_for_selector("#no-history-found")

        return names

    def select_grid_cell(self, grid_name, item_name, column_index=3):
        cell = None
        grid = self.wait_for_selector(f"{grid_name} table")
        for row in grid.find_elements(By.TAG_NAME, "tr"):
            td = row.find_elements(By.TAG_NAME, "td")
            print(td[0].text)
            print(td[1].text)
            if item_name in [td[0].text, td[1].text]:
                cell = td[column_index]
                break

        if cell is None:
            raise AssertionError(f"Failed to find cell for item with name [{item_name}]")

        return cell

    def toggle_card_selection_in_list(self, list_selector, item_names):
        self.wait_for_selector(list_selector)

        cards = self.components.histories.history_cards.all()

        for card in cards:
            card_name = card.find_element(By.CSS_SELECTOR, '[id^="g-card-title-text-history-"]').text
            if card_name in item_names:
                checkbox = card.find_element(By.CSS_SELECTOR, 'input[id^="g-card-select-history-"]')
                # bootstrap vue checkbox seems to be hidden by label, but the label is not interactable
                self.execute_script("$(arguments[0]).click();", checkbox)

    def check_advanced_search_filter(self, filter_name):
        filter_div = self.wait_for_selector(f"[data-description='filter {filter_name}']")
        checkbox = filter_div.find_element(By.CSS_SELECTOR, "input")
        # bootstrap vue checkbox seems to be hidden by label, but the label is not interactable
        self.execute_script("$(arguments[0]).click();", checkbox)

    def histories_purge_all(self):
        """Purge every listed history: Histories > Select all > Purge (N) > Purge histories."""
        histories = self.components.histories
        histories.select_all.wait_for_and_click()
        histories.bulk_purge_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        histories.bulk_purge_button.wait_for_absent_or_hidden()

    def published_grid_search_for(self, search_term=None):
        return self._inline_search_for(
            self.navigation.grids.free_text_search,
            search_term,
        )

    def get_logged_in_user(self) -> dict[str, Any] | None:
        # for user's not logged in - this just returns a {} so lets
        # key this on an id being available?
        if "id" in (user_dict := self.api_get("users/current")):
            return user_dict
        else:
            return None

    def get_api_key(self, force=False) -> str | None:
        user_id = self.get_user_id()
        if user_id is None:
            if force:
                raise Exception("Attempting to get_api_key but no user logged in.")
            else:
                return None
        elif not force:
            response = self.api_get(f"users/{user_id}/api_key/detailed")
            return response["key"] if response else None
        else:
            return self.api_post(f"users/{user_id}/api_key")

    def get_user_id(self) -> str | None:
        if (user := self.get_logged_in_user()) is not None:
            return user["id"]
        else:
            return None

    def get_user_email(self) -> str:
        user = self.get_logged_in_user()
        if user is None:
            raise Exception("No user is logged in, cannot fetch user e-mail.")
        else:
            return user["email"]

    def is_logged_in(self) -> bool:
        user_object = self.get_logged_in_user()
        if not user_object:
            return False
        else:
            return "email" in user_object

    @retry_during_transitions
    def _inline_search_for(self, selector, search_term=None, escape_to_clear=False):
        # Clear tooltip resulting from clicking on the masthead to get here.
        self.clear_tooltips()
        search_box = self.wait_for_and_click(selector)
        if escape_to_clear:
            # The combination of DebouncedInput+b-input doesn't seem to uniformly respect
            # .clear() below. We use escape handling a lot - and that does cauase to the input
            # to reset correctly and fire the required re-active events/handlers.
            self.send_escape(search_box)
        search_box.clear()
        if search_term is not None:
            search_box.send_keys(search_term)
        self.send_enter(search_box)
        return search_box

    def _get_random_name(self, prefix=None, suffix=None, len=10):
        return "{}{}{}".format(
            prefix or "",
            "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(len)),
            suffix or "",
        )

    def _get_random_email(self, username=None, domain=None):
        username = username or "test"
        domain = domain or "test.test"
        return self._get_random_name(prefix=username, suffix=f"@{domain}")

    # Creates a random password of length len by creating an array with all ASCII letters and the numbers 0 to 9,
    # then using the random number generator to pick one elemenent to concatinate it to the end of the password string until
    # we have a password of length len.
    def _get_random_password(self, len=6):
        return "".join(random.SystemRandom().choice(string.ascii_letters + string.digits) for _ in range(len))

    def submit_login(self, email, password=None, assert_valid=True, retries=0):
        self.components.masthead.login_masthead_button.wait_for_and_click()
        self.sleep_for(WAIT_TYPES.UX_RENDER)
        self.fill_login_and_submit(email, password=password)
        if assert_valid:
            try:
                self.wait_for_logged_in()
            except NotLoggedInException:
                self.snapshot("login-failed")
                if retries > 0:
                    self.submit_login(email, password, assert_valid, retries - 1)
                else:
                    raise
            self.snapshot("logged-in")

    def fill_login_and_submit(self, email, password=None):
        if password is None:
            password = self.default_password
        login_info = {
            "login": email,
            "password": password,
        }
        login = self.components.login
        self.fill(login.form.wait_for_visible(), login_info)
        self.snapshot("logging-in")
        login.submit.wait_for_and_click()
        self.snapshot("login-submitted")

    def request_password_reset(self, email: str) -> str:
        """Request a reset email via the login page's reset link and return its confirmation."""
        self.home()
        self.components.masthead.login_masthead_button.wait_for_and_click()
        login = self.components.login
        self.fill(login.form.wait_for_visible(), {"login": email})
        login.reset_password_link.wait_for_and_click()
        reset_password = self.components.reset_password
        assert reset_password.email.wait_for_visible().get_attribute("value") == email
        reset_password.submit.wait_for_and_click()
        return reset_password.alert.wait_for_text()

    def reset_password_from_link(self, link: str, password: str) -> None:
        """Open the emailed reset link and save the new password."""
        self.get(link)
        self.change_password(password)

    def change_password(self, password: str, current_password: str | None = None) -> None:
        """Save a new password from the reset or expired-password form."""
        form = self.components.change_password
        if current_password is not None:
            form.current.wait_for_and_clear_and_send_keys(current_password)
        form.password.wait_for_and_clear_and_send_keys(password)
        form.confirm.wait_for_and_clear_and_send_keys(password)
        form.save.wait_for_and_click()
        form.form.wait_for_absent_or_hidden()

    def register(self, email=None, password=None, username=None, confirm=None, assert_valid=True, via_masthead=False):
        """Register a user from the login page's "Register here" form, or the masthead's Register button."""
        if email is None:
            email = self._get_random_email()
        if password is None:
            password = self.default_password
        if confirm is None:
            confirm = password
        if username is None:
            username = email.split("@")[0]

        self.home()
        registration = self.components.registration
        if via_masthead:
            self.components.masthead.register_masthead_button.wait_for_and_click()
        else:
            self.components.masthead.login_masthead_button.wait_for_and_click()
            registration.toggle.wait_for_and_click()
        form = registration.form.wait_for_visible()
        self.fill(form, dict(email=email, password=password, username=username, confirm=confirm))
        registration.submit.wait_for_and_click()
        if assert_valid is False:
            self.assert_error_message()
        elif assert_valid:
            self.wait_for_logged_in()

    def wait_for_logged_in(self):
        try:
            self.components.masthead.logged_in_only.wait_for_visible()
        except SeleniumTimeoutException as e:
            ui_logged_out = self.components.masthead.logged_out_only.is_displayed
            if ui_logged_out:
                dom_message = "Element a.loggedout-only is present in DOM, indicating Log in or Register button still in masthead."
            else:
                dom_message = "Element a.loggedout-only is *not* present in DOM."
            user_info = self.api_get("users/current")
            if "username" in user_info:
                template = "Failed waiting for masthead to update for login, but user API response indicates [%s] is logged in. This seems to be a bug in Galaxy. %s logged API response was [%s]. "
                message = template % (user_info["username"], dom_message, user_info)
                raise self.prepend_timeout_message(e, message)
            else:
                raise NotLoggedInException(e, user_info, dom_message)

    def click_center(self):
        center_element = self.find_element_by_selector("#center")
        self.move_to_and_click(center_element)

    def hover_over(self, target):
        self.hover(target)

    def collection_builder_pair_rows(self, row_forward: int, row_reverse: int):
        row0 = self.components.collection_builders.list_wizard.row._(index=row_forward)
        row1 = self.components.collection_builders.list_wizard.row._(index=row_reverse)

        row0.unlink_button.assert_absent()
        row1.unlink_button.assert_absent()

        row0.link_button.wait_for_and_click()
        row1.link_button.wait_for_and_click()

    def rule_builder_set_collection_name(self, name):
        rule_builder = self.components.rule_builder
        name_element = rule_builder.collection_name_input.wait_for_and_click()
        name_element.send_keys(name)
        self.sleep_for(WAIT_TYPES.UX_RENDER)

    def rule_builder_set_extension(self, extension):
        self.select_set_value(self.navigation.rule_builder.selectors.extension_select, extension)

    def rule_builder_filter_count(self, count=1):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_filter.wait_for_and_click()
        with self.rule_builder_rule_editor("add-filter-count") as editor_element:
            filter_input = editor_element.find_element(By.CSS_SELECTOR, "input[type='number']")
            filter_input.clear()
            filter_input.send_keys(f"{count}")

    def rule_builder_sort(self, column_label, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_rules.wait_for_and_click()
        with self.rule_builder_rule_editor("sort"):
            self.select_set_value(rule_builder.rule_editor_column_selector(rule_type="sort"), column_label)
            self.screenshot_if(screenshot_name)

    def rule_builder_add_regex_groups(self, column_label, group_count, regex, screenshot_name):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_column.wait_for_and_click()
        with self.rule_builder_rule_editor("add-column-regex") as editor_element:
            self.select_set_value(rule_builder.rule_editor_column_selector(rule_type="add-column-regex"), column_label)

            groups_elem = editor_element.find_element(By.CSS_SELECTOR, "input[type='radio'][value='groups']")
            groups_elem.click()

            regex_elem = editor_element.find_element(By.CSS_SELECTOR, "input.rule-regular-expression")
            regex_elem.clear()
            regex_elem.send_keys(regex)

            filter_input = editor_element.find_element(By.CSS_SELECTOR, "input[type='number']")
            filter_input.clear()
            filter_input.send_keys(f"{group_count}")

            self.screenshot_if(screenshot_name)

    def rule_builder_add_regex_replacement(self, column_label, regex, replacement, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_column.wait_for_and_click()
        with self.rule_builder_rule_editor("add-column-regex") as editor_element:
            self.select_set_value(rule_builder.rule_editor_column_selector(rule_type="add-column-regex"), column_label)

            groups_elem = editor_element.find_element(By.CSS_SELECTOR, "input[type='radio'][value='replacement']")
            groups_elem.click()

            regex_elem = editor_element.find_element(By.CSS_SELECTOR, "input.rule-regular-expression")
            regex_elem.clear()
            regex_elem.send_keys(regex)

            filter_input = editor_element.find_element(By.CSS_SELECTOR, "input.rule-replacement")
            filter_input.clear()
            filter_input.send_keys(f"{replacement}")

            self.screenshot_if(screenshot_name)

    def rule_builder_add_value(self, value, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_column.wait_for_and_click()
        with self.rule_builder_rule_editor("add-column-value") as editor_element:
            filter_input = editor_element.find_element(By.CSS_SELECTOR, "input[type='text']")
            filter_input.clear()
            filter_input.send_keys(value)

            self.screenshot_if(screenshot_name)

    def rule_builder_add_column_basename(self, column_label, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_column.wait_for_and_click()
        with self.rule_builder_rule_editor("add-column-basename"):
            self.select_set_value(
                rule_builder.rule_editor_column_selector(rule_type="add-column-basename"), column_label
            )
            self.screenshot_if(screenshot_name)

    def rule_builder_remove_columns(self, column_labels, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_rules.wait_for_and_click()
        with self.rule_builder_rule_editor("remove-columns"):
            column_selector = rule_builder.rule_editor_column_selector(rule_type="remove-columns")
            for column_label in column_labels:
                self.select_set_value(column_selector, column_label, multiple=True)
            self.screenshot_if(screenshot_name)

    def rule_builder_concatenate_columns(self, column_label_1, column_label_2, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_column.wait_for_and_click()
        with self.rule_builder_rule_editor("add-column-concatenate") as filter_editor_element:
            column_elems = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")
            self.select_set_value(column_elems[0], column_label_1)
            column_elems = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")
            self.select_set_value(column_elems[1], column_label_2)
            self.screenshot_if(screenshot_name)

    def rule_builder_split_columns(self, column_labels_1, column_labels_2, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_rules.wait_for_and_click()
        with self.rule_builder_rule_editor("split-columns") as filter_editor_element:
            clear = True
            for column_label_1 in column_labels_1:
                column_elem = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")[0]
                self.select_set_value(column_elem, column_label_1, multiple=True, clear_value=clear)
                clear = False

            clear = True
            for column_label_2 in column_labels_2:
                column_elem = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")[1]
                self.select_set_value(column_elem, column_label_2, multiple=True, clear_value=clear)
                clear = False

            self.screenshot_if(screenshot_name)

    def rule_builder_swap_columns(self, column_label_1, column_label_2, screenshot_name):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_rules.wait_for_and_click()
        with self.rule_builder_rule_editor("swap-columns") as filter_editor_element:
            column_elems = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")
            self.select_set_value(column_elems[0], column_label_1)
            column_elems = filter_editor_element.find_elements(By.CSS_SELECTOR, ".rule-column-selector")
            self.select_set_value(column_elems[1], column_label_2)
            self.screenshot_if(screenshot_name)

    @contextlib.contextmanager
    def rule_builder_rule_editor(self, rule_type):
        rule_builder = self.components.rule_builder
        rule_builder.menu_item_rule_type(rule_type=rule_type).wait_for_and_click()
        filter_editor = rule_builder.rule_editor(rule_type=rule_type)
        filter_editor_element = filter_editor.wait_for_visible()
        yield filter_editor_element
        rule_builder.rule_editor_ok.wait_for_and_click()

    def rule_builder_set_mapping(self, mapping_type, column_label, screenshot_name=None):
        rule_builder = self.components.rule_builder
        rule_builder.menu_button_rules.wait_for_and_click()
        rule_builder.menu_item_rule_type(rule_type="mapping").wait_for_and_click()
        rule_builder.add_mapping_menu.wait_for_and_click()
        rule_builder.add_mapping_button(mapping_type=mapping_type).wait_for_and_click()
        if mapping_type != "list-identifiers" or not isinstance(column_label, list):
            mapping_elem = rule_builder.mapping_edit(mapping_type=mapping_type).wait_for_visible()
            self.select_set_value(mapping_elem, column_label)
            self.screenshot_if(screenshot_name)
        else:
            assert len(column_label) > 0
            column_labels = column_label
            for i, column_label in enumerate(column_labels):
                if i > 0:
                    rule_builder.mapping_add_column(mapping_type=mapping_type).wait_for_and_click()
                mapping_elem = rule_builder.mapping_edit(mapping_type=mapping_type).wait_for_visible()
                self.select_set_value(mapping_elem, column_label)
            self.screenshot_if(screenshot_name)
        rule_builder.mapping_ok.wait_for_and_click()

    def rule_builder_set_source(self, json):
        rule_builder = self.components.rule_builder
        rule_builder.view_source.wait_for_and_click()
        self.rule_builder_enter_source_text(json)
        rule_builder.main_button_ok.wait_for_and_click()
        rule_builder.view_source.wait_for_visible()

    def rule_builder_show_and_get_source(self, screenshot_name: str | None = None) -> str:
        rule_builder = self.components.rule_builder
        rule_builder.view_source.wait_for_and_click()
        source_element = rule_builder.source.wait_for_visible()
        source = source_element.get_attribute("value")
        self.screenshot_if(screenshot_name)
        rule_builder.main_button_ok.wait_for_and_click()
        rule_builder.view_source.wait_for_visible()
        return source

    def rule_builder_show_and_get_source_as_json(self) -> dict:
        return json.loads(self.rule_builder_show_and_get_source())

    def rule_builder_column_values(self, column_index: int) -> list[str]:
        """Text of each rendered cell in a rule builder column, in row order.

        The grid only renders cells in view, so this moves keyboard focus to the
        column to scroll it in. Rows are not scrolled, so this suits small tables.
        """
        rule_builder = self.components.rule_builder
        rendered_cell = rule_builder.table_row_cell(row_index=0).wait_for_visible()
        self.press(Key.HOME, *[Key.ARROW_RIGHT] * column_index, element=rendered_cell)
        row_count = len(rule_builder.table_row.all())
        return [
            rule_builder.table_cell(row_index=row_index, column_number=column_index + 1).wait_for_visible().text
            for row_index in range(row_count)
        ]

    def rule_builder_enter_source_text(self, json):
        rule_builder = self.components.rule_builder
        text_area_elem = rule_builder.source.wait_for_visible()
        text_area_elem.clear()
        text_area_elem.send_keys(json)

    def workflow_editor_add_input(self, item_name="data_input"):
        editor = self.components.workflow_editor

        # Make sure we're on the workflow editor and not clicking the main tool panel.
        editor.canvas_body.wait_for_visible()

        if editor.inputs.activity_panel.is_absent:
            editor.inputs.activity_button.wait_for_and_click()
            # occasionally the tooltip on the input will block the collection input click
            # Move the pointer to the inputs panel and not to the middle of the canvas:
            # new steps are inserted around the middle of the canvas at a random offset,
            # and a step button under the pointer opens a tooltip that never closes.
            editor.inputs.activity_panel.wait_for_visible()
            self.clear_tooltips(editor.inputs.activity_panel.selector)

        editor.inputs.input(id=item_name).wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)

    def workflow_editor_connect(
        self, source: EditorTerminalReference, sink: EditorTerminalReference, screenshot_partial: str | None = None
    ):
        source_element, sink_element = self.workflow_editor_source_sink_terminal_elements(source, sink)

        if screenshot_partial:
            if self._driver_impl.backend_type == "playwright":
                pw_driver = cast("HasPlaywrightDriver", self._driver_impl)
                page = pw_driver.page
                source_handle = pw_driver._unwrap_element(source_element)
                source_box = source_handle.bounding_box()
                assert source_box is not None
                page.mouse.move(
                    source_box["x"] + source_box["width"] / 2,
                    source_box["y"] + source_box["height"] / 2,
                )
                page.mouse.down()
                page.mouse.move(
                    source_box["x"] + source_box["width"] / 2 + 10,
                    source_box["y"] + source_box["height"] / 2 + 10,
                )
                self.sleep_for(self.wait_types.UX_RENDER)
                self.screenshot(screenshot_partial)
                page.mouse.up()
            else:
                ac = self.action_chains()
                ac = ac.move_to_element(source_element).click_and_hold()
                ac = ac.move_by_offset(10, 10)
                ac.perform()
                self.sleep_for(self.wait_types.UX_RENDER)
                self.screenshot(screenshot_partial)
        self.drag_and_drop(source_element, sink_element)

    def workflow_editor_try_connect(
        self, source: EditorTerminalReference, sink: EditorTerminalReference, screenshot_partial: str | None = None
    ) -> str | None:
        """Drag ``source`` onto ``sink``; return the editor's reason for refusing the drop, or None if it accepted."""
        source_element, sink_element = self.workflow_editor_source_sink_terminal_elements(source, sink)
        sink_node, sink_input_name = self.workflow_editor_node_and_terminal(sink)
        with self.drag_over(source_element, sink_element):
            # Idle terminals also carry can-not-accept; only judge once the drag has registered.
            sink_terminal = sink_node.input_terminal(name=css_attribute_value(sink_input_name))
            dragged_over = self.wait_for_present(sink_terminal.with_class("is-dragging"))
            if screenshot_partial:
                self.screenshot(screenshot_partial)
            if sink_terminal.has_class("can-accept"):
                return None
            tooltip_id = dragged_over.get_attribute("aria-describedby")
            return self.components._.tooltip_by_id(id=tooltip_id).wait_for_text()

    def workflow_editor_remove_node(self, node_ref: EditorNodeReference):
        node = self.workflow_editor_node(node_ref)
        node.destroy.wait_for_and_click()
        node.wait_for_absent()

    def workflow_editor_node(self, node_ref: EditorNodeReference) -> SmartTarget:
        node = self.components.workflow_editor.node
        return node._(id=node_ref) if isinstance(node_ref, int) else node._(label=css_attribute_value(node_ref))

    def workflow_editor_node_and_terminal(self, terminal: EditorTerminalReference) -> tuple[SmartTarget, str]:
        """Resolve a ``label#terminal`` or ``(node, terminal)`` reference to a node component and terminal name."""
        if isinstance(terminal, tuple):
            node_ref, terminal_name = terminal
        else:
            node_ref, terminal_name = terminal.split("#", 1)
        return self.workflow_editor_node(node_ref), terminal_name

    def workflow_editor_source_sink_terminal_ids(
        self, source: EditorTerminalReference, sink: EditorTerminalReference
    ) -> tuple[str, str]:
        source_element, sink_element = self.workflow_editor_source_sink_terminal_elements(source, sink)
        source_id = source_element.get_attribute("id")
        sink_id = sink_element.get_attribute("id")
        assert source_id and sink_id, "editor terminals always render an id"
        return css_attribute_value(source_id), css_attribute_value(sink_id)

    def workflow_editor_source_sink_terminal_elements(
        self, source: EditorTerminalReference, sink: EditorTerminalReference
    ) -> tuple[WebElementProtocol, WebElementProtocol]:
        source_node, source_output = self.workflow_editor_node_and_terminal(source)
        sink_node, sink_input = self.workflow_editor_node_and_terminal(sink)
        return (
            source_node.output_terminal(name=css_attribute_value(source_output)).wait_for_present(),
            sink_node.input_terminal(name=css_attribute_value(sink_input)).wait_for_present(),
        )

    def workflow_editor_destroy_connection(self, sink: EditorTerminalReference):
        sink_node, sink_input_name = self.workflow_editor_node_and_terminal(sink)
        sink_input = sink_node.input_terminal(name=css_attribute_value(sink_input_name)).wait_for_visible()
        self.hover_over(sink_input)
        sink_node.connector_destroy_callout(name=css_attribute_value(sink_input_name)).wait_for_and_click()

    def workflow_editor_assert_connected(self, source: EditorTerminalReference, sink: EditorTerminalReference):
        source_id, sink_id = self.workflow_editor_source_sink_terminal_ids(source, sink)
        # SVG <g> elements are considered "hidden" by Playwright even when
        # rendered, so use wait_for_present instead of wait_for_visible
        # with the Playwright backend.
        connector = self.components.workflow_editor.connector_for(source_id=source_id, sink_id=sink_id)
        if self._driver_impl.backend_type == "playwright":
            connector.wait_for_present()
        else:
            connector.wait_for_visible()

    def workflow_editor_assert_connection_invalid(self, source: EditorTerminalReference, sink: EditorTerminalReference):
        source_id, sink_id = self.workflow_editor_source_sink_terminal_ids(source, sink)
        self.components.workflow_editor.connector_invalid_for(source_id=source_id, sink_id=sink_id).wait_for_present()

    def workflow_editor_assert_not_connected(self, source: EditorTerminalReference, sink: EditorTerminalReference):
        source_id, sink_id = self.workflow_editor_source_sink_terminal_ids(source, sink)
        self.components.workflow_editor.connector_for(source_id=source_id, sink_id=sink_id).wait_for_absent()

    def workflow_editor_assert_input_mapped(self, sink: EditorTerminalReference):
        sink_node, sink_input_name = self.workflow_editor_node_and_terminal(sink)
        sink_node.input_mapping_icon(name=css_attribute_value(sink_input_name)).wait_for_visible()

    def workflow_editor_assert_input_not_mapped(self, sink: EditorTerminalReference):
        sink_node, sink_input_name = self.workflow_editor_node_and_terminal(sink)
        sink_node.input_mapping_icon(name=css_attribute_value(sink_input_name)).wait_for_absent_or_hidden()

    def workflow_editor_set_license(self, license: str) -> None:
        license_selector = self.components.workflow_editor.license_selector
        license_selector.wait_for_and_click()
        license_selector.wait_for_and_send_keys(license)

        license_selector_option = self.components.workflow_editor.license_selector_option
        license_selector_option.wait_for_and_click()

    def workflow_editor_change_output_datatype(self, output: str, datatype: str) -> None:
        """Pick ``datatype`` in the "Change datatype" multiselect of the output card for ``output``.

        Typing into the search box re-filters the option list asynchronously and vue-multiselect
        keys its option elements by index, so an option located before the filtered list is
        rendered stays attached but ends up bound to whichever datatype occupies that index
        afterwards. Only click once every option that does not match the search text is gone, then
        check what the control reports as selected.
        """
        editor = self.components.workflow_editor
        editor.change_datatype(output=output).wait_for_and_click()
        editor.select_datatype_text_search(output=output).wait_for_and_send_keys(datatype)
        editor.select_datatype_option_not_matching(output=output, text=datatype).wait_for_absent()
        editor.select_datatype(output=output, datatype=datatype).wait_for_and_click()

        selected = editor.selected_datatype(output=output)
        selected.wait_for_present()
        try:
            self._wait_on(
                lambda: selected.data_value("selected-value") == datatype or None,
                f"'Change datatype' selection for output [{output}] to be [{datatype}]",
                wait_type=WAIT_TYPES.UX_TRANSITION,
            )
        except TimeoutAssertionError as e:
            raise AssertionError(
                f"Selected [{selected.data_value('selected-value')}] in 'Change datatype' for "
                f"output [{output}] instead of [{datatype}]"
            ) from e

    def workflow_editor_license_text(self) -> str:
        editor = self.components.workflow_editor
        editor.license_selector.wait_for_visible()
        return editor.license_current_value.wait_for_text()

    def workflow_editor_set_collection_type(self, collection_type: str | None, custom: bool = False) -> None:
        """Set the open collection input's type - ``None`` for any type, ``custom`` to type it in."""
        editor = self.components.workflow_editor
        if custom:
            search = "Custom collection type"
        elif collection_type is None:
            search = "Any collection type"
        else:
            # options are labelled "<label> (<type>)" - a bare type such as paired would first match list:paired
            search = f"({collection_type})"
        self.select_set_value(editor.collection_type_select, search)
        # the options fade out over the custom type input
        editor.collection_type_select_options.wait_for_absent_or_hidden()
        if custom:
            assert collection_type
            editor.collection_type_custom_input.wait_for_and_clear_and_send_keys(collection_type)
        self.workflow_editor_wait_for_collection_type_selected(collection_type, custom=custom)

    def workflow_editor_wait_for_collection_type_selected(
        self, collection_type: str | None, custom: bool = False
    ) -> None:
        """Wait for the collection type select to show ``collection_type`` (see ``workflow_editor_set_collection_type``)."""
        editor = self.components.workflow_editor
        if custom:
            expected = "Custom collection type..."
        elif collection_type is None:
            expected = "Any collection type"
        else:
            # match the whole "(type)" suffix - sample_sheet:paired is a prefix of sample_sheet:paired_or_unpaired
            expected = f"({collection_type})"
        selected = editor.collection_type_selected
        selected.wait_for_visible()
        try:
            self._wait_on(
                lambda: selected.wait_for_text().endswith(expected),
                f"collection type select to show [{expected}]",
                wait_type=WAIT_TYPES.UX_TRANSITION,
            )
        except TimeoutAssertionError as e:
            raise AssertionError(
                f"Collection type select shows [{selected.wait_for_text()}], expected [{expected}]"
            ) from e

    def workflow_editor_add_tool_step(self, tool_id: str):
        self.tool_open(tool_id)

    def workflow_editor_set_tool_version(self, version: str, node: EditorNodeReference | None = None) -> None:
        editor = self.components.workflow_editor
        self.workflow_editor_ensure_tool_form_open(node)
        editor.tool_version_button.wait_for_and_click()
        assert self.select_dropdown_item(f"Switch to {version}"), "Switch to tool version dropdown item not found"

    def workflow_editor_set_node_label(self, label: str, node: EditorNodeReference | None = None):
        self.workflow_editor_ensure_tool_form_open(node)
        editor = self.components.workflow_editor
        editor.label_input.wait_for_and_clear_and_send_keys(label)

    def workflow_editor_set_node_annotation(self, annotation: str, node: EditorNodeReference | None = None):
        self.workflow_editor_ensure_tool_form_open(node)
        editor = self.components.workflow_editor
        editor.annotation_input.wait_for_and_clear_and_send_keys(annotation)

    def workflow_editor_set_output_hidden(self, node: EditorNodeReference, output: str, hidden: bool = True) -> None:
        """Click the eye icon of ``node``'s ``output`` so runs hide (or show) that dataset in the history."""
        target = self.workflow_editor_node(node)
        toggle = {True: target.output_hidden_toggle(name=output), False: target.output_visible_toggle(name=output)}
        if toggle[hidden].is_absent:
            toggle[not hidden].wait_for_and_click()
            toggle[hidden].wait_for_present()

    def workflow_editor_set_runtime_value(self, parameter: str, node: EditorNodeReference | None = None) -> None:
        """Make the open step's tool ``parameter`` *set at runtime* (the caret icon by its name)."""
        editor = self.components.workflow_editor
        self.workflow_editor_ensure_tool_form_open(node)
        caret = editor.collapse_icon(name=parameter)
        caret.wait_for_visible()
        if not editor.parameter_field(name=parameter).is_absent:
            caret.wait_for_and_click()
            editor.parameter_field(name=parameter).wait_for_absent()

    def workflow_editor_ensure_tool_form_open(self, node: EditorNodeReference | None = None):
        # if node is_empty just assume current tool step is open
        editor = self.components.workflow_editor
        if node is not None:
            self.workflow_editor_node(node).wait_for_and_click()
        editor.node_inspector.wait_for_visible()

    def workflow_editor_click_option(self, option_label):
        self.workflow_editor_click_options()
        menu_element = self.workflow_editor_options_menu_element()
        option_elements = menu_element.find_elements(By.CSS_SELECTOR, "button")
        assert len(option_elements) > 0, "Failed to find workflow editor options"
        self.sleep_for(WAIT_TYPES.UX_RENDER)
        found_option = False
        for option_element in option_elements:
            if option_label in option_element.text:
                self.move_to_and_click(option_element)
                found_option = True
                break

        if not found_option:
            raise Exception(f"Failed to find workflow editor option with label [{option_label}]")

    def workflow_editor_click_options(self):
        return self.wait_for_and_click_selector("#activity-settings")

    def workflow_editor_options_menu_element(self):
        return self.wait_for_selector_visible(".activity-settings")

    def workflow_editor_click_run(self):
        """Open the run form from the editor's Run activity."""
        return self.components.workflow_editor.tool_bar.run.wait_for_and_click()

    def workflow_editor_click_save(self) -> None:
        """Click Save and wait for the save to finish.

        The editor marks the button as loading before the click returns, and until the saved
        workflow is loaded back. A save the editor reports as failed raises here. A workflow
        with errors asks for confirmation first, so this returns with that dialog open and
        nothing saved.
        """
        editor = self.components.workflow_editor
        editor.save_button.wait_for_and_click()
        editor.save_button_idle.wait_for_present(wait_type=self.wait_types.DATABASE_OPERATION)
        error_modal = editor.error_modal_open
        if not error_modal.is_absent:
            raise AssertionError(f"The workflow editor reported an error on save: {error_modal.wait_for_text()}")

    def workflow_editor_wait_for_changes(self, wait_type: WaitType = WAIT_TYPES.UX_TRANSITION) -> None:
        """Wait for the editor to have unsaved changes, which is when it enables Save."""
        save_button = self.components.workflow_editor.save_button
        save_button.wait_for_visible()
        self._wait_on(
            lambda: not save_button.has_class("g-disabled"),
            "the workflow editor to have changes to save",
            wait_type=wait_type,
        )

    def assert_workflow_has_changes_and_save(self) -> None:
        self.workflow_editor_wait_for_changes()
        self.workflow_editor_click_save()

    def workflow_editor_search_for_workflow(self, name: str):
        editor = self.components.workflow_editor
        # The activity button toggles: clicking it with the panel open (a second insert) closes it.
        if editor.workflow_activity_panel.is_absent:
            self.wait_for_and_click(editor.workflow_activity)
        search = editor.workflow_activity_search.wait_for_visible()
        # Rest the pointer on the search input: hovering the list can land on a card badge's tooltip.
        self.clear_tooltips(editor.workflow_activity_search.selector)

        search.clear()
        search.send_keys(name)

    def _workflow_editor_panel_card_action(self, name: str, action: Target):
        """Search the Workflows panel for ``name`` and click ``action`` in its card."""
        self.workflow_editor_search_for_workflow(name)

        def click_action():
            card = self._wait_on(
                lambda: self._workflow_editor_panel_card_titled(name),
                f"Workflows panel with a workflow titled [{name}]",
                wait_type=self.wait_types.DATABASE_OPERATION,
            )
            card.find_element(*action.element_locator).click()

        # Cards can re-render under the lookup or the click while the debounced search reloads them.
        retry_call_during_transitions(click_action)

    def _workflow_editor_panel_card_titled(self, name: str):
        """Panel card titled exactly ``name``, which is right whether or not the debounced search has applied."""
        cards = self.find_elements(
            self.navigation.workflow_editor.workflow_activity_list.descendant(self.navigation.workflows.workflow_card)
        )
        title_locator = self.navigation.workflows.workflow_card_title.element_locator
        titles = [card.find_element(*title_locator).text for card in cards]
        return cards[titles.index(name)] if name in titles else None

    def workflow_editor_add_steps(self, name: str):
        self._workflow_editor_panel_card_action(name, self.navigation.workflows.workflow_copy_steps)

        # Copied steps keep their own labels, so there is no single node to wait on.
        self.sleep_for(self.wait_types.UX_RENDER)

    def workflow_editor_add_subworkflow(self, name: str):
        self._workflow_editor_panel_card_action(name, self.navigation.workflows.workflow_insert_sub_workflow)

        node = self.components.workflow_editor.node._(label=name)
        node.wait_for_visible()
        # The node renders before its module request fills in inputs and outputs.
        node.loading.wait_for_absent(wait_type=self.wait_types.DATABASE_OPERATION)

    def workflow_editor_enter_column_definitions(self, column_definitions: list[ColumnDefinition]):
        for index, column_definition in enumerate(column_definitions):
            self.workflow_editor_enter_column_definition(column_definition, index)

    def workflow_editor_enter_column_definition(self, column_definition: ColumnDefinition, index: int):
        editor = self.components.workflow_editor

        editor.add_column_definition.wait_for_and_click()
        elem = editor.column_definition_name_by_index(index=index).wait_for_and_clear_and_send_keys(
            column_definition.name
        )
        self.sleep_for(self.wait_types.UX_RENDER)
        # seems like a Galaxy bug that these enter's are needed? - they are not when manually inputting things a human speeds
        # only send them to <input> fields - the description is a <textarea> where ENTER inserts a literal newline
        self.send_enter(elem)
        editor.column_definition_description_by_index(index=index).wait_for_and_clear_and_send_keys(
            column_definition.description
        )
        self.sleep_for(self.wait_types.UX_RENDER)
        component = editor.column_definition_type_by_index(index=index)
        self.select_set_value(component, column_definition.type)
        self.sleep_for(self.wait_types.UX_RENDER)
        if column_definition.optional:
            elem = editor.column_definition_optional_by_index(index=index).wait_for_present()
            self.move_to_and_click(elem)
            self.sleep_for(self.wait_types.UX_RENDER)

        if column_definition.default_value is not None:
            elem = editor.column_definition_default_value_by_index(index=index).wait_for_and_clear_and_send_keys(
                column_definition.default_value
            )
            self.send_enter(elem)
            self.sleep_for(self.wait_types.UX_RENDER)

    def navigate_to_histories_activity(self) -> None:
        """Open the Histories activity from the home page, without waiting for a tab's content."""
        self.home()
        self.components.histories.activity.wait_for_and_click()

    def navigate_to_histories_page(self):
        self.navigate_to_histories_activity()
        self.components.histories.history_cards.wait_for_present()

    def navigate_to_storage_dashboard(self):
        self.home()
        self.components.masthead.storage_dashboard_link.wait_for_and_click()
        self.components.storage_dashboard.free_space_link.wait_for_visible()

    def storage_dashboard_cleanup(self, operation: str, screenshot_prefix: str | None = None):
        """Storage Dashboard > Free up disk space: review an operation's items, select all, permanently delete.

        ``operation`` is a cleanup id: ``deleted_datasets``, ``deleted_histories`` or ``archived_histories``.
        """
        self.navigate_to_storage_dashboard()
        self.components.storage_dashboard.free_space_link.wait_for_and_click()
        cleanup = self.components.storage_dashboard.cleanup
        cleanup.review_link(operation=operation).wait_for_and_click()
        cleanup.review_item.wait_for_visible()
        # before selecting: checkbox and button CSS transitions would be caught mid-way
        self.screenshot_if(screenshot_prefix and f"{screenshot_prefix}_review")
        # bootstrap-vue hides the checkbox inputs behind their labels
        self.execute_script_click(cleanup.select_all.wait_for_present())
        cleanup.delete_button_enabled.wait_for_and_click()
        agreement = cleanup.agreement.wait_for_present()
        self.screenshot_if(screenshot_prefix and f"{screenshot_prefix}_confirm")
        self.execute_script_click(agreement)
        cleanup.confirm_enabled.wait_for_and_click()
        cleanup.success.wait_for_visible()

    def navigate_to_datasets_list(self):
        """Open the Datasets list (Activity Bar > Datasets): every dataset of the user."""
        self.home()
        self.components.datasets.activity.wait_for_and_click()
        self.components.datasets.table.wait_for_visible()

    def datasets_list_rows(self) -> list[dict[str, str]]:
        """The Datasets list's rows as ``name``, ``history`` and ``extension`` texts."""
        datasets = self.components.datasets
        return [
            {
                "name": datasets.cell(field="name", index=index).wait_for_text(),
                "history": datasets.history_name(index=index).wait_for_text(),
                "extension": datasets.cell(field="extension", index=index).wait_for_text(),
            }
            for index in range(len(datasets.rows.all()))
        ]

    def datasets_list_search(self, text: str):
        """Filter the Datasets list by name."""
        self.components.datasets.search_input.wait_for_and_clear_and_send_keys(text)

    def datasets_list_select_row(self, index: int):
        """Tick row ``index`` of the Datasets list for its bulk actions."""
        datasets = self.components.datasets
        datasets.row_select(index=index).wait_for_and_click()
        datasets.selected_row(index=index).wait_for_visible()

    def datasets_list_delete_selected(self):
        """Delete the Datasets list's selected rows with Delete Selected, confirming the dialog."""
        self.components.datasets.bulk_delete_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()

    def datasets_list_copy_selected_to(self, history_id: str):
        """Copy the Datasets list's selected rows into ``history_id`` with Copy Selected."""
        self.components.datasets.bulk_copy_button.wait_for_and_click()
        self.history_selector_modal_select(history_id)

    def datasets_list_click_history(self, index: int):
        """Click the history link of row ``index`` of the Datasets list: switch to it and show that dataset."""
        self.components.datasets.history_name(index=index).wait_for_and_click()

    def navigate_to_saved_visualizations(self):
        self.home()
        visualizations = self.components.visualization
        visualizations.activity.wait_for_and_click()
        visualizations.show_all_button.wait_for_and_click()

    def navigate_to_histories_shared_with_me_page(self):
        self.navigate_to_histories_activity()
        self.components.shared_histories.shared_tab.wait_for_and_click()

    def navigate_to_manage_information(self):
        """Open Preferences > Manage Information."""
        self.navigate_to_user_preferences()
        self.components.preferences.manage_information.wait_for_and_click()

    def manage_information_save(self, email: str | None = None, username: str | None = None):
        """Change the email and/or public name on Preferences > Manage Information and Save."""
        preferences = self.components.preferences
        if preferences.email_input.is_absent:
            self.navigate_to_manage_information()
        for input_field, value in ((preferences.email_input, email), (preferences.username_input, username)):
            if value is not None:
                input_field.wait_for_and_clear_and_send_keys(value)
        self.components.change_user_email.submit.wait_for_and_click()
        # /user renders the email span before the current user loads.
        current_email = preferences.current_email
        if email is not None:
            self._wait_on(lambda: current_email.wait_for_text() == email, "saved email to render")
        else:
            current_email.wait_for_visible()

    def navigate_to_user_preferences(self):
        self.home()
        self.components.masthead.user.wait_for_and_click()
        self.components.masthead.preferences.wait_for_and_click()

    def user_preferences_new_datasets_private(self) -> bool:
        """Open Preferences > Set Dataset Permissions for New Histories; return its Make new datasets private switch."""
        self.navigate_to_user_preferences()
        preferences = self.components.preferences
        preferences.dataset_permissions.wait_for_and_click()
        return preferences.new_datasets_private_input.wait_for_present().is_selected()

    def user_preferences_set_new_datasets_private(self, private: bool):
        """Set Preferences > Set Dataset Permissions for New Histories' Make new datasets private switch."""
        if self.user_preferences_new_datasets_private() != private:
            self.components.preferences.new_datasets_private_label.wait_for_and_click()
            self.components.toast.message_with_text(text="Permissions have been saved").wait_for_visible()

    def navigate_to_invocations_grid(self):
        self.home()
        self.components.invocations.activity.wait_for_and_click()
        self.components.invocations.activity_expand.wait_for_and_click()

    def navigate_to_galaxyai(self):
        self.home()
        self.components.galaxyai.activity.wait_for_and_click()

    def galaxyai_ensure_new_chat(self):
        """Ensure GalaxyAI center panel shows an empty conversation."""
        galaxyai = self.components.galaxyai
        galaxyai._.wait_for_visible()
        # Don't reset mid-stream -- the new chat button can be transiently unclickable and the
        # reset races with an in-flight response render.
        galaxyai.loading.wait_for_absent_or_hidden()
        if len(galaxyai.query_cell.all()) > 0 or len(galaxyai.response_content.all()) > 0:
            galaxyai.new_chat_button.wait_for_and_click()
        self._galaxyai_assert_chat_empty()

    def galaxyai_send_message(self, text):
        """Type a message, click send, and wait for the response to appear."""
        galaxyai = self.components.galaxyai
        galaxyai.input.wait_for_and_send_keys(text)
        galaxyai.send_button.wait_for_and_click()
        galaxyai.loading.wait_for_absent_or_hidden()
        galaxyai.response_content.wait_for_visible()

    def _galaxyai_assert_chat_empty(self):
        galaxyai = self.components.galaxyai
        # A reset chat renders only the welcome notice, no query/response cells. Poll for that
        # state instead of asserting counts once: under load the prior messages clear a beat
        # after the new-chat click, and retry_during_transitions does not retry a bare
        # AssertionError, so a count-based assert here could fire before the DOM settled.
        galaxyai.welcome_message.wait_for_visible()
        galaxyai.query_cell.wait_for_absent_or_hidden()
        galaxyai.response_content.wait_for_absent_or_hidden()

    def navigate_to_dataset_error(self, hid):
        """Display a dataset and click the error tab."""
        self.display_dataset(hid)
        self.components.dataset_error.tab.wait_for_and_click()

    def history_panel_item_show_error(self, hid):
        """Open dataset ``hid``'s error page from its bug icon, expanding the history item if needed."""
        item = self.history_panel_ensure_showing_item_details(hid)
        item.error_button.wait_for_and_click()
        self.components.dataset_error.tool_id.wait_for_visible()

    def submit_email_report(self, message: str) -> str:
        """Fill the open Issue Report form with ``message``, submit it and return the result's text."""
        report = self.components.email_report
        report.message.wait_for_and_send_keys(message)
        report.submit.wait_for_and_click()
        return report.result.wait_for_text()

    def galaxy_wizard_analyze(self):
        """Click the wizard analyze button and wait for the response."""
        wizard = self.components.galaxy_wizard
        wizard.analyze_button.wait_for_and_click()
        # Button disappears once queryResponse is set (v-if="!queryResponse")
        wizard.analyze_button.wait_for_absent_or_hidden()

    def navigate_to_pages(self):
        self.home()
        self.components.pages.activity.wait_for_and_click()

    def navigate_to_published_workflows(self):
        self.home()
        self.components.workflows.activity.wait_for_and_click()
        self.components.workflows.published_tab.wait_for_and_click()
        self.components.workflows.published_tab_active.wait_for_visible()

    def navigate_to_curated_workflows(self):
        self.home()
        self.components.workflows.activity.wait_for_and_click()
        self.components.workflows.curated_tab.wait_for_and_click()

    def navigate_to_published_histories(self):
        self.navigate_to_histories_activity()
        self.components.published_histories.tab.wait_for_and_click()

    def navigate_to_tools(self):
        self.home()
        self.components.tools.activity.wait_for_and_click()

    def admin_open(self):
        self.components.admin.activity.wait_for_and_click()

    def create_quota(
        self,
        name: str | None = None,
        description: str | None = None,
        amount: str | None = None,
        quota_source_label: str | None = None,
        user: str | None = None,
    ):
        admin_component = self.components.admin

        self.admin_open()
        quota_link = admin_component.index.quotas
        quota_link.wait_for_and_click()
        quota_component = admin_component.quota

        quota_component.add_new.wait_for_and_click()
        form = quota_component.form.wait_for_visible()

        name = name or self._get_random_name()
        description = description or f"quota description for {name}"
        amount = amount or "unlimited"
        self.fill(
            form,
            {
                "admin-quota-name": name,
                "admin-quota-description": description,
                "admin-quota-amount": amount,
            },
        )
        if quota_source_label:
            self.select_set_value(quota_component.source_label, quota_source_label)
        if user:
            self.quota_form_add_user(user)
        quota_component.submit.wait_for_and_click()

    def quota_form_add_user(self, email: str):
        quota_component = self.components.admin.quota
        quota_component.users.wait_for_and_click()
        quota_component.users_input.wait_for_and_send_keys(email)
        quota_component.user_option(email=email).wait_for_and_click()

    def quota_form_add_group(self, name: str):
        quota_component = self.components.admin.quota
        quota_component.groups.wait_for_and_click()
        quota_component.groups_input.wait_for_and_send_keys(name)
        quota_component.group_option(name=name).wait_for_and_click()

    def select_dataset_from_lib_import_modal(self, filenames):
        self.wait_for_selector_visible(".directory-dataset-picker-list")
        for name in filenames:
            self.components.libraries.folder.select_import_dir_item(name=name).wait_for_and_click()
        self.components.libraries.folder.import_dir_btn.wait_for_and_click()

    def create_new_library(self):
        self.libraries_open()
        self.name = self._get_random_name(prefix="testcontents")
        self.libraries_index_create(self.name)
        return self.name

    def libraries_open(self):
        self.home()
        self.components.libraries.activity.wait_for_and_click()
        self.components.libraries.selector.wait_for_visible()

    def libraries_open_with_name(self, name):
        self.libraries_open()
        self.libraries_index_search_for(name)
        self.libraries_index_table_elements()[0].find_element(By.CSS_SELECTOR, "td a").click()

    def page_open_and_screenshot(self, page_name, screenshot_name):
        self.home()
        self.navigate_to_pages()
        self.select_grid_operation(page_name, "View")
        if screenshot_name:
            self.sleep_for(self.wait_types.UX_RENDER)
            self.screenshot(screenshot_name)

    @retry_during_transitions
    def libraries_index_table_elements(self):
        container = self.components.libraries._.wait_for_visible()

        elements = container.find_elements(By.CSS_SELECTOR, "tbody")
        if not elements:
            return []
        else:
            assert len(elements) == 1
            element = elements[0]
            return element.find_elements(By.CSS_SELECTOR, "tr:not(.g-table-empty-row)")

    def libraries_index_create(self, name):
        self.components.libraries.create_new_library_btn.wait_for_and_click()
        name_input_field = self.components.libraries.new_library_name_input.wait_for_visible()
        input_field = self.components.libraries.new_library_description_input.wait_for_visible()

        name_input_field.send_keys(name)
        input_field.send_keys(self._get_random_name(prefix="description"))
        self.components.libraries.save_new_library_btn.wait_for_and_click()
        # Clicking create again before the POST resolves would toggle the still-open form closed.
        self.components.libraries.save_new_library_btn.wait_for_absent_or_hidden(
            wait_type=WAIT_TYPES.DATABASE_OPERATION
        )

    def libraries_index_click_search(self):
        self.sleep_for(WAIT_TYPES.UX_RENDER)
        search_element = self.components.libraries.search_field.wait_for_visible()
        search_element.click()
        return search_element

    def libraries_index_sort_click(self):
        sort_element = self.wait_for_selector_clickable(".g-table-sortable")
        sort_element.click()
        return sort_element

    def libraries_index_search_for(self, text):
        self.wait_for_overlays_cleared()
        search_box = self.libraries_index_click_search()
        search_box.clear()
        search_box.send_keys(text)
        value = self.get_input_value(search_box)
        assert value == text, value

    def libraries_folder_create(self, name):
        self.components.libraries.folder.add_folder.wait_for_and_click()
        self.components.libraries.folder.input_folder_name.wait_for_and_send_keys(name)
        self.components.libraries.folder.save_folder_btn.wait_for_and_click()
        # the save button goes away once the POST resolves; navigating sooner can drop the folder
        self.components.libraries.folder.save_folder_btn.wait_for_absent_or_hidden(
            wait_type=WAIT_TYPES.DATABASE_OPERATION
        )

    def libraries_click_dataset_import(self):
        self.wait_for_and_click(self.navigation.libraries.folder.selectors.add_items_button)
        self.wait_for_visible(self.navigation.libraries.folder.selectors.add_items_menu)

    def libraries_dataset_import(self, btn):
        self.libraries_click_dataset_import()
        self.wait_for_and_click(btn)

    def libraries_dataset_import_from_history_search_for(self, search_term=None):
        return self._inline_search_for(
            self.navigation.libraries.folder.selectors.import_datasets_from_history_modal_history_search,
            search_term,
        )

    def libraries_dataset_import_from_history_select(self, to_select_items):
        self.wait_for_absent(
            self.navigation.libraries.folder.selectors.import_datasets_from_history_modal_list_is_ready
        )
        for to_select_item in to_select_items:
            found = False
            self._inline_search_for(
                self.navigation.libraries.folder.selectors.import_datasets_from_history_modal_dataset_search,
                to_select_item,
            )
            self.sleep_for(self.wait_types.UX_RENDER)
            self.components.libraries.folder.import_datasets_from_history_modal_select_list_item_by_index(
                row_index=1
            ).wait_for_and_click()
            found = True
        if not found:
            raise Exception(f"Failed to find history item [{to_select_item}] to select")

    def libraries_dataset_import_from_history_click_ok(self, wait=True):
        self.wait_for_and_click(self.navigation.libraries.folder.selectors.import_datasets_from_history_modal_ok)
        if wait:
            # Let the progress bar disappear...
            self.wait_for_absent_or_hidden(
                self.navigation.libraries.folder.selectors.import_datasets_from_history_modal
            )

    def libraries_table_elements(self):
        tbody_element = self.wait_for_selector_visible("#g-table-folder_list_body > tbody")
        return tbody_element.find_elements(By.CSS_SELECTOR, "tr:not(.g-table-empty-row)")

    def populate_library_folder_from_import_dir(self, library_name, filenames):
        self.libraries_open_with_name(library_name)
        self.libraries_dataset_import(self.navigation.libraries.folder.labels.from_import_dir)
        self.select_dataset_from_lib_import_modal(filenames)

    def libraries_folder_wait_for_datasets(self, names) -> list[str]:
        """Wait until the open library folder lists ``names``; returns every row's name in display order."""
        folder = self.components.libraries.folder

        def rows_loaded():
            row_count = len(self.libraries_table_elements())
            row_names = [folder.row_name(row_index=index).wait_for_present().text.strip() for index in range(row_count)]
            return row_names if set(names) <= set(row_names) else None

        return self._wait_on(rows_loaded, f"datasets {sorted(names)} in the library folder")

    def libraries_folder_select_datasets(self, names):
        """Tick the open library folder's datasets named ``names``."""
        folder = self.components.libraries.folder
        row_names = self.libraries_folder_wait_for_datasets(names)
        for index, row_name in enumerate(row_names):
            if row_name in names:
                folder.select_dataset(row_index=index).wait_for_and_click()
                folder.selected_dataset_row(row_index=index).wait_for_present()

    def libraries_folder_add_to_history(self, names, history_id=None, screenshot_name=None):
        """Add the open folder's datasets ``names`` via Add to History > as Datasets, into ``history_id`` if given."""
        folder = self.components.libraries.folder
        self.libraries_folder_select_datasets(names)
        folder.add_to_history.wait_for_and_click()
        folder.add_to_history_datasets.wait_for_and_click()
        if history_id:
            folder.import_to_history_select.select_by_value(history_id)
        if screenshot_name:
            self.wait_for_fade_in(folder.add_to_history_modal)
            self.screenshot(screenshot_name)
        folder.import_datasets_ok_button.wait_for_and_click()
        # the dialog closes once every dataset is added; its progress bar starts at zero width, so reads as hidden
        folder.import_datasets_ok_button.wait_for_absent_or_hidden(wait_type=WAIT_TYPES.DATABASE_OPERATION)

    def navigate_to_new_library(self):
        self.create_new_library()
        self.libraries_open_with_name(self.name)

    def wait_for_fade_in(self, target):
        """Wait until ``target`` is visible and has finished fading in to full opacity."""
        element = target.wait_for_visible()
        self._wait_on(
            lambda: self.execute_script("return getComputedStyle(arguments[0]).opacity;", element) == "1",
            f"{target} to fade in",
            wait_type=WAIT_TYPES.UX_TRANSITION,
        )

    def wait_for_overlays_cleared(self):
        """Wait for modals and Toast notifications to disappear."""
        self.wait_for_selector_absent_or_hidden(".ui-modal", wait_type=WAIT_TYPES.UX_POPUP)
        self.components.toast.message.wait_for_absent_or_hidden(wait_type=WAIT_TYPES.UX_POPUP)

    def clear_tooltips(self, selector_to_move="#center"):
        self.hover(self.find_element_by_selector(selector_to_move))
        self.wait_for_selector_absent_or_hidden(".g-tooltip-d", wait_type=WAIT_TYPES.UX_POPUP)

    def pages_index_table_elements(self):
        pages = self.components.pages
        pages.index_table.wait_for_visible()
        return pages.index_rows.all()

    def workflow_index_open(self):
        self.home()
        self.click_activity_workflow()

    def navigate_to_workflows_import(self):
        self.get("workflows/import")

    def workflow_index_open_with_name(self, name: str):
        """Open the workflow titled ``name`` (else the only one whose title contains it) in the editor."""
        self._workflow_card_action(name, self.navigation.workflows.edit_button)

    def workflow_preview_open(self, name: str, tab: Target | None = None):
        """Open the preview of workflow ``name`` on ``tab`` (default My workflows) and return its container."""
        self._workflow_card_action(name, self.navigation.workflows.view_button, tab=tab)
        return self.components.workflows.workflow_preview_container.wait_for_visible()

    def _workflow_card_action(self, name: str, action: Target, tab: Target | None = None) -> None:
        """Search the workflow list (``tab``, default My workflows) and click ``action`` on the card for ``name``."""
        self._with_workflow_card(name, lambda card: card.find_element(*action.element_locator).click(), tab=tab)

    def _with_workflow_card(self, name: str, use: Callable[[WebElementProtocol], T], tab: Target | None = None) -> T:
        """Search the workflow list (``tab``, default My workflows) and return ``use`` of the card for ``name``."""
        self.workflow_index_open()
        if tab is not None:
            self.wait_for_and_click(tab)
        search_term = workflow_search_term(name)
        self.workflow_index_search_for(search_term)

        def use_card() -> T:
            card = self._wait_on(
                lambda: self._workflow_card_named(name),
                f"a workflow titled [{name}], or only one listed and its title containing that, searching [{search_term}]",
                wait_type=self.wait_types.DATABASE_OPERATION,
            )
            return use(card)

        # Cards stay mounted under a loading overlay while the search reloads them.
        return retry_call_during_transitions(use_card)

    def _workflow_card_named(self, name: str) -> WebElementProtocol | None:
        """The first card titled exactly ``name``, else the only card listed if its title contains ``name``.

        An exact title is taken from the list as it stands: the search is debounced, and the server
        ignores raw search words under four characters, so the list may not be filtered yet, or ever.
        Like the server's search, containment ignores case. Only the current page's cards are read.
        """
        cards = self.components.workflows.workflow_card.all()
        title_locator = self.navigation.workflows.workflow_card_title.element_locator
        try:
            titles = [card.find_element(*title_locator).text for card in cards]
        except Exception as e:
            if not exception_indicates_stale_element(e):
                raise
            return None
        if name in titles:
            return cards[titles.index(name)]
        if len(cards) == 1 and name.lower() in titles[0].lower():
            return cards[0]
        return None

    def workflow_shared_with_me_open(self):
        self.workflow_index_open()
        self.components.workflows.shared_with_me_tab.wait_for_and_click()

    def workflow_card_elements(self):
        self.components.workflows.workflow_cards.wait_for_visible()
        return self.components.workflows.workflow_card.all()

    def curated_workflow_card_titles(self) -> list[str]:
        self.components.workflows.curated_workflow_card.wait_for_visible()
        return [title.text for title in self.components.workflows.curated_workflow_card_title.all()]

    def workflow_card_element(self, workflow_index=0):

        @retry_index_during_transitions()
        def fetch():
            return self.workflow_card_elements()[workflow_index]

        return fetch()

    @retry_during_transitions
    def workflow_index_column_text(self, column_index, workflow_index=0):
        row_element = self.workflow_card_element(workflow_index=workflow_index)
        columns = row_element.find_elements(By.CSS_SELECTOR, "td")
        return columns[column_index].text

    def workflow_index_click_search(self):
        return self.wait_for_and_click_selector(
            '.workflows-list input.search-query[data-description="filter text input"]'
        )

    def workflow_index_get_current_filter(self):
        filter_element = self.components.workflows.search_box.wait_for_and_click()
        return self.get_input_value(filter_element)

    def workflow_index_search_for(self, search_term=None):
        return self._inline_search_for(
            self.navigation.workflows.search_box,
            search_term,
            escape_to_clear=True,
        )

    def workflow_index_click_import(self):
        return self.components.workflows.import_button.wait_for_and_click()

    def workflow_rename(self, new_name, workflow_index=0):
        workflow = self.workflow_card_element(workflow_index=workflow_index)
        self.hover(workflow)
        workflow.find_element(By.CSS_SELECTOR, ".g-card-rename").click()
        self.rename_modal_rename("workflow", new_name)

    def workflow_delete_by_name(self, name: str):
        """Delete the workflow titled ``name`` (else the only one whose title contains it)."""
        workflows = self.navigation.workflows

        def click_delete(card: WebElementProtocol) -> None:
            # Every card renders its own (hidden) menu, so the item must come from this card.
            delete_item = card.find_element(*workflows.delete_button.element_locator)
            # A retry finds the menu already open, and a second click would close it.
            if not delete_item.is_displayed():
                card.find_element(*workflows.workflow_drop_down.element_locator).click()
                self._wait_on(
                    delete_item.is_displayed, f"delete item of workflow [{name}]", wait_type=self.wait_types.UX_RENDER
                )
            delete_item.click()

        self._with_workflow_card(name, click_delete)
        self.components.confirm_dialog.ok_button.wait_for_and_click()

    def workflow_bookmark_by_name(self, name: str):
        """Bookmark the workflow titled ``name`` (else the only one whose title contains it)."""
        self._workflow_card_action(name, self.navigation.workflows.bookmark_link(action="add"))

    @retry_during_transitions
    def workflow_index_name(self, workflow_index=0):
        workflow = self.workflow_card_element(workflow_index=workflow_index)
        return workflow.find_element(By.CSS_SELECTOR, '[id^="g-card-title-"] a').text

    def select_dropdown_item(self, option_title):
        menu_element = self.wait_for_selector_visible(".dropdown-menu.show")
        menu_options = menu_element.find_elements(By.CSS_SELECTOR, "a.dropdown-item")
        for menu_option in menu_options:
            if option_title in menu_option.text:
                menu_option.click()
                return True

    def workflow_share_click(self):
        self.components.workflows.share_button.wait_for_and_click()

    def workflow_card_download_href(self, name: str) -> str:
        """The absolute URL behind the Download button on the card of workflow ``name``."""
        download = self.navigation.workflows.download_button.element_locator

        def download_href(card: WebElementProtocol) -> str:
            href = card.find_element(*download).get_attribute("href")
            assert href, f"Download button of workflow [{name}] has no href"
            # Selenium resolves the attribute against the page, Playwright returns it as written.
            return urljoin(self.current_url, href)

        return self._with_workflow_card(name, download_href)

    def workflow_index_view_external_link(self, workflow_index=0):
        self.components.workflows.workflow_drop_down.wait_for_and_click()
        self.components.workflows.view_external_link.wait_for_and_click()

    @retry_during_transitions
    def workflow_index_click_tag_display(self, workflow_index=0):
        workflow_element = self.workflow_card_element(workflow_index=workflow_index)
        workflow_element.find_element(By.CSS_SELECTOR, ".stateless-tags .headless-multiselect .toggle-button").click()

    def workflow_index_add_tag(self, tag: str, workflow_index: int = 0):
        self.workflow_index_click_tag_display(workflow_index=workflow_index)
        self.tagging_add([tag])

    @retry_during_transitions
    def workflow_index_tags(self, workflow_index=0):
        tag_spans = self.workflow_index_tag_elements(workflow_index=workflow_index)
        tags = []
        for tag_span in tag_spans:
            tags.append(tag_span.text)
        return tags

    @retry_during_transitions
    def workflow_index_tag_elements(self, workflow_index=0):
        workflow_row_element = self.workflow_card_element(workflow_index)
        tag_display = workflow_row_element.find_element(By.CSS_SELECTOR, ".stateless-tags")
        tag_spans = tag_display.find_elements(By.CSS_SELECTOR, ".tag")
        return tag_spans

    @retry_during_transitions
    def workflow_index_click_tag(self, tag, workflow_index=0):
        tag_spans = self.workflow_index_tag_elements(workflow_index=workflow_index)
        clicked = False
        for tag_span in tag_spans:
            if tag_span.text == tag:
                tag_span.click()
                clicked = True
                break
        if not clicked:
            raise KeyError(f"Failed to find tag {tag} on workflow with index {workflow_index}")

    def workflow_import_submit_url(self, url):
        """Import a workflow from ``url`` via the import wizard; call from the workflow import page."""
        # Click the "Fetch URL" card to select that import method
        # (auto-navigates to the URL input step)
        self.components.workflows.import_url_link.wait_for_and_click()
        # Enter the URL
        url_element = self.wait_for_selector_visible("#workflow-import-url-input")
        url_element.send_keys(url)
        # Wait a moment for validation to occur
        self.sleep_for(self.wait_types.UX_RENDER)
        # Wait for the Import button to become enabled (it's disabled until URL is valid)
        import_button = self.wait_for_selector_clickable(".wizard-actions .go-next-btn.btn-primary:not([disabled])")
        # Click the wizard's Import button
        import_button.click()
        # Wait for workflow list to appear after import completes
        self.components.workflows.workflow_cards.wait_for_visible()

    def tagging_add(self, tags, auto_closes=True, parent_selector=""):
        for i, tag in enumerate(tags):
            if auto_closes or i == 0:
                tag_area_selector = f"{parent_selector}.headless-multiselect input[type='text']"
                tag_area = self.wait_for_selector_clickable(tag_area_selector)
                tag_area.click()

            tag_area.send_keys(tag)
            self.send_enter(tag_area)
        self.send_escape(tag_area)

    def workflow_run_with_id(self, workflow_id: str):
        self.workflow_index_open()
        self.components.workflows.run_button_by_id(id=workflow_id).wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)

    def workflow_run_with_name(self, name: str):
        """Open the run form of the workflow titled ``name`` (else the only one whose title contains it)."""
        self._workflow_card_action(name, self.navigation.workflows.run_button)
        # Callers expect the run form rendered; they don't all wait on the same element.
        self.sleep_for(self.wait_types.UX_RENDER)

    def workflow_run_specify_inputs(self, inputs: dict[str, Any]):
        """Select a dataset or collection by hid for each input label, in the simplified or expanded run form."""
        workflow_run = self.components.workflow_run
        workflow_run.run_workflow.wait_for_visible()
        # Expanded form tool steps also carry data-label attributes; step-label names only input steps.
        simplified = workflow_run.expanded_form.is_absent
        for label, value in inputs.items():
            if simplified:
                input_field = workflow_run.input_select_field(label=label)
            else:
                input_field = workflow_run.input_data_div(label=css_attribute_value(label))
            input_div_element = input_field.wait_for_visible()
            hid = value["hid"]
            self.select_set_value(input_div_element, f"{hid}: ")

    def workflow_run_submit(self):
        self.components.workflow_run.run_workflow_disabled.wait_for_absent()
        self.components.workflow_run.run_workflow.wait_for_and_click()

    def workflow_run_wait_for_ok(self, hid: int, expand: bool = False) -> None:
        """Wait for a workflow output to be ok in the history panel, optionally expanding it."""
        timeout = self.wait_length(self.wait_types.JOB_COMPLETION)
        item = self.content_item_by_attributes(hid=hid, state="ok")
        item.wait_for_present(timeout=timeout)
        if expand:
            item.title.wait_for_and_click()

    def workflow_run_ensure_expanded(self):
        workflow_run = self.components.workflow_run
        # Wait for the form to load first - both forms have the run_workflow button
        workflow_run.run_workflow.wait_for_visible()
        if workflow_run.expanded_form.is_absent:
            workflow_run.runtime_setting_button.wait_for_and_click()
            expand_link = workflow_run.expand_form_link.wait_for_clickable()
            # A plain click doesn't work reliably on GButton components due to
            # an internal tooltip element - move to the element first.
            self.move_to_and_click(expand_link)
            workflow_run.expanded_form.wait_for_visible()

    def workflow_run_switch_to_simple_form(self):
        self.components.workflow_run.simple_form_toggle.wait_for_and_click()
        self.components.workflow_run.expanded_form.wait_for_absent()

    def workflow_create_new(
        self, annotation: str | None = None, clear_placeholder: bool = False, save_workflow: bool = True
    ):
        self.workflow_index_open()
        self.sleep_for(self.wait_types.UX_RENDER)
        self.click_button_new_workflow()
        self.sleep_for(self.wait_types.UX_RENDER)
        name = self._get_random_name()
        name_component = self.components.workflow_editor.edit_name
        if clear_placeholder:
            name_component.wait_for_visible().clear()
        name_component.wait_for_and_send_keys(name)
        annotation = annotation or self._get_random_name()
        self.workflow_editor_set_annotation(annotation)
        if save_workflow:
            self.assert_workflow_has_changes_and_save()
        return name

    def workflow_editor_set_annotation(self, annotation: str):
        self.components.workflow_editor.edit_annotation.wait_for_and_clear_and_send_keys(annotation)

    def workflow_editor_open_best_practices(self):
        """Open the editor's Best Practices panel unless already open."""
        sections = self.components.workflow_editor.best_practices.sections
        if sections.is_absent or not sections.is_displayed:
            self.components.workflow_editor.tool_bar.best_practices.wait_for_and_click()
        sections.wait_for_present()

    def workflow_editor_best_practices(self) -> dict[str, str]:
        """Open the editor's Best Practices panel; return each check's status (``ok``/``warning``) by name."""
        self.workflow_editor_open_best_practices()
        sections = self.components.workflow_editor.best_practices.sections
        return {
            section.get_attribute("data-description").removeprefix("linting "): section.get_attribute(
                "data-lint-status"
            )
            for section in sections.all()
        }

    def workflow_editor_add_tags(self, tags: list[str]):
        """Add ``tags`` from the editor's Attributes panel (Tags > Add Tags); the editor saves tags at once."""
        if not tags:
            return
        editor = self.components.workflow_editor
        if editor.edit_name.is_absent:
            editor.tool_bar.attributes.wait_for_and_click()
        editor.edit_tags_toggle.wait_for_and_click()
        self.tagging_add(tags, parent_selector=f"{self.navigation.workflow_editor.attributes_panel.selector} ")

    def invocation_index_table_elements(self):
        invocations = self.components.invocations
        invocations.invocations_table.wait_for_visible()
        return invocations.invocations_table_rows.all()

    def invocation_open_latest(self):
        """Open the most recent invocation from the invocations panel, then close the panel."""
        self.home()
        invocations = self.components.invocations
        self._ensure_panel_open(invocations.invocations_panel_list, invocations.activity.wait_for_and_click)

        invocations.state_details.assert_absent()
        invocations.invocations_panel_list_items.wait_for_and_click()
        invocations.state_details.wait_for_visible()

        invocations.activity.wait_for_and_click()

    def open_toolbox(self) -> None:
        """Open the Tools activity panel (tool search and sections), in the analysis view or workflow editor."""
        self.sleep_for(self.wait_types.UX_RENDER)

        def click_activity() -> None:
            if self.components.tools.tools_activity_workflow_editor.is_absent:
                self.components.tools.activity.wait_for_and_click()
            else:
                self.components.tools.tools_activity_workflow_editor.wait_for_and_click()

        self._ensure_panel_open(self.components._.toolbox_panel, click_activity)

    def _ensure_panel_open(self, panel: SmartTarget, open_panel: Callable[[], None]) -> None:
        """Open ``panel`` if hidden, retrying once: a click that lands while the activity bar is
        still settling can leave the default panel open instead."""

        def ensure_open() -> None:
            if panel.is_absent or not panel.is_displayed:
                open_panel()
            panel.wait_for_visible()

        retry_call_during_transitions(
            ensure_open,
            attempts=0,
            exception_check=lambda exception: isinstance(exception, SeleniumTimeoutException)
            or exception_seems_to_indicate_transition(exception),
        )

    def swap_to_tool_panel(self, panel_id: str) -> None:
        tool_panel = self.components.tool_panel
        tool_panel.views_button.wait_for_and_click()
        tool_panel.views_menu_item(panel_id=panel_id).wait_for_and_click()

    def swap_to_tool_panel_edam_operations(self) -> None:
        self.swap_to_tool_panel("ontology:edam_operations")

    def tool_open(self, tool_id, outer=False):
        self.open_toolbox()

        self.components.tools.clear_search.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)

        self.components.tools.search.wait_for_and_send_keys(f"id:{tool_id}")

        if outer:
            tool_link = self.components.tool_panel.outer_tool_link(tool_id=tool_id)
        else:
            tool_link = self.components.tool_panel.tool_link(tool_id=tool_id)
        tool_element = tool_link.wait_for_present()
        self.scroll_into_view(tool_element)
        tool_link.wait_for_and_click()

    def datasource_tool_open(self, tool_id):
        tool_link = self.components.tool_panel.data_source_tool_link(tool_id=tool_id)
        tool_element = tool_link.wait_for_present()
        self.scroll_into_view(tool_element)
        tool_link.wait_for_and_click()

    def run_environment_test_tool(self, inttest_value="42", select_storage: str | None = None):
        self.home()
        self.tool_open("environment_variables")
        if select_storage:
            self.components.tool_form.storage_options.wait_for_and_click()
            self.select_storage(select_storage)
        self.tool_set_value("inttest", inttest_value)
        self.tool_form_execute()

    def select_storage(self, storage_id: str) -> None:
        selection_component = self.components.preferences.object_store_selection
        selection_component.option_cards.wait_for_present()
        button = selection_component.option_card_select(object_store_id=storage_id)
        if not button.is_absent:
            button.wait_for_and_click()
        if not selection_component.confirm_button.is_absent:
            selection_component.confirm_button.wait_for_and_click()
        selection_component.option_cards.wait_for_absent_or_hidden()

    def select_history_storage(self, storage_id: str) -> None:
        self.components.history_panel.storage_location_button.wait_for_and_click()
        selection_component = self.components.history_panel.object_store_selection
        selection_component.option_cards.wait_for_present()
        button = selection_component.option_card_select(object_store_id=storage_id)
        if not button.is_absent:
            button.wait_for_and_click()
        if not selection_component.confirm_button.is_absent:
            selection_component.confirm_button.wait_for_and_click()
        selection_component.option_cards.wait_for_absent_or_hidden()

    def create_page_and_edit(self, name=None, slug=None, screenshot_name=None):
        name = self.create_page(name=name, slug=slug, screenshot_name=screenshot_name)
        self.components.pages.editor.markdown_editor.wait_for_visible()
        return name

    def create_page(self, name=None, slug=None, screenshot_name=None):
        name = name or self._get_random_name(prefix="page")
        slug = slug = self._get_random_name(prefix="pageslug")
        self.components.pages.create.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_TRANSITION)
        self.screenshot("before_title_input")
        self.components.pages.title_input.wait_for_and_send_keys(name)
        self.sleep_for(self.wait_types.UX_RENDER)
        self.screenshot("before_slug_input")
        self.components.pages.slug_input.wait_for_and_send_keys(slug)
        self.sleep_for(self.wait_types.UX_RENDER)
        self.screenshot_if(screenshot_name)
        self.components.pages.submit.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)
        return name

    def tool_parameter_div(self, expanded_parameter_id):
        return self.components.tool_form.parameter_div(parameter=expanded_parameter_id).wait_for_clickable()

    @retry_during_transitions
    def tool_parameter_edit_rules(self):
        rules_div_element = self.tool_parameter_div("rules")
        edit_button_element = rules_div_element.find_element(By.CSS_SELECTOR, ".form-rules-edit button")
        edit_button_element.click()

    def tool_set_value(self, expanded_parameter_id, value, expected_type=None, multiple=False):
        div_element = self.tool_parameter_div(expanded_parameter_id)
        assert div_element
        if expected_type in ["select", "data", "data_collection"]:
            select_field = self.components.tool_form.parameter_data_select(
                parameter=expanded_parameter_id
            ).wait_for_visible()
            self.select_set_value(select_field, value, multiple=multiple)
        else:
            input_element = div_element.find_element(By.CSS_SELECTOR, "input")
            # Clear default value
            input_element.clear()
            input_element.send_keys(value)

    def tool_form_select_collection(self, expanded_parameter_id, name):
        ToolFormFiller(self).enter_collection_mode(expanded_parameter_id)
        # multiple=True sends escape so the select's dropdown closes rather than lingering open
        self.tool_form_select_data(expanded_parameter_id, name, multiple=True)

    def form_field(self, parameter: str) -> WebElementProtocol:
        """Wait for and return form element ``parameter``'s ``.ui-form-field``."""
        return self.components.tool_form.parameter_field(parameter=parameter).wait_for_visible()

    @staticmethod
    def form_field_kind(field: WebElementProtocol) -> str:
        """Widget kind of a ``.ui-form-field``: boolean, color, drill_down, checkboxes, radio, select or text."""
        field_type = field.get_attribute("data-type") or ""
        if field_type in ("boolean", "color", "drill_down"):
            return field_type
        display = field.get_attribute("data-display")
        if display in ("checkboxes", "radio"):
            return display
        if field.find_elements(By.CSS_SELECTOR, ".multiselect"):
            return "select"
        return "text"

    def form_field_value(self, field: WebElementProtocol) -> str:
        """Value of a ``.ui-form-field`` as ``form_element_set_value`` takes it; lists joined by ``, ``."""
        kind = self.form_field_kind(field)
        if kind == "boolean":
            return str(field.find_element(By.CSS_SELECTOR, "input[type=checkbox]").is_selected()).lower()
        if kind == "checkboxes":
            boxes = field.find_elements(By.CSS_SELECTOR, ".g-checkbox-group input[type=checkbox]")
            return ", ".join(box.get_attribute("value") or "" for box in boxes if box.is_selected())
        if kind == "radio":
            radios = field.find_elements(By.CSS_SELECTOR, "input[type=radio]")
            return next((radio.get_attribute("value") or "" for radio in radios if radio.is_selected()), "")
        if kind == "drill_down":
            options = field.find_elements(By.CSS_SELECTOR, '[id^="drilldown-option-"]')
            return ", ".join(
                (option.get_attribute("id") or "").removeprefix("drilldown-option-")
                for option in options
                if option.is_selected()
            )
        if kind == "select":
            chosen = field.find_elements(By.CSS_SELECTOR, ".multiselect__single, .multiselect__tag")
            return ", ".join(option.text.strip() for option in chosen)
        inputs = field.find_elements(By.CSS_SELECTOR, "input:not([type=checkbox]):not(.multiselect__input), textarea")
        return (inputs[0].get_attribute("value") or "") if inputs else ""

    def form_element_value(self, parameter: str) -> str:
        """Value of form element ``parameter``, see ``form_field_value``."""
        return self.form_field_value(self.form_field(parameter))

    def form_element_set_value(self, parameter: str, value):
        """Set form element ``parameter``; checkboxes and drill-downs take a value or list of values."""
        tool_form = self.components.tool_form
        kind = self.form_field_kind(self.form_field(parameter))
        if kind == "checkboxes":
            boxes = tool_form.parameter_checkbox_input(parameter=parameter).all()
            for option_value in value if isinstance(value, list) else [value]:
                matched = [box for box in boxes if box.get_attribute("value") == option_value]
                assert matched, f"No checkbox with value '{option_value}' in param {parameter}"
                if not matched[0].is_selected():
                    self.execute_script_click(matched[0])
        elif kind == "radio":
            radios = self.form_field(parameter).find_elements(By.CSS_SELECTOR, "input[type=radio]")
            matched = [radio for radio in radios if radio.get_attribute("value") == value]
            assert matched, f"No radio with value '{value}' in param {parameter}"
            self.execute_script_click(matched[0])
        elif kind == "drill_down":
            # option ids use option names, so this only works where name == value
            for option_value in value if isinstance(value, list) else [value]:
                option = tool_form.parameter_drilldown_option(
                    parameter=parameter, value=option_value
                ).wait_for_present()
                if not option.is_selected():
                    self.execute_script_click(option)
        elif kind == "boolean":
            self.tool_form_set_switch(parameter, str(value).lower() in ("true", "1", "yes"))
        elif kind == "select":
            self.tool_set_value(parameter, str(value), expected_type="select")
        elif kind == "color":
            self.set_element_value(tool_form.parameter_color_input(parameter=parameter).wait_for_present(), str(value))
        else:
            self.set_element_value(tool_form.parameter_text_input(parameter=parameter).wait_for_present(), str(value))

    def tool_form_parameters(
        self, tool_id: str | None = None, tool_version: str | None = None, job_id: str | None = None
    ) -> list[ToolFormParameter]:
        """Describe a tool's form fields (path, label, type, value, options) for the current history.

        With ``job_id``, describe the rerun form instead: the fields hold that job's settings.
        """
        if job_id:
            suffix = f"?{urlencode({'tool_version': tool_version})}" if tool_version else ""
            build = self.api_get(f"jobs/{job_id}/build_for_rerun{suffix}")
        else:
            if not tool_id:
                raise ValueError("pass tool_id or job_id")
            query = {"history_id": self.current_history_id()}
            if tool_version:
                query["tool_version"] = tool_version
            build = self.api_get(f"tools/{quote(tool_id, safe='')}/build?{urlencode(query)}")
        return tool_form_parameters_from_build(build["inputs"])

    def tool_form_fill(self, values: dict[str, Any] | None = None, data: dict[str, int | str] | None = None) -> None:
        """Fill the open tool form by parameter path, such as ``cond|param`` or ``repeat_0|param``.

        ``values`` sets non-data parameters, detecting each one's widget. ``data`` selects a dataset or
        collection per parameter, by integer hid, digit-only string hid, or option label such as
        ``"3: reads.fq"``. Adds the repeat instances the paths need, expands sections, and retries
        parameters a conditional reveals late.
        ``values`` paths the form never shows, such as inactive conditional cases, are skipped.
        """
        ToolFormFiller(self).fill(values, data)

    def tool_form_set_parameter(self, expanded_parameter_id: str, value: Any) -> None:
        """Set a non-data parameter of the open tool form by path, detecting its widget type."""
        ToolFormFiller(self).set_parameter(expanded_parameter_id, value)

    def tool_form_generate_tour(self):
        self.components.tool_form.options.wait_for_and_click()
        self.components.tool_form.generate_tour.wait_for_and_click()

    def tool_form_execute(self):
        self.components.tool_form.execute.wait_for_and_click()

    def tool_form_set_switch(self, parameter: str, value: bool = True) -> None:
        """Set a switch on the open tool form by clicking it as a user would."""
        tool_form = self.components.tool_form
        checkbox = tool_form.parameter_checkbox_input(parameter=parameter).wait_for_present()
        if checkbox.is_selected() != value:
            # The GCheckbox root is a <label> wrapping the input, so clicking it toggles the
            # switch whether or not it renders label text.
            tool_form.parameter_switch(parameter=parameter).wait_for_and_click()
        assert checkbox.is_selected() == value, f"switch {parameter!r} not set to {value} after clicking it"

    def tool_form_set_use_cached_job(self, value: bool = True) -> None:
        """Set the open tool form's "Attempt to re-use jobs with identical parameters?" switch."""
        self.tool_form_set_switch("use_cached_job", value)

    def tool_form_select_data(self, parameter: str, value: str, multiple: bool = False):
        select_field = self.components.tool_form.parameter_data_select(parameter=parameter)
        self.select_set_value(select_field, value, multiple=multiple)
        self.components.tool_form.parameter_data_select_dropdown(parameter=parameter).wait_for_absent_or_hidden()

    def tool_form_accepted_formats(self, parameter: str) -> list[str]:
        """Open data parameter's accepted formats list; return the datatypes it shows."""
        self.components.tool_form.parameter_data_formats_button(parameter=parameter).wait_for_and_click()
        formats = self.components.tool_form.parameter_data_format(parameter=parameter)
        formats.wait_for_visible()
        return [element.text.strip() for element in formats.all()]

    def tool_form_wait_for_batch_info(self, parameter: str, text: str) -> str:
        batch_info = self.components.tool_form.parameter_batch_info(parameter=parameter)

        def batch_info_with_text(driver=None):
            # the inline help link can render on its own line, collapse whitespace
            info = " ".join(batch_info.wait_for_text().split())
            return info if text in info else None

        return self._wait_on_custom(
            batch_info_with_text,
            f"batch info of parameter [{parameter}] to contain [{text}]",
        )

    def click_activity_workflow(self):
        self.components.workflows.activity.wait_for_and_click()

    def click_button_new_workflow(self):
        self.wait_for_and_click(self.navigation.workflows.selectors.new_button)

    # --- Page Editor helpers ---

    def navigate_to_page_editor(self, page_id):
        """Navigate to the unified editor for a standalone page."""
        self.get(f"pages/editor?id={page_id}")
        self.components.pages.history.editor.wait_for_visible()

    # --- History Page helpers ---

    def navigate_to_history_pages(self):
        """Navigate to the page list for the current history."""
        history_id = self.current_history_id()
        self.get(f"histories/{history_id}/pages")
        self.components.pages.history.list.wait_for_visible()

    def history_panel_click_edit_current_page(self):
        """Click page icon — waits for editor toolbar (non-WM path)."""
        self.components.history_panel.page_button.wait_for_and_click()
        self.components.pages.history.toolbar.wait_for_visible()

    def history_panel_click_view_current_page(self):
        """Click page icon — waits for WinBox window (WM-active path)."""
        self.components.history_panel.page_button.wait_for_and_click()
        self.window_manager_wait_for_window_count_at_least(1)

    def history_page_create(self, screenshot_name=None):
        """Click the create button on the page list. Returns to editor view."""
        self.components.pages.history.create_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)
        self.components.pages.history.toolbar.wait_for_visible()
        if screenshot_name:
            self.screenshot(screenshot_name)

    def history_page_editor_set_content(self, content):
        """Type content into the markdown editor textarea."""
        editor = self.components.pages.history.markdown_editor
        editor.wait_for_and_clear_and_send_keys(content)
        self.components.pages.history.unsaved_indicator.wait_for_visible()

    def history_page_save(self):
        """Click the save button and wait for save to complete."""
        save_btn = self.components.pages.history.save_button
        save_btn.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)
        self.components.pages.history.unsaved_indicator.assert_absent_or_hidden_after_transitions()

    def history_page_manage(self):
        """Click back button to return to page list."""
        self.components.pages.history.back_button.wait_for_and_click()
        self.components.pages.history.list.wait_for_visible()

    @retry_during_transitions
    def history_page_assert_item_count(self, n):
        """Assert the page list shows exactly n items."""
        items = self.components.pages.history.item.all()
        assert len(items) == n, f"Expected {n} page items, found {len(items)}"

    def history_page_open_revisions(self):
        """Click Revisions button in page toolbar."""
        self.components.pages.history.revisions_button.wait_for_and_click()
        self.components.pages.history.revision_list.wait_for_visible()
        self.components.pages.history.revision_item.wait_for_visible()

    @retry_during_transitions
    def history_page_assert_revision_count(self, n):
        """Assert the revision list shows exactly n items."""
        items = self.components.pages.history.revision_item.all()
        assert len(items) == n, f"Expected {n} revision items, found {len(items)}"

    def history_page_rename(self, page_type: str, new_name: str):
        """Rename page via RenameModal in toolbar."""
        self.components.pages.history.rename_button.wait_for_and_click()
        self.rename_modal_rename(page_type, new_name)

    def rename_modal_rename(self, item_type: str, new_name: str):
        """Rename via RenameModal: opens the rename modal, types new name, and submits."""
        # Clear via JS + dispatch Vue-compatible input event so nameModel is updated to empty,
        # then type the new name so each keystroke fires input events and updates nameModel.
        item_name_input = self.wait_for_selector(f"[data-description='{item_type} name input']")
        self.execute_script(
            "arguments[0].value = ''; arguments[0].dispatchEvent(new Event('input', {bubbles: true}));",
            item_name_input,
        )
        item_name_input.send_keys(new_name)

        self.wait_for_and_click_selector(".g-modal-confirm-buttons button:last-child")
        # Wait for the rename promise to resolve (modal closes in the finally block)
        self.wait_for_selector_absent_or_hidden(f"#{item_type}-name-input")

    def navigate_to_history_page_editor(self, history_id, page_id):
        """Open an existing history-attached page (notebook) in the editor (history mode)."""
        self.get(f"histories/{history_id}/pages/{page_id}")
        self.components.pages.history.toolbar.wait_for_visible()

    def notebook_click_extract_workflow(self):
        """Click the notebook editor's Extract Workflow toolbar action, wait for the form."""
        self.components.pages.history.extract_workflow_button.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_TRANSITION)
        self.components.workflow_extract._.wait_for_visible()

    def history_page_open_chat(self):
        """Click chat button in page toolbar, wait for chat panel visible."""
        self.components.pages.history.chat_button.wait_for_and_click()
        self.components.pages.history.chat_panel.wait_for_visible()

    @retry_during_transitions
    def click_history_options(self):
        component = self.components.history_panel.options_button_icon
        component.wait_for_and_click()

    def click_history_option_export_to_file(self):
        self.use_bootstrap_dropdown(option="export to file", menu="history options")

    def click_history_option_sharing(self):
        self.use_bootstrap_dropdown(option="share and manage access", menu="history options")

    def click_history_option_resume_paused_jobs(self):
        """Open History options > Resume Paused Jobs."""
        self.use_bootstrap_dropdown(option="resume paused jobs", menu="history options")

    def click_history_option_tool_references(self):
        """Open History options > Export Tool References and wait for the references."""
        self.use_bootstrap_dropdown(option="export tool references", menu="history options")
        self.components.citations._.reference.wait_for_visible()

    def navigate_to_history_view(self, history_id):
        """Open the history view page of history ``history_id``."""
        self.navigate_to(self.build_url(f"histories/view?id={history_id}"))

    def history_view_import(self, new_name=None):
        """Import the open history view's history: Import this history > Copy History."""
        self.components.history_view.import_button.wait_for_and_click()
        copy_modal = self.components.copy_history_modal
        if new_name is not None:
            copy_modal.name_input.wait_for_and_clear_aggressive_and_send_keys(new_name)
        copy_modal.copy_button.wait_for_and_click()
        copy_modal._.wait_for_absent_or_hidden()

    def history_panel_archive(self, screenshot_name: str | None = None) -> None:
        """Archive the current history: History options > Archive History > Archive history."""
        self.click_history_option(self.components.history_panel.options_archive_history)
        archive = self.components.histories.archive
        archive.archive_button.wait_for_visible()
        self.screenshot_if(screenshot_name)
        archive.archive_button.wait_for_and_click()
        archive.archived_alert.wait_for_visible()

    def navigate_to_archived_histories(self) -> None:
        """Open Histories > Archived Histories."""
        # not navigate_to_histories_page: that waits for a card, and My Histories may be empty
        self.navigate_to_histories_activity()
        self.components.histories.archived_tab.wait_for_and_click()
        self.components.histories.archived_tab_active.wait_for_visible()

    def histories_unarchive(self, history_id: str) -> None:
        """Unarchive a history from its card on Histories > Archived Histories, confirming the dialog."""
        card = self.components.histories.history_card.selector(history_id=history_id)
        card.unarchive.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        card.wait_for_absent_or_hidden()

    def click_history_option_extract_workflow(self):
        self.use_bootstrap_dropdown(option="extract workflow", menu="history options")

    def navigate_to_workflow_extraction(self):
        """Navigate to workflow extraction UI via history options menu."""
        self.click_history_option_extract_workflow()
        self.sleep_for(self.wait_types.UX_TRANSITION)
        self.components.workflow_extract._.wait_for_visible()

    def extract_workflow_set_name(self, name: str):
        """Set the workflow name in the extraction form."""
        self.components.workflow_extract.workflow_name_input.wait_for_and_clear_and_send_keys(name)

    def extract_workflow_submit(self):
        """Submit the extraction form and wait for the new workflow to open in the editor."""
        self.components.workflow_extract.create_button.wait_for_and_click()
        editor = self.components.workflow_editor
        editor.canvas_body.wait_for_visible()
        # The canvas renders before the workflow loads; let it finish before the test moves on.
        editor.canvas_loading.wait_for_absent()

    def extract_workflow_name_and_submit(self, name: str):
        """Set the workflow name and submit the extraction form."""
        self.extract_workflow_set_name(name)
        self.extract_workflow_submit()

    def extract_workflow_toggle_job(self, job_id: str) -> None:
        """Toggle the selection checkbox for a specific job card by job_id.

        The card's Bootstrap checkbox input is transparent and its label is empty (zero-size), so
        neither can take a regular click; click the input via script. Returns once the card
        shows the new state.
        """
        checkbox = self.components.workflow_extract.card_checkbox_by_job_id(job_id=job_id)
        element = checkbox.wait_for_present()
        was_selected = element.is_selected()
        self.execute_script_click(element)
        self._wait_on(
            lambda: checkbox.wait_for_present().is_selected() != was_selected,
            f"extraction card checkbox for job {job_id} to toggle",
            wait_type=WAIT_TYPES.UX_TRANSITION,
        )

    def extract_workflow_toggle_output_star(self, job_id: str) -> None:
        """Star/un-star the first output of the tool card for the given job.

        Raises if the star is disabled, as it is while its card is unchecked, since the click
        would do nothing. Returns once the star shows the new state.
        """
        star_target = self.components.workflow_extract.output_star_for_job(job_id=job_id)
        star = star_target.wait_for_present()
        assert not star.get_attribute("disabled"), f"star for job {job_id} is disabled — its card is unchecked"
        was_active = star_target.has_class("active")
        self.execute_script_click(star)
        self._wait_on(
            lambda: star_target.has_class("active") != was_active,
            f"output star for job {job_id} to toggle",
            wait_type=WAIT_TYPES.UX_TRANSITION,
        )

    def extract_workflow_rename_output(self, job_id: str, new_label: str) -> None:
        """Click the output label button, type a new label in the modal, and
        click the modal OK button. Requires the output to already be starred
        (label button is v-if=output.exposed)."""
        label_button = self.components.workflow_extract.output_label_for_job(job_id=job_id).wait_for_present()
        self.execute_script_click(label_button)
        self.rename_modal_rename("output", new_label)

    def extract_workflow_cancel_rename_output(self, job_id: str) -> None:
        """Open the rename modal, type some text, and dismiss without
        confirming. Asserts the modal closes without applying the rename."""
        label_button = self.components.workflow_extract.output_label_for_job(job_id=job_id).wait_for_present()
        self.execute_script_click(label_button)
        self.components.workflow_extract.output_rename_input.wait_for_and_clear_and_send_keys("discarded label")
        self.components.workflow_extract.output_rename_cancel.wait_for_and_click()
        self.components.workflow_extract.output_rename_input.wait_for_absent()

    def extract_workflow_rename_input(self, hid: int, new_name: str) -> None:
        """Rename the workflow input built from dataset ``hid`` via its card's pencil and the rename modal."""
        self.components.workflow_extract.input_rename_for_hid(hid=hid).wait_for_and_click()
        self.rename_modal_rename("input", new_name)

    def click_history_option(self, option_label_or_component):
        # Open menu
        self.click_history_options()

        if isinstance(option_label_or_component, str):
            raise AssertionError("option_label_or_component must be a component, strings no longer supported")
        else:
            option_component = option_label_or_component
            option_component.wait_for_and_click()

    # --- Keyboard helpers ---

    def platform_modifier_key(self) -> Key:
        """Return the modifier the client binds shortcuts to on this browser's platform.

        The browser decides this, not the machine running the tests, so the check
        is the one behind ``eventStore.isMac``.
        """
        is_mac = self.execute_script("return navigator.userAgent.toUpperCase().indexOf('MAC') >= 0;")
        return Key.META if is_mac else Key.CONTROL

    # --- Command palette helpers ---

    def command_palette_open(self) -> None:
        """Open the command palette from the masthead search button."""
        self.components.masthead.search.wait_for_and_click()
        self.command_palette_wait_for_open()

    def command_palette_toggle_with_shortcut(self) -> None:
        """Send ctrl/cmd + k, the palette's global shortcut, to whatever has focus.

        The palette component owns the shortcut listener and mounts only once the
        client has loaded the configuration, which can land after the masthead is
        up. Its ``<dialog>`` is in the DOM whenever the component is mounted, so
        waiting for it means the key press has a listener to reach.
        """
        self.components.command_palette._.wait_for_present()
        self.press("k", modifiers=[self.platform_modifier_key()])

    def command_palette_wait_for_open(self) -> None:
        self.components.command_palette.input.wait_for_visible()

    def command_palette_wait_for_closed(self) -> None:
        self.components.command_palette._.wait_for_absent_or_hidden()

    def command_palette_type(self, text: str) -> None:
        """Append to the palette input a character at a time, the way a user types.

        Tokens are parsed as they arrive, so ``h:`` leaves the input empty behind
        a scope badge and whatever follows is a query inside that scope.
        """
        self.components.command_palette.input.wait_for_and_send_keys(text)

    def command_palette_badge_text(self) -> str:
        """Text of the scope or action badge in front of the input."""
        return self.components.command_palette.badge.wait_for_text()

    @retry_during_transitions
    def command_palette_option_titles(self) -> list[str]:
        """Titles of the rendered result rows, in the order they are shown.

        The rows are replaced on every search, so the read is retried rather
        than left to raise out of whatever wait is polling it.
        """
        return [element.text for element in self.components.command_palette.option_title.all()]

    def command_palette_wait_for_input_value(self, value: str) -> None:
        """Wait for the palette input to hold exactly this text."""
        self._wait_on(
            lambda: self.components.command_palette.input.wait_for_value() == value,
            f"command palette input to hold [{value}]",
            wait_type=WAIT_TYPES.UX_TRANSITION,
        )

    def command_palette_wait_for_option(self, title: str) -> None:
        """Wait for a result row with this exact title.

        Searches are debounced and most of them reach the API, so this waits
        longer than a render.
        """
        self._wait_on(
            lambda: title in self.command_palette_option_titles(),
            f"command palette result titled [{title}]",
            wait_type=WAIT_TYPES.DATABASE_OPERATION,
        )

    def command_palette_click_option(self, title: str) -> None:
        """Run the result row with this title; the click bubbles from the title to the row."""
        self.command_palette_wait_for_option(title)
        self._command_palette_click_rendered_option(title)

    @retry_during_transitions
    def _command_palette_click_rendered_option(self, title: str) -> None:
        """Click a row already known to be rendered - the wait stays outside the retry."""
        for element in self.components.command_palette.option_title.all():
            if element.text == title:
                element.click()
                return
        raise AssertionError(f"No command palette result titled [{title}]")

    def command_palette_click_category(self, category_id: str) -> None:
        """Narrow the current root query to one category tab of the category row."""
        self.components.command_palette.category(category=category_id).wait_for_and_click()

    # --- Window Manager helpers ---

    def window_manager_toggle(self):
        """Click the window manager toggle button and wait for state change."""
        was_active = self.window_manager_is_active()
        self.components.masthead.window_manager.wait_for_and_click()
        self._wait_on(
            lambda driver=None: self.window_manager_is_active() != was_active,
            "window manager toggle state to change",
        )

    def window_manager_enable(self):
        """Enable the window manager (if not already active)."""
        if not self.window_manager_is_active():
            self.window_manager_toggle()

    def window_manager_disable(self):
        """Disable the window manager (if currently active)."""
        if self.window_manager_is_active():
            self.window_manager_toggle()

    @contextlib.contextmanager
    def window_manager_active(self):
        """Context manager: enable WM on entry, disable on exit."""
        self.window_manager_enable()
        try:
            yield
        finally:
            self.window_manager_disable()

    def window_manager_is_active(self) -> bool:
        """Check if the window manager is currently enabled via the masthead toggle class."""
        return self.components.masthead.window_manager.has_class("toggle")

    def window_manager_window_count(self) -> int:
        """Return number of open window manager windows."""
        return len(self.find_elements_by_selector(".window-manager-window"))

    def window_manager_wait_for_window_count(self, expected_count: int):
        """Wait until the expected number of window manager windows exist."""

        def check_count(driver=None):
            count = len(self.find_elements_by_selector(".window-manager-window"))
            return True if count == expected_count else None

        self._wait_on(check_count, f"window count to be {expected_count}")

    def window_manager_wait_for_window_count_at_least(self, minimum: int):
        """Wait until at least minimum window manager windows exist."""

        def check_count(driver=None):
            count = len(self.find_elements_by_selector(".window-manager-window"))
            return True if count >= minimum else None

        self._wait_on(check_count, f"window count to be at least {minimum}")

    @contextlib.contextmanager
    def window_manager_frame(self, index=0):
        """Context manager to switch into a window manager iframe by index.

        Usage:
            with self.window_manager_frame(0):
                self.wait_for_selector_visible(".dataset-view")
        """
        captured: list = []

        def has_enough_iframes(driver=None):
            elements = self.find_elements_by_selector(".window-manager-window iframe")
            if len(elements) > index:
                captured[:] = elements
                return True
            return None

        self._wait_on(has_enough_iframes, f"at least {index + 1} window manager iframes")
        try:
            self.switch_to_frame(captured[index])
            yield
        finally:
            self.switch_to_default_content()

    def window_manager_get_titles(self) -> list:
        """Return list of window titles from all open window manager windows."""
        elements = self.components.window_manager.title.all()
        return [el.text for el in elements]

    def window_manager_close_window(self, index=0):
        """Close a specific window manager window by index."""
        close_buttons = self.components.window_manager.close_button.all()
        assert len(close_buttons) > index, f"Expected at least {index + 1} close buttons, found {len(close_buttons)}"
        close_buttons[index].click()

    def window_manager_get_focused_title(self) -> str:
        """Return the title text of the currently focused window manager window."""
        return self.components.window_manager.focused_title.wait_for_text()

    def window_manager_click_focus_overlay(self, index=0):
        """Click the focus overlay of a window manager window to switch focus.

        Uses fire_mousedown to match the event the overlay actually listens for.
        """
        overlays = self.components.window_manager.focus_overlay.all()
        assert len(overlays) > index, f"Expected at least {index + 1} overlays, found {len(overlays)}"
        self.fire_mousedown(overlays[index])

    def window_manager_get_iframe_src(self, index=0) -> str:
        """Return the src attribute of a window manager iframe by index."""
        iframes = self.components.window_manager.iframe.all()
        assert len(iframes) > index, f"Expected at least {index + 1} iframes, found {len(iframes)}"
        return iframes[index].get_attribute("src") or ""

    def window_manager_focused_count(self) -> int:
        """Return the number of focused window manager windows."""
        return len(self.components.window_manager.focused.all())

    # avoids problematic ID and classes on markup
    def history_element(self, attribute_value, attribute_name="data-description", scope=".history-index"):
        return self.components._.by_attribute(name=attribute_name, value=attribute_value, scope=scope)

    # join list of attrs into css attribute selectors and append to base item selector
    def content_item_by_attributes(self, multi_history_panel=False, **attrs):
        suffix_list = [f'[data-{k}="{v}"]' for (k, v) in attrs.items() if v is not None]
        suffix = "".join(suffix_list)
        selector = self.components.history_panel.content_item.selector
        if multi_history_panel:
            selector = self.components.multi_history_panel.selector(suffix=suffix)
        return selector(suffix=suffix)

    def history_click_create_new(self):
        self.components.history_panel.new_history_button.wait_for_and_click()

    def history_click_editor_save(self):
        option = self.history_element("editor save button")
        option.wait_for_and_click()
        self.sleep_for(self.wait_types.UX_RENDER)

    def history_panel_click_copy_elements(self):
        self.use_bootstrap_dropdown(option="copy datasets", menu="history options")

    def use_bootstrap_dropdown(self, option=None, menu=None, scope=".history-index"):
        """uses bootstrap dropdown by data-description attributes"""
        if option is None:
            raise TypeError
        if menu is None:
            raise TypeError
        toggle = self.history_element(menu, scope=scope).descendant("button")
        self.wait_for_and_click(toggle)
        return self.history_element(option, scope=scope).wait_for_and_click()

    @retry_during_transitions
    def histories_click_advanced_search(self):
        search_selector = "#standard-search .advanced-search-toggle"
        self.wait_for_and_click_selector(search_selector)

    @edit_details
    def history_panel_add_tags(self, tags):
        """Add each tag in ``tags`` to the current history."""
        history_panel = self.components.history_panel
        self.tags_add_from_button(history_panel.tag_area_button, history_panel.tag_area_input, tags)

    def tags_add_from_button(self, tag_area_button, tag_area_input, tags):
        """Open a tag editor with ``tag_area_button`` and enter each tag in ``tags``."""
        tag_area_button.wait_for_and_click()
        input_element = tag_area_input.wait_for_visible()

        for tag in tags:
            input_element.send_keys(tag)
            self.send_enter(input_element)
            # StatelessTags appends to the parent's tags, so let the parent take this one before the next
            self.sleep_for(self.wait_types.UX_RENDER)

        self.send_escape(input_element)

    def history_panel_rename(self, new_name):
        """Rename the current history from the history panel's name editor."""
        editable_text_input_element = self.history_panel_name_input()
        # a simple .clear() doesn't work here since we perform a .blur because of that
        self.aggressive_clear(editable_text_input_element)
        editable_text_input_element.send_keys(new_name)
        self.send_enter(editable_text_input_element)
        return editable_text_input_element

    def history_panel_name_input(self):
        history_panel = self.components.history_panel
        edit_label = history_panel.history_name_edit_label
        # then, edit_label once clicked, will be replaced by an input field
        edit_label.wait_for_and_click()
        editable_text_input_element = history_panel.history_name_edit_input.wait_for_visible()
        return editable_text_input_element

    def history_panel_refresh_click(self):
        self.wait_for_and_click(self.navigation.history_panel.selectors.refresh_button)

    def history_panel_multi_operations_show(self):
        return self.wait_for_and_click(self.navigation.history_panel.multi_operations.selectors.show_button)

    def history_panel_muli_operation_select_hid(self, hid, history_id=None):
        item_selector = self.history_panel_item_selector(hid, wait=True, history_id=history_id)
        operation_radio_selector = f"{item_selector} .selector"
        self.wait_for_and_click_selector(operation_radio_selector)

    def history_panel_change_selected(self, operation: str, value: str):
        """Apply ``value`` to the selected history items through a Selection menu modal.

        ``operation`` is the menu item's data-description, e.g. "change data type" (needs Celery).
        """
        self.use_bootstrap_dropdown(option=operation, menu="selected content menu")
        modal = self.components.history_panel.multi_operations.operation_modal._(operation=operation)
        modal.item_selector.wait_for_visible()
        self.select_set_value(modal, value)
        modal.ok.wait_for_and_click()
        modal.wait_for_absent_or_hidden()

    def history_panel_multi_operation_action_click(self, action):
        # Maybe isn't needed?
        # self.sleep_for(WAIT_TYPES.UX_RENDER)
        self.wait_for_and_click(self.navigation.history_panel.multi_operations.selectors.action_button)

        @retry_during_transitions
        def _click_action_in_menu():
            menu_element = self.wait_for_visible(self.navigation.history_panel.multi_operations.selectors.action_menu)
            menu_element.find_element(By.LINK_TEXT, action.text).click()

        _click_action_in_menu()

    def history_panel_confirm_selected_operation(self, option: str) -> None:
        """Pick ``option`` (e.g. "hide option") from the Selection menu and confirm it."""
        self.use_bootstrap_dropdown(option=option, menu="selected content menu")
        self.components.confirm_dialog.ok_button.wait_for_and_click()
        self.components.confirm_dialog.ok_button.wait_for_absent_or_hidden()

    def history_panel_delete_selected(self, purge: bool = False):
        """Delete the selected history items from the Selection menu, permanently with ``purge``, and confirm."""
        self.history_panel_confirm_selected_operation("purge option" if purge else "delete option")

    def history_panel_undelete_selected(self) -> None:
        """Undelete the selected history items from the Selection menu and confirm."""
        self.history_panel_confirm_selected_operation("undelete option")

    def history_panel_hide_selected(self, unhide: bool = False) -> None:
        """Hide (or ``unhide``) the selected history items from the Selection menu and confirm."""
        self.history_panel_confirm_selected_operation("unhide option" if unhide else "hide option")

    def history_panel_item_delete(self, hid):
        """Delete history item ``hid`` with its trash button."""
        self.history_panel_item_component(hid=hid).delete_button.wait_for_and_click()

    def history_panel_item_copy_link(self, hid) -> str:
        """Click expanded item ``hid``'s Copy Link button; returns the copied download URL."""
        with self.capture_clipboard() as clipboard:
            self.history_panel_item_component(hid=hid).copy_link_button.wait_for_and_click()
            return clipboard.wait_for_text()

    def history_panel_item_show_related(self, hid):
        """Click expanded item ``hid``'s Show Related Items button; clicking it again clears the filter."""
        self.history_panel_item_component(hid=hid).highlight_button.wait_for_and_click()

    def history_panel_filter_text(self) -> str:
        """The history panel's filter text, e.g. ``related:1``."""
        return self.components.history_panel.search.wait_for_value()

    def history_panel_item_undelete(self, hid):
        """Undelete history item ``hid`` with its Undelete button; deleted items must be shown."""
        self.history_panel_item_component(hid=hid).undelete_button.wait_for_and_click()

    def history_panel_include_deleted(self):
        """Toggle the history panel's Include deleted filter (the deleted-items counter)."""
        self.components.history_panel.include_deleted_button.wait_for_and_click()

    def history_panel_item_unhide(self, hid):
        """Unhide history item ``hid`` with its Unhide button; hidden items must be shown."""
        self.history_panel_item_component(hid=hid).unhide_button.wait_for_and_click()

    def history_panel_include_hidden(self):
        """Toggle the history panel's Include hidden filter (the hidden-items counter)."""
        self.components.history_panel.include_hidden_button.wait_for_and_click()

    def history_panel_filter(self, text: str) -> None:
        """Replace the history panel's filter text with ``text``, e.g. ``deleted:true``."""
        self.components.history_panel.search.wait_for_and_clear_and_send_keys(text)

    def open_history_multi_view(self):
        """Open History Multiview from the history panel's histories menu."""
        self.components.history_panel.histories_operation_menu.wait_for_and_click()
        self.components.history_panel.multi_view_button.wait_for_and_click()

    def multi_history_copy_item(self, hid: int, from_history_id: str, to_history_id: str):
        """In Multiview, copy item ``hid`` by dragging it from one history's column onto another's."""
        panel = self.components.multi_history_panel
        source = panel.history_column_item(history_id=from_history_id, hid=hid).wait_for_visible()
        target = panel.history_column_drop_zone(history_id=to_history_id).wait_for_visible()
        self.drag_and_drop(source, target)

    def history_multi_view_display_collection_contents(self, collection_hid, collection_type="list"):
        self.open_history_multi_view()

        selector = self.history_panel_wait_for_hid_state(collection_hid, "ok", multi_history_panel=True)
        self.click(selector)
        for _ in range(len(collection_type.split(":")) - 1):
            selector = self.history_panel_wait_for_hid_state(1, "ok", multi_history_panel=True)
            self.click(selector)

        dataset_selector = self.history_panel_wait_for_hid_state(1, "ok", multi_history_panel=True)
        self.wait_for_and_click(dataset_selector)
        self.history_panel_wait_for_hid_state(1, "ok", multi_history_panel=True)

    def history_panel_item_edit(self, hid):
        self.display_dataset(hid)

        @retry_during_transitions
        def _click_edit_tab():
            self.components.dataset_view.edit_tab.wait_for_and_click()

        _click_edit_tab()
        self.components.edit_dataset_attributes._.wait_for_visible()

    def history_panel_collection_edit(self, hid: int):
        """Open collection ``hid``'s Edit Collection view (its pencil)."""
        self.history_panel_item_component(hid=hid).edit_button.wait_for_and_click()
        edit = self.components.edit_collection_attributes
        edit.attributes_tab.wait_for_visible()
        return edit

    def collection_edit_change_datatype(self, current: str, new: str):
        """On the collection edit view's Datatypes tab, change every element from ``current`` to ``new``."""
        edit = self.components.edit_collection_attributes
        edit.datatypes_tab.wait_for_and_click()
        edit.data_value(data_change=current).wait_for_and_click()
        edit.datatype_select_search.wait_for_and_send_keys(new)
        edit.datatype_select_search.wait_for_and_send_enter()
        edit.save_datatype_btn.wait_for_and_click()

    def collection_edit_convert(self, converter: str):
        """On the collection edit view's Convert tab, run the converter named ``converter`` on every element."""
        edit = self.components.edit_collection_attributes
        edit.convert_tab.wait_for_and_click()
        self.select_set_value(edit.converter_select, converter)
        edit.convert_btn.wait_for_and_click()

    def display_dataset(self, hid):
        """Show dataset ``hid`` in the center panel (the history item's eye icon)."""
        item = self.history_panel_item_component(hid=hid)
        item.display_button.wait_for_and_click()
        self.components.dataset_view._.wait_for_visible()

    def show_dataset_details(self, hid):
        """Open the Details tab for dataset ``hid`` in the center panel."""
        self.display_dataset(hid)
        # Find and click the Details tab
        details_tab_button = self.wait_for_selector_clickable(
            ".nav-item[title='View detailed information about this dataset'] > a.nav-link"
        )
        details_tab_button.click()
        self.components.dataset_details._.wait_for_visible()

    def show_dataset_visualizations(self, hid):
        self.display_dataset(hid)
        self.components.dataset_view.visualize_tab.wait_for_and_click()

    def dataset_display_applications(self, hid: int) -> list[tuple[str, list[str]]]:
        """Open dataset ``hid``'s Visualize tab; return (label, link texts) per display application, in page order."""
        self.show_dataset_visualizations(hid)
        self.components.visualization.display_applications.wait_for_present()
        items = self.components.visualization.display_application_items
        return [
            (
                item.find_element(*self.navigation.visualization.display_application_label.element_locator).text,
                [
                    link.text
                    for link in item.find_elements(
                        *self.navigation.visualization.display_application_links.element_locator
                    )
                ],
            )
            for item in items.all()
        ]

    def show_dataset_visualization(self, hid: int, visualization_id: str, screenshot_name: str | None = None):
        self.show_dataset_visualizations(hid)
        self.components.visualization.matched_plugin(id=visualization_id).wait_for_visible()
        self.screenshot_if(screenshot_name)
        self.components.visualization.matched_plugin(id=visualization_id).wait_for_and_click()

    def history_panel_item_view_dataset_details(self, hid):
        self.display_dataset(hid)
        self.show_dataset_details(hid)

    def history_panel_item_click_visualization_menu(self, hid):
        viz_button_selector = f"{self.history_panel_item_selector(hid)} .visualizations-dropdown"
        self.wait_for_and_click_selector(viz_button_selector)
        self.wait_for_selector_visible(f"{viz_button_selector} .dropdown-menu")

    def history_panel_item_available_visualizations_elements(self, hid):
        # Precondition: viz menu has been opened with history_panel_item_click_visualization_menu
        viz_menu_selectors = f"{self.history_panel_item_selector(hid)} a.visualization-link"
        return self.find_elements_by_selector(viz_menu_selectors)

    def history_panel_item_get_tags(self, hid):
        item_component = self.history_panel_item_component(hid=hid)
        item_component.wait_for_visible()
        return [e.text for e in item_component.alltags.all()]

    def history_panel_item_add_tags(self, hid, tags):
        """Expand dataset ``hid`` and add each tag in ``tags`` from its Add Tags button."""
        item_component = self.history_panel_ensure_showing_item_details(hid)
        self.tags_add_from_button(item_component.tag_area_button, item_component.tag_area_input, tags)

    def history_panel_item_available_visualizations(self, hid):
        # Precondition: viz menu has been opened with history_panel_item_click_visualization_menu
        return [e.text for e in self.history_panel_item_available_visualizations_elements(hid)]

    def history_panel_item_click_visualization(self, hid, visualization_name):
        # Precondition: viz menu has been opened with history_panel_item_click_visualization_menu
        elements = self.history_panel_item_available_visualizations_elements(hid)
        for element in elements:
            if element.text == visualization_name:
                element.click()
                return element

        raise ValueError(f"No visualization [{visualization_name}] found.")

    def history_panel_item_selector(self, hid, wait=False, history_id=None):
        history_id = history_id or self.current_history_id()
        contents = self.api_get(f"histories/{history_id}/contents")
        try:
            history_item = [d for d in contents if d["hid"] == hid][0]
        except IndexError:
            raise Exception(f"Could not find history item with hid [{hid}] in contents [{contents}]")
        history_item_selector = f"#{history_item['history_content_type']}-{history_item['id']}"
        if wait:
            self.wait_for_selector_visible(history_item_selector)
        return history_item_selector

    def modal_body_selector(self):
        return ".modal-body"

    def history_panel_item_body_component(self, hid, wait=False):
        details_component = self.history_panel_item_component(hid=hid).details
        if wait:
            details_component.wait_for_visible()
        return details_component

    def hda_click_primary_action_button(self, hid: int, button_key: str):
        self.history_panel_ensure_showing_item_details(hid)
        item_component = self.history_panel_item_component(hid=hid)
        button_component = item_component[f"{button_key}_button"]
        button_component.wait_for_and_click()

    def hda_click_details(self, hid: int):
        self.history_panel_item_view_dataset_details(hid)

    def history_panel_click_item_title(self, hid, **kwds):
        """Click history item ``hid``'s title to expand or collapse it; ``wait=True`` waits for the toggle."""
        item_component = self.history_panel_item_component(hid=hid)
        details_component = item_component.details
        details_displayed = not details_component.is_absent and details_component.is_displayed
        item_component.title.wait_for_and_click()

        if kwds.get("wait", False):
            if details_displayed:
                details_component.wait_for_absent_or_hidden()
            else:
                details_component.wait_for_visible()
                # details are clipped until the expand transition ends
                item_component.details_expanded.wait_for_present()
        return item_component

    def history_panel_ensure_showing_item_details(self, hid):
        if not self.history_panel_item_showing_details(hid):
            return self.history_panel_click_item_title(hid=hid, wait=True)
        else:
            return self.history_panel_item_component(hid=hid)

    def history_panel_item_showing_details(self, hid):
        item_component = self.history_panel_item_component(hid=hid)
        item_component.wait_for_present()
        if item_component.details.is_absent:
            return False
        return item_component.details.is_displayed

    def history_panel_build_list_auto(self, scope=".history-index"):
        return self.use_bootstrap_dropdown(option="auto build list", menu="selected content menu", scope=scope)

    def history_panel_build_list_advanced(self):
        return self.use_bootstrap_dropdown(option="advanced build list", menu="selected content menu")

    def history_panel_build_list_of_pairs(self):
        self.history_panel_build_list_advanced_and_select_builder("list:paired")
        list_wizard = self.components.collection_builders.list_wizard
        list_wizard.auto_pairing.wait_for_visible()
        list_wizard.wizard_next_button.wait_for_and_click()

    def history_panel_build_list_of_paired_or_unpaireds(self):
        self.history_panel_build_list_advanced_and_select_builder("list:paired_or_unpaired")
        list_wizard = self.components.collection_builders.list_wizard
        list_wizard.auto_pairing.wait_for_visible()
        list_wizard.wizard_next_button.wait_for_and_click()

    def history_panel_build_list_of_lists(self, screenshot_name: str | None = None):
        self.history_panel_build_list_advanced_and_select_builder("list:list", screenshot_name=screenshot_name)

    def history_panel_build_list_advanced_and_select_builder(self, builder: str, screenshot_name: str | None = None):
        self.history_panel_build_list_advanced()
        list_wizard = self.components.collection_builders.list_wizard
        list_wizard.which_builder(builder=builder).wait_for_and_click()
        self.screenshot_if(screenshot_name)
        list_wizard.wizard_next_button.wait_for_and_click()

    def history_panel_build_rule_builder_for_selection(self):
        self.history_panel_build_list_advanced()
        list_wizard = self.components.collection_builders.list_wizard
        list_wizard.which_builder_rules.wait_for_and_click()
        list_wizard.wizard_next_button.wait_for_and_click()

    def list_wizard_click_cell_and_send_keys(self, column_identifier: str, row_index: int, text: str):
        self.ag_grid_edit_cell(self.components.collection_builders.list_wizard, column_identifier, row_index, text)

    def ag_grid_edit_cell(
        self, grid: SmartComponent, column_identifier: str, row_index: int, text: str, clear: bool = False
    ):
        """Edit a cell of ``grid``, a component with ``cell`` and ``cell_input`` selectors."""
        grid.cell(row_index=row_index, column_identifier=column_identifier).wait_for_and_double_click()
        input = grid.cell_input(row_index=row_index, column_identifier=column_identifier)
        if clear:
            input.wait_for_and_clear_and_send_keys(text)
        else:
            input.wait_for_and_send_keys(text)
        self.send_enter(input.wait_for_present())

    def collection_builder_set_name(self, name):
        # small sleep here seems to be needed in the case of the
        # collection builder even though we wait for the component
        # to be clickable - which should make it enabled and should
        # allow send_keys to work. The send_keys occasionally doesn't
        # result in the name being filled out in the UI without this.
        self.sleep_for(WAIT_TYPES.UX_RENDER)
        self._wait_for_input_text_component_and_fill(self.components.collection_builders.name, name)

    def _wait_for_input_text_component_and_fill(self, component, text):
        target_element = component.wait_for_clickable()
        target_element.send_keys(text)

    def collection_builder_hide_originals(self):
        self.wait_for_and_click_selector('[data-description="hide original elements"]')

    def collection_builder_toggle_remove_extensions(self) -> None:
        """Flip the builder's "Remove file extensions?" switch (on by default)."""
        self.components.collection_builders.list_wizard.remove_extensions.wait_for_and_click()

    def collection_builder_rename_element(self, hid: int, name: str):
        """Rename list element ``hid`` in the flat list builder (click its name, type, enter)."""
        list_wizard = self.components.collection_builders.list_wizard
        list_wizard.element_name(hid=hid).wait_for_and_click()
        field = list_wizard.element_name_input(hid=hid).wait_for_visible()
        self.aggressive_clear(field)
        field.send_keys(name)
        self.send_enter(field)

    def collection_builder_create(self):
        list_wizard_create = self.components.collection_builders.list_wizard.create
        modal_create = self.components.collection_builders.modals.create
        if not list_wizard_create.is_absent:
            list_wizard_create.wait_for_and_click()
        else:
            modal_create.wait_for_and_click()

    def collection_builder_clear_filters(self):
        clear_filters = self.components.collection_builders.clear_filters
        clear_filters.wait_for_and_click()

    def collection_builder_click_paired_item(self, forward_or_reverse, item):
        assert forward_or_reverse in ["forward", "reverse"]
        forward_column = self.wait_for_selector_visible(f".{forward_or_reverse}-column .column-datasets")
        first_datset_forward = forward_column.find_elements(By.CSS_SELECTOR, "li")[item]
        first_datset_forward.click()

    def logout_if_needed(self):
        if self.is_logged_in():
            self.home()
            self.logout()

    def logout(self):
        """Log out through the masthead user menu and confirm the API sees no user."""
        self.components.masthead.logged_in_only.wait_for_visible()
        self.components.masthead.user.wait_for_and_click()
        self.components.masthead.logout.wait_for_and_click()
        try:
            self.components.masthead.logged_out_only.wait_for_visible()
        except SeleniumTimeoutException as e:
            message = "Clicked logout button but waiting for 'Log in or Registration' button failed, perhaps the logout button was clicked before the handler was setup?"
            raise self.prepend_timeout_message(e, message)
        assert (
            not self.is_logged_in()
        ), "Clicked to logged out and UI reflects a logout, but API still thinks a user is logged in."

    def run_tour(
        self,
        path: str,
        skip_steps: list[str] | None = None,
        sleep_on_steps: dict[str, int | float] | None = None,
        tour_callback: TourCallbackProtocol | None = None,
    ) -> None:
        skip_steps = skip_steps or []
        sleep_on_steps = sleep_on_steps or {}
        if tour_callback is None:
            tour_callback = NullTourCallback()
        self.home()
        with open(path) as f:
            tour_dict = yaml.safe_load(f)
        steps = tour_dict["steps"]
        for i, step in enumerate(steps):
            title = step.get("title", None)
            skip = False
            if skip_steps:
                for skip_step in skip_steps:
                    if title == skip_step:
                        skip = True

            if title in sleep_on_steps:
                time.sleep(sleep_on_steps[title])

            if skip:
                continue

            self.run_tour_step(step, i, tour_callback)

    def tour_wait_for_clickable_element(self, selector):
        return self.wait_for_selector_clickable(selector, wait_type=WAIT_TYPES.JOB_COMPLETION)

    def tour_wait_for_element_present(self, selector):
        return self.wait_for_selector(selector, wait_type=WAIT_TYPES.JOB_COMPLETION)

    def _clear_tooltip(self, tooltip_component):
        last_timeout: SeleniumTimeoutException | None = None
        for _ in range(2):
            if not tooltip_component.is_absent:
                self.hover_away()
            try:
                tooltip_component.wait_for_absent()
                return
            except SeleniumTimeoutException as e:
                last_timeout = e

        assert last_timeout
        message = "Failed to force current tool tip off screen, cannot test next tooltip."
        raise self.prepend_timeout_message(last_timeout, message)

    def get_tooltip_text(self, element, sleep=0, click_away=True):
        tooltip_balloon = self.components._.tooltip_balloon
        self._clear_tooltip(tooltip_balloon)
        self.hover(element)

        if sleep > 0:
            time.sleep(sleep)

        tooltip_element = tooltip_balloon.wait_for_visible()
        text = tooltip_element.text
        if click_away:
            self.click_center()
        return text

    @retry_during_transitions
    def assert_selector_absent_or_hidden_after_transitions(self, selector):
        """Variant of assert_selector_absent_or_hidden that retries during transitions.

        In the parent method - the element is found and then it is checked to see
        if it is visible. It may disappear from the page in the middle there
        and cause a StaleElement error. For checks where we care about the final
        resting state after transitions - this method can be used to retry
        during those transitions.
        """
        return self.assert_selector_absent_or_hidden(selector)

    @retry_during_transitions
    def assert_absent_or_hidden_after_transitions(self, selector_template: Target, **kwds: Any) -> None:
        """Variant of assert_absent_or_hidden that retries during transitions.

        See details above for more information about this.
        """
        super().assert_absent_or_hidden_after_transitions(selector_template, **kwds)

    def assert_not_fully_clipped(self, element: WebElementProtocol, what: str) -> None:
        """Assert ``element`` isn't clipped out of view by an ancestor with ``overflow: hidden`` or ``clip``.

        Selenium already counts an element that ``overflow: hidden`` clips away as not displayed; Playwright
        counts it as visible.
        Assumes the element is laid out in normal flow: a positioned element can escape such an ancestor.
        """
        assert not is_fully_clipped(self.execute_script, element), f"{what} is clipped out of view"

    def assert_tooltip_text(self, element, expected: str | HasText, sleep: int = 0, click_away: bool = True):
        if hasattr(expected, "text"):
            expected = cast(HasText, expected).text
        text = self.get_tooltip_text(element, sleep=sleep, click_away=click_away)
        assert text == expected, f"Tooltip text [{text}] was not expected text [{expected}]."

    def assert_tooltip_text_contains(self, element, expected: str | HasText, sleep: int = 0, click_away: bool = True):
        if hasattr(expected, "text"):
            expected = cast(HasText, expected).text
        text = self.get_tooltip_text(element, sleep=sleep, click_away=click_away)
        assert expected in text, f"Tooltip text [{text}] was not expected text [{expected}]."

    def assert_error_message(self, contains=None):
        self.components._.messages.error.wait_for_visible()
        elements = self.find_elements(self.components._.messages.selectors.error)
        return self.assert_message(elements, contains=contains)

    def assert_warning_message(self, contains=None):
        element = self.components._.messages["warning"]
        return self.assert_message(element, contains=contains)

    def assert_success_message(self, contains=None):
        element = self.components._.messages["done"]
        return self.assert_message(element, contains=contains)

    def assert_message(self, element, contains=None):
        if contains is not None:
            if isinstance(element, list):
                assert any(
                    contains in el.text for el in element
                ), f"{contains} was not found in {[el.text for el in element]}"
                return

            element = element.wait_for_visible()
            text = element.text
            if contains not in text:
                message = f"Text [{contains}] expected inside of [{text}] but not found."
                raise AssertionError(message)

    def assert_no_error_message(self):
        self.components._.messages.error.assert_absent_or_hidden()

    def run_tour_step(self, step: dict[str, Any], step_index: int, tour_callback: TourCallbackProtocol) -> None:
        element: WebElementProtocol | None = None
        element_str = step.get("element", None)
        if element_str is None:
            component = step.get("component", None)
            if component is not None:
                element_str = self.components.resolve_component_locator(component).locator

        preclick = step.get("preclick", [])
        if preclick is True:
            preclick = [element_str]

        for preclick_selector in preclick:
            print(f"(Pre)Clicking {preclick_selector}")
            self._tour_wait_for_and_click_element(preclick_selector)

        if element_str is not None:
            print(f"Waiting for element {element_str}")
            element = self.tour_wait_for_element_present(element_str)
            assert element is not None

        if (textinsert := step.get("textinsert", None)) is not None:
            assert element is not None, f"Tour step {step_index} has textinsert but no element"
            if "\t" in textinsert:
                # send_keys interprets \t as a Tab keypress, which moves focus
                # out of the element. Use JS to set the value directly instead.
                self.execute_script(
                    "arguments[0].value = arguments[1];"
                    "arguments[0].dispatchEvent(new Event('input', {bubbles: true}));",
                    element,
                    textinsert,
                )
            else:
                element.send_keys(textinsert)

        tour_callback.handle_step(step, step_index, element)

        postclick = step.get("postclick", [])
        if postclick is True:
            postclick = [element_str]
        for postclick_selector in postclick:
            print(f"(Post)Clicking {postclick_selector}")
            self._tour_wait_for_and_click_element(postclick_selector)

    @retry_during_transitions
    def _tour_wait_for_and_click_element(self, selector):
        element = self.tour_wait_for_clickable_element(selector)
        self.execute_script_click(element)

    @retry_during_transitions
    def wait_for_and_click_selector(self, selector):
        element = self.wait_for_selector_clickable(selector)
        element.click()
        return element

    @retry_during_transitions
    def wait_for_and_click(self, selector_template: Target, **kwds: Any) -> Any:
        return super().wait_for_and_click(selector_template, **kwds)

    @retry_during_transitions
    def wait_for_and_double_click(self, selector_template: Target, **kwds: Any) -> Any:
        return super().wait_for_and_double_click(selector_template, **kwds)

    def set_history_annotation(self, annotation, clear_text=False):
        toggle = self.history_element("editor toggle")
        toggle.wait_for_and_click()
        annotation_input = self.history_element("annotation input").wait_for_visible()
        if clear_text:
            annotation_input.clear()
        annotation_input.send_keys(annotation)
        self.history_click_editor_save()

    def ensure_history_annotation_area_displayed(self):
        annotation_area = self.components.history_panel.annotation_area
        annotation_icon = self.components.history_panel.annotation_icon

        if annotation_area.is_absent or not annotation_area.is_displayed:
            annotation_icon.wait_for_and_click()

    def select_set_value(self, container_selector_or_elem, value, multiple=False, clear_value=False):
        if hasattr(container_selector_or_elem, "selector"):
            container_selector_or_elem = container_selector_or_elem.selector
        if not hasattr(container_selector_or_elem, "find_element"):
            container_elem = self.wait_for_selector(container_selector_or_elem)
        else:
            container_elem = container_selector_or_elem
        if "multiselect__input" in (container_elem.get_attribute("class") or "").split():
            container_elem = container_elem.find_element(
                By.XPATH, "ancestor::*[contains(concat(' ', normalize-space(@class), ' '), ' multiselect ')][1]"
            )
        option_selector = "[role='option'] .multiselect__option span"
        trigger_elem = container_elem.find_element(By.CSS_SELECTOR, ".multiselect__select")
        self.scroll_into_view(trigger_elem)
        trigger_elem.click()
        try:
            text_input = container_elem.find_element(By.CSS_SELECTOR, "input.multiselect__input")
        except Exception:
            text_input = None
        if text_input:
            if clear_value:
                self.send_backspace(text_input)
                self.send_backspace(text_input)
            text_input.send_keys(value)
            # Let the option list filter on the typed value; the old options stay present meanwhile.
            self.sleep_for(WAIT_TYPES.UX_RENDER)
            # Enter takes the first match, which may only contain the value (txt -> metacyto_clr.txt).
            exact = [
                option
                for option in container_elem.find_elements(By.CSS_SELECTOR, option_selector)
                if option.text == value and option.is_displayed()
            ]
            if exact:
                exact[0].click()
            else:
                self.send_enter(text_input)
            if multiple:
                self.send_escape(text_input)
        else:
            self.sleep_for(WAIT_TYPES.UX_RENDER)
            elems = container_elem.find_elements(By.CSS_SELECTOR, option_selector)
            discovered_options = []
            found = False
            for elem in elems:
                elem_value = elem.text
                discovered_options.append(elem_value)
                if elem_value == value:
                    elem.click()
                    found = True
            assert found, f"Failed to find specified select value [{value}] in browser options [{discovered_options}]"

    def snapshot(self, description):
        """Test case subclass overrides this to provide detailed logging."""

    def open_history_editor(self, scope=".history-index"):
        panel = self.components.history_panel.editor.selector(scope=scope)
        if panel.annotation_input.is_absent:
            toggle = panel.toggle
            toggle.wait_for_and_click()
            editor = panel.form
            editor.wait_for_present()

    def close_history_editor(self, scope=".history-index"):
        toggle = self.components.history_panel.edit_toggle
        toggle.wait_for_and_click()
        editor = self.components.history_panel.editor.selector(scope=scope)
        self.assert_absent_or_hidden(editor)

    def share_ensure_by_user_available(self, sharing_component):
        sharing_component.share_with_multiselect.wait_for_visible()

    def share_unshare_with_user(self, sharing_component, email: str, api_name: str, item_id: str) -> None:
        """Unshare an item on its open sharing page and wait until the server has saved it.

        The page drops the user before the change is sent, and leaving the page at once can
        lose the request, so this waits on the sharing API (``api_name`` is e.g. ``histories``).
        """
        self.share_ensure_by_user_available(sharing_component)
        unshare_user_button = self.components.histories.sharing.unshare_with_user_button(email=email)
        unshare_user_button.wait_for_and_click()
        self.components.histories.sharing.submit_sharing_with.wait_for_and_click()
        unshare_user_button.wait_for_absent_or_hidden()

        def unshared(*_) -> bool:
            users_shared_with = self.api_get(f"{api_name}/{item_id}/sharing")["users_shared_with"]
            return email not in [user["email"] for user in users_shared_with]

        self._wait_on(unshared, f"{api_name} {item_id} to be unshared with {email}")

    def share_with_user(
        self,
        sharing_component,
        user_id=None,
        user_email=None,
        screenshot_before_submit=None,
        screenshot_after_submit=None,
        assert_valid=False,
        confirm_permissions_change=False,
    ):
        self.share_ensure_by_user_available(sharing_component)
        multiselect = sharing_component.share_with_multiselect.wait_for_and_click()
        sharing_component.share_with_input.wait_for_and_send_keys(user_id or user_email)
        self.send_enter(multiselect)

        self.screenshot_if(screenshot_before_submit)
        sharing_component.submit_sharing_with.wait_for_and_click()
        if confirm_permissions_change:
            sharing_component.permissions_change_required_how.wait_for_visible()
            sharing_component.permissions_change_required_ok.wait_for_and_click()

        if assert_valid:
            self.assert_no_error_message()

            xpath = f'//span[text()[contains(., "{user_email}")]]'
            self.wait_for_xpath_visible(xpath)
        self.screenshot_if(screenshot_after_submit)

    def create_file_source_template(self, instance: FileSourceInstance) -> str:
        self.navigate_to_user_preferences()
        template_id = instance.template_id
        preferences = self.components.preferences
        preferences.manage_file_sources.wait_for_and_click()
        file_source_instances = self.components.file_source_instances
        file_source_instances.index.create_button.wait_for_and_click()

        select_template = file_source_instances.create.select(template_id=template_id)
        select_template.wait_for_present()
        self.screenshot(f"user_file_source_select_{template_id}")
        select_template.wait_for_and_click()

        file_source_instances.create._.wait_for_present()
        self.screenshot(f"user_file_source_form_empty_{template_id}")
        self._fill_configuration_template(instance.name, instance.description, instance.parameters)
        self.screenshot(f"user_file_source_form_full_{template_id}")
        file_source_instances.create.submit.wait_for_and_click()

        file_source_instances = self.components.file_source_instances
        file_source_instances.index._.wait_for_present()
        self.screenshot(f"user_file_source_created_{template_id}")
        instances = self.api_get("file_source_instances")
        newest_instance = instances[-1]
        uri_root = newest_instance["uri_root"]
        return uri_root

    def create_object_store_template(self, instance: ObjectStoreInstance) -> str:
        self.navigate_to_user_preferences()
        template_id = instance.template_id
        preferences = self.components.preferences
        preferences.manage_object_stores.wait_for_and_click()
        object_store_instances = self.components.object_store_instances
        object_store_instances.index.create_button.wait_for_and_click()

        select_template = object_store_instances.create.select(template_id=template_id)
        select_template.wait_for_present()
        self.screenshot(f"user_object_store_select_{template_id}")
        select_template.wait_for_and_click()

        object_store_instances.create._.wait_for_present()
        self.screenshot(f"user_object_store_form_empty_{template_id}")
        self._fill_configuration_template(instance.name, instance.description, instance.parameters)
        self.screenshot(f"user_object_store_form_full_{template_id}")
        object_store_instances.create.submit.wait_for_and_click()
        object_store_instances.index._.wait_for_present()
        self.screenshot(f"user_object_store_created_{template_id}")
        instances = self.api_get("object_store_instances")
        newest_instance = instances[-1]
        object_store_id = newest_instance["object_store_id"]
        return object_store_id

    def _fill_configuration_template(
        self, name: str, description: str | None, parameters: list[ConfigTemplateParameter]
    ):
        self.components.tool_form.parameter_input(parameter="_meta_name").wait_for_and_send_keys(
            name,
        )
        if description:
            self.components.tool_form.parameter_textarea(parameter="_meta_description").wait_for_and_send_keys(
                description,
            )

        for parameter in parameters:
            form_type = parameter.form_element_type
            if form_type in ["integer", "string"]:
                # Inputs may be prefilled with the variable's default value.
                self.components.tool_form.parameter_input(parameter=parameter.name).wait_for_and_clear_and_send_keys(
                    str(parameter.value),
                )
            else:
                raise NotImplementedError("Configuration templates of type {form_type} not yet implemented")

    def tutorial_mode_activate(self):
        search_selector = "#gtn a"
        self.wait_for_and_click_selector(search_selector)
        self.wait_for_selector_visible("#gtn-screen")

    def shift_click(self, element: WebElementProtocol) -> None:
        """Shift-click an element. Works with both Selenium and Playwright."""
        if self._driver_impl.backend_type == "playwright":
            pw_driver = cast("HasPlaywrightDriver", self._driver_impl)
            pw_driver._unwrap_element(element).click(modifiers=["Shift"])
        else:
            self.action_chains().move_to_element(element).key_down(Keys.SHIFT).click().key_up(Keys.SHIFT).perform()

    def set_file_input(self, file_input: WebElementProtocol, test_path: str | list[str]) -> None:
        """Attach local files to a file input element, visible or not; a list needs a ``multiple`` input.

        Playwright types into an element rather than setting its value, so a file
        input there has to go through set_input_files.
        """
        if self._driver_impl.backend_type == "playwright":
            pw_driver = cast("HasPlaywrightDriver", self._driver_impl)
            pw_driver._unwrap_element(file_input).set_input_files(test_path)
        else:
            file_input.send_keys(test_path if isinstance(test_path, str) else "\n".join(test_path))

    def send_keys_to_page(self, *value: str) -> None:
        """Send keys to the currently focused element / page.

        Replaces action_chains().send_keys(...).perform() with a backend-agnostic impl.
        Accepts Selenium Keys constants and plain text, matching PlaywrightElement.send_keys semantics.
        """
        if self._driver_impl.backend_type == "playwright":
            pw_driver = cast("HasPlaywrightDriver", self._driver_impl)
            page = pw_driver.page
            all_chars = "".join(str(v) for v in value)
            has_special = any(c in SELENIUM_KEY_TO_PLAYWRIGHT for c in all_chars)
            if not has_special:
                page.keyboard.type(all_chars)
            else:
                modifiers: list[str] = []
                for char in all_chars:
                    pw_key = SELENIUM_KEY_TO_PLAYWRIGHT.get(char)
                    if pw_key and char in SELENIUM_MODIFIERS:
                        modifiers.append(pw_key)
                    elif pw_key:
                        combo = "+".join(modifiers + [pw_key])
                        page.keyboard.press(combo)
                        modifiers.clear()
                    else:
                        if modifiers:
                            combo = "+".join(modifiers + [char])
                            page.keyboard.press(combo)
                            modifiers.clear()
                        else:
                            page.keyboard.type(char)
        else:
            self.action_chains().send_keys(*value).perform()

    def mouse_drag(
        self,
        from_element: WebElementProtocol,
        to_element: WebElementProtocol | None = None,
        from_offset=(0, 0),
        to_offset=(0, 0),
        via_offsets: list[tuple[int, int]] | None = None,
    ):
        if self._driver_impl.backend_type == "playwright":
            pw_driver = cast("HasPlaywrightDriver", self._driver_impl)
            page = pw_driver.page
            pause_ms = int(self.wait_length(self.wait_types.UX_RENDER) * 1000)

            from_box = pw_driver._unwrap_element(from_element).bounding_box()
            assert from_box is not None
            cx = from_box["x"] + from_box["width"] / 2 + from_offset[0]
            cy = from_box["y"] + from_box["height"] / 2 + from_offset[1]

            page.mouse.move(cx, cy)
            page.mouse.down()
            page.wait_for_timeout(pause_ms)

            if via_offsets is not None:
                for offset in via_offsets:
                    cx += offset[0]
                    cy += offset[1]
                    page.mouse.move(cx, cy)
                    page.wait_for_timeout(pause_ms)

            if to_element is not None:
                to_box = pw_driver._unwrap_element(to_element).bounding_box()
                assert to_box is not None
                cx = to_box["x"] + to_box["width"] / 2
                cy = to_box["y"] + to_box["height"] / 2

            cx += to_offset[0]
            cy += to_offset[1]
            page.mouse.move(cx, cy)
            page.wait_for_timeout(pause_ms)
            page.mouse.up()
        else:
            chain = self.action_chains().move_to_element(from_element).move_by_offset(*from_offset)
            chain = chain.click_and_hold().pause(self.wait_length(self.wait_types.UX_RENDER))

            if via_offsets is not None:
                for offset in via_offsets:
                    chain = chain.move_by_offset(*offset).pause(self.wait_length(self.wait_types.UX_RENDER))

            if to_element is not None:
                chain = chain.move_to_element(to_element)

            chain = chain.move_by_offset(*to_offset).pause(self.wait_length(self.wait_types.UX_RENDER)).release()
            chain.perform()


class NotLoggedInException(SeleniumTimeoutException):
    def __init__(self, timeout_exception, user_info, dom_message):
        template = "Waiting for UI to reflect user logged in but it did not occur. API indicates no user is currently logged in. %s API response was [%s]. %s"
        msg = template % (dom_message, user_info, timeout_exception.msg)
        super().__init__(msg=msg, screen=timeout_exception.screen, stacktrace=timeout_exception.stacktrace)


class ClientBuildException(SeleniumTimeoutException):
    def __init__(self, timeout_exception: SeleniumTimeoutException):
        msg = f"Error waiting for Galaxy masthead to appear, this frequently means there is a problem with the client build and the Galaxy client is broken. {timeout_exception.msg}"
        super().__init__(msg=msg, screen=timeout_exception.screen, stacktrace=timeout_exception.stacktrace)
