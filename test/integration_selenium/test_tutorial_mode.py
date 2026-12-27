"""Tutorial mode with Galaxy served at the root URL.

The GTN webhook looks under ``/training-material/`` on Galaxy's own host to
decide whether the server proxies the GTN. That path is absolute, so the answer
only depends on Galaxy when Galaxy is served at the root URL, as it is here and
not in ``lib/galaxy_test/selenium``.

Both GTN sites are stubbed in the browser with ``page.route()``: the proxied
copy a production server would put in front of Galaxy, and the public site,
so no test waits on the network.
"""

from urllib.parse import (
    ParseResult,
    urlparse,
)

from galaxy_test.selenium.framework import (
    playwright_only,
    selenium_test,
)
from .framework import SeleniumIntegrationTestCase

PUBLIC_GTN_HOST = "training.galaxyproject.org"
TOOL_ID = "environment_variables"
GTN_PAGE = f"""<!DOCTYPE html>
<html>
  <body style="background: white">
    <nav id="top-navbar">Galaxy Training!</nav>
    <span class="tool" data-tool="{TOOL_ID}"><strong>Environment Variables</strong></span>
  </body>
</html>
"""
USES_ROUTE = "Uses Playwright page.route() to stand in for the GTN."


def _answer_as_gtn(route, request) -> None:
    """Answer as a GTN build would: its pages, its API description and nothing else."""
    path = urlparse(request.url).path
    if path == "/training-material/":
        route.fulfill(content_type="text/html", body=GTN_PAGE)
    elif path == "/training-material/api/swagger.json":
        route.fulfill(content_type="application/json", body="{}")
    else:
        route.fulfill(status=404, content_type="text/html", body="Not found")


def _answer_as_galaxy(route, request) -> None:
    route.continue_()


def _fail_request(route, request) -> None:
    route.abort()


class TestTutorialModeSeleniumIntegration(SeleniumIntegrationTestCase):
    ensure_registered = True

    @selenium_test
    @playwright_only(USES_ROUTE)
    def test_proxied_gtn_runs_tools(self) -> None:
        self._route_training_material(on_galaxy=_answer_as_gtn)
        tutorial_mode = self.components.tutorial_mode
        self.home()
        self.tutorial_mode_activate()

        embed_url = self._embed_url()
        assert not embed_url.netloc
        assert embed_url.path == "/training-material/"
        tutorial_mode.click_to_run_unavailable.assert_absent()
        with self.tutorial_mode_embed():
            tutorial_mode.proxied_gtn_body.wait_for_present()
            self.screenshot("tutorial_mode_proxied")
            tutorial_mode.tool_button(tool_id=TOOL_ID).wait_for_and_click()
        assert not self._public_gtn_requests, "a proxied GTN should not load the public site"

        tutorial_mode.overlay.wait_for_absent_or_hidden()
        self.components.tool_form.execute.wait_for_visible()
        assert f"tool_id={TOOL_ID}" in self.current_url
        self.screenshot("tutorial_mode_proxied_tool_form")

    @selenium_test
    @playwright_only(USES_ROUTE)
    def test_unproxied_gtn_opens_public_site(self) -> None:
        self._route_training_material(on_galaxy=_answer_as_galaxy)
        self.home()
        self.tutorial_mode_activate()

        self._assert_public_gtn_shown()
        self.screenshot("tutorial_mode_unproxied")

    @selenium_test
    @playwright_only(USES_ROUTE)
    def test_failed_proxy_check_opens_public_site(self) -> None:
        self._route_training_material(on_galaxy=_fail_request)
        self.home()
        self.tutorial_mode_activate()

        self._assert_public_gtn_shown()

    def _assert_public_gtn_shown(self) -> None:
        tutorial_mode = self.components.tutorial_mode
        embed_url = self._embed_url()
        assert embed_url.hostname == PUBLIC_GTN_HOST
        assert embed_url.path == "/training-material/"
        tutorial_mode.click_to_run_unavailable.wait_for_visible()
        with self.tutorial_mode_embed():
            tutorial_mode.gtn_navbar.wait_for_visible()
        assert self._public_gtn_requests, "the frame was not served by the stub of the public GTN"

    def _embed_url(self) -> ParseResult:
        """The address tutorial mode gave its frame, as written: relative for a proxied GTN."""
        return urlparse(self.components.tutorial_mode.embed.wait_for_present().get_attribute("src"))

    def _route_training_material(self, on_galaxy) -> None:
        """Stub the public GTN and let ``on_galaxy`` answer for ``/training-material/`` on Galaxy's host."""

        self._public_gtn_requests: list[str] = []

        def handle(route, request) -> None:
            if urlparse(request.url).hostname == PUBLIC_GTN_HOST:
                self._public_gtn_requests.append(request.url)
                route.fulfill(content_type="text/html", body=GTN_PAGE)
            else:
                on_galaxy(route, request)

        self.page.route("**/training-material/**", handle)
