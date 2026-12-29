"""Check what the client's DOMPurify profiles keep and drop in a real browser.

The client unit tests replace the sanitizer with a spy because DOMPurify
doesn't run correctly under happy-dom, so these cover the real thing.
"""

from .framework import (
    selenium_test,
    SeleniumTestCase,
)

LIBRARY_DESCRIPTION = (
    "<b>Bold</b> notes at https://galaxyproject.org "
    "<style>body { display: none; }</style>"
    "<form><button>Go</button></form>"
    '<a href="javascript:void(0)">plain link</a>'
)


class TestRenderedMarkup(SeleniumTestCase):
    run_as_admin = True

    def setup_with_driver(self):
        super().setup_with_driver()
        self.admin_login()

    @selenium_test
    def test_library_description_keeps_formatting_and_drops_page_level_markup(self):
        name = self._get_random_name(prefix="markup")
        self.dataset_populator._post("libraries", data={"name": name, "description": LIBRARY_DESCRIPTION}, json=True)

        self.libraries_open()
        self.libraries_index_search_for(name)
        # Long descriptions start out truncated
        libraries = self.components.libraries
        libraries.show_full_description.wait_for_and_click()
        full_description = libraries.full_description.wait_for_visible()

        description = self.execute_script(
            """
            const field = arguments[0];
            return {
                bold: field.querySelector("b").textContent,
                linkified: field.querySelector("a[href='https://galaxyproject.org']") !== null,
                linkDecoration: getComputedStyle(field.querySelector("a[href]")).textDecorationLine,
                style: field.querySelector("style") !== null,
                form: field.querySelector("form, button") !== null,
                plainLink: field.querySelector("a:not([href])")?.textContent ?? null,
            };
            """,
            full_description,
        )
        assert description == {
            "bold": "Bold",
            "linkified": True,
            # Told apart from the text around it by more than its colour
            "linkDecoration": "underline",
            "style": False,
            "form": False,
            "plainLink": "plain link",
        }

    @selenium_test
    def test_markdown_page_keeps_katex_math(self):
        page = self.dataset_populator.new_page(
            slug=self._get_random_name(prefix="katex"),
            content_format="markdown",
            content="# Math\n\nThe root is $\\sqrt{x^2}$.",
        )
        self.get(f"published/page?id={page['id']}")
        self.components.pages.markdown_wrapper.wait_for_visible()
        self.wait_for_selector_visible(".katex")

        math = self.execute_script("""
            const katex = document.querySelector(".katex");
            return {
                annotation: katex.querySelector("annotation")?.textContent ?? null,
                svg: katex.querySelector("svg") !== null,
            };
            """)
        assert math == {"annotation": "\\sqrt{x^2}", "svg": True}
