import pytest

from galaxy.managers.markdown_util import (
    _data_url_only_fetcher,
    _pdf_url_fetcher,
    weasyprint_available,
)

pytestmark = pytest.mark.skipif(not weasyprint_available(), reason="WeasyPrint is not installed")


def _fetch(url_fetcher, url) -> bytes:
    result = url_fetcher(url)
    if isinstance(result, dict):
        # WeasyPrint < 68 fetchers return a dict.
        return result.get("string") or result["file_obj"].read()
    try:
        return result.read()
    finally:
        result.close()


def test_pdf_url_fetcher_loads_data_urls():
    assert _fetch(_pdf_url_fetcher(), "data:text/plain;base64,aGVsbG8=") == b"hello"


@pytest.mark.parametrize("url", ["https://galaxy.example.org/logo.png", "file:///tmp/logo.png"])
def test_pdf_url_fetcher_refuses_other_urls(url):
    with pytest.raises(ValueError):
        _fetch(_pdf_url_fetcher(), url)


def test_legacy_pdf_url_fetcher_refuses_other_urls():
    with pytest.raises(ValueError):
        _data_url_only_fetcher("https://galaxy.example.org/logo.png")
