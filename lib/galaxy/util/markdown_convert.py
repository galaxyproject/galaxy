"""Convert Markdown to HTML, plain text and PDF.

Separate from ``galaxy.util.markdown``, whose formatting helpers are imported by
``galaxy.datatypes`` when setting metadata, because this module needs Markdown
(``galaxy-util[markdown-convert]``). PDFs also need weasyprint, which is a
conditional dependency - check ``weasyprint_available()``.
"""

import re
from html.parser import HTMLParser
from typing import Any

import markdown

try:
    import weasyprint
except Exception:
    weasyprint = None

from galaxy.util.resources import resource_string
from galaxy.util.sanitize_html import sanitize_html


def to_html(basic_markdown: str) -> str:
    # Allow data: urls so we can embed images.
    html = sanitize_html(markdown.markdown(basic_markdown, extensions=["tables"]), allow_data_urls=True)
    return html


class _HtmlToPlainText(HTMLParser):
    """Turn the HTML that ``to_html`` produces into readable plain text.

    Links become ``text (URL)``, list items ``- item`` (or ``1. item``), table
    cells are joined with ``|`` and emphasis and code markers are dropped.
    """

    _BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "table", "hr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out = ""
        # One entry per open list: None for <ul>, the next item number for <ol>.
        self._lists: list[int | None] = []
        # href and start offset in self._out of each open <a>.
        self._links: list[tuple[str | None, int]] = []
        self._cells_in_row = 0
        # Depth of open <pre> and <code>, whose text keeps its whitespace.
        self._pre = 0

    def _break(self, newlines: int) -> None:
        """End the current line, leaving at least ``newlines`` newlines (none at the start)."""
        self._out = self._out.rstrip(" ")
        if self._out:
            missing = newlines - (len(self._out) - len(self._out.rstrip("\n")))
            self._out += "\n" * max(missing, 0)

    def _after_whitespace(self) -> bool:
        return not self._out or self._out.endswith(("\n", " "))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("ul", "ol"):
            self._break(1 if self._lists else 2)
            start = dict(attrs).get("start") or "1"
            self._lists.append(None if tag == "ul" else int(start) if start.isdecimal() else 1)
        elif tag == "li":
            self._break(1)
            marker = "- "
            if self._lists and self._lists[-1] is not None:
                marker = f"{self._lists[-1]}. "
                self._lists[-1] += 1
            self._out += "  " * max(len(self._lists) - 1, 0) + marker
        elif tag == "p" and self._in_fresh_item():
            pass  # A "loose" list wraps item text in <p>, keep it on the marker's line.
        elif tag in self._BLOCK_TAGS:
            self._break(2)
            if tag == "pre":
                self._pre += 1
            elif tag == "hr":
                self._out += "---"
                self._break(2)
        elif tag == "code":
            self._pre += 1
        elif tag == "br":
            self._out += "\n"
        elif tag == "tr":
            self._break(1)
            self._cells_in_row = 0
        elif tag in ("td", "th"):
            if self._cells_in_row:
                self._out = self._out.rstrip(" \n") + " | "
            self._cells_in_row += 1
        elif tag == "a":
            self._links.append((dict(attrs).get("href"), len(self._out)))
        elif tag == "img":
            attributes = dict(attrs)
            alt = (attributes.get("alt") or "").strip()
            src = attributes.get("src") or ""
            if src.startswith("data:"):
                src = ""
            self._out += f"{alt} ({src})" if alt and src else alt or src

    def _in_fresh_item(self) -> bool:
        line = self._out[self._out.rfind("\n") + 1 :]
        return bool(self._lists) and bool(re.fullmatch(r" *(-|\d+\.) ", line))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("ul", "ol"):
            if self._lists:
                self._lists.pop()
            self._break(1 if self._lists else 2)
        elif tag == "li":
            self._break(1)
        elif tag == "p" and self._lists:
            self._break(1)
        elif tag in self._BLOCK_TAGS:
            if tag == "pre":
                self._pre = max(self._pre - 1, 0)
            self._break(2)
        elif tag == "code":
            self._pre = max(self._pre - 1, 0)
        elif tag == "a" and self._links:
            href, start = self._links.pop()
            text = self._out[start:].strip()
            if href and not href.startswith("data:") and href not in (text, f"mailto:{text}"):
                self._out += f" ({href})" if text else href

    def handle_data(self, data: str) -> None:
        if not self._pre:
            # A line break inside a block stays a line break, other whitespace collapses to a space.
            data = re.sub(r"[^\S\n]+", " ", data)
            data = re.sub(r" ?\n[ \n]*", "\n", data)
            if self._after_whitespace():
                data = data.lstrip(" \n")
        self._out += data

    def get_text(self) -> str:
        lines = (line.rstrip() for line in self._out.splitlines())
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


def to_plain_text(basic_markdown: str) -> str:
    """Render basic Markdown as plain text, e.g. for the text/plain part of an email."""
    parser = _HtmlToPlainText()
    parser.feed(to_html(basic_markdown))
    parser.close()
    return parser.get_text()


def _require_data_url(url: str) -> None:
    if not url.startswith("data:"):
        raise ValueError(f"Refusing to fetch non-data URL during PDF export: {url[:100]}")


def _data_url_only_fetcher(url: str, *args: Any, **kwargs: Any) -> Any:
    """WeasyPrint url_fetcher that only resolves data: URLs."""
    _require_data_url(url)
    return weasyprint.default_url_fetcher(url, *args, **kwargs)


if weasyprint is not None and hasattr(weasyprint, "URLFetcher"):

    class _DataUrlOnlyURLFetcher(weasyprint.URLFetcher):  # type: ignore[misc]
        """WeasyPrint URLFetcher that only resolves data: URLs."""

        # Check the scheme ourselves: allowed_protocols=["data"] rejects data: URLs on WeasyPrint 68.0.
        def fetch(self, url: str, headers: dict[str, str] | None = None) -> Any:
            _require_data_url(url)
            return super().fetch(url, headers)


def _pdf_url_fetcher() -> Any:
    """Return a WeasyPrint url_fetcher that only resolves data: URLs."""
    # Newer WeasyPrint replaced default_url_fetcher with the URLFetcher class.
    if hasattr(weasyprint, "URLFetcher"):
        return _DataUrlOnlyURLFetcher()
    return _data_url_only_fetcher


def to_pdf_raw(basic_markdown: str, css_paths: list[str] | None = None) -> bytes:
    """Convert RAW markdown with specified CSS paths into bytes of a PDF."""
    css_paths = css_paths or []
    url_fetcher = _pdf_url_fetcher()
    # No base_url, so relative URLs never resolve against the local filesystem.
    html = weasyprint.HTML(string=to_html(basic_markdown), url_fetcher=url_fetcher)
    stylesheets = [
        weasyprint.CSS(string=resource_string(__name__, "markdown_export_base.css"), url_fetcher=url_fetcher)
    ]
    for css_path in css_paths:
        with open(css_path) as f:
            css_content = f.read()
        stylesheets.append(weasyprint.CSS(string=css_content, url_fetcher=url_fetcher))
    pdf: bytes = html.write_pdf(stylesheets=stylesheets)
    return pdf


def weasyprint_available() -> bool:
    return weasyprint is not None
