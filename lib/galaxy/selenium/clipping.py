"""Detect elements that an ancestor's ``overflow`` clips out of view during browser tests."""

from collections.abc import Callable
from typing import Any

from .web_element_protocol import WebElementProtocol

# Intersect the element's box with the padding box of each ancestor that clips, one axis at a time:
# ``overflow-x`` and ``overflow-y`` can differ, and ``auto`` or ``scroll`` only scroll the element
# out of view. ``overflow`` doesn't apply to an inline ancestor or one without a box.
FULLY_CLIPPED_SCRIPT = """
const clips = (overflow) => overflow === "hidden" || overflow === "clip";
let { left, top, right, bottom } = arguments[0].getBoundingClientRect();
for (let ancestor = arguments[0].parentElement; ancestor; ancestor = ancestor.parentElement) {
    const style = getComputedStyle(ancestor);
    if (style.display === "inline" || style.display === "contents") {
        continue;
    }
    const box = ancestor.getBoundingClientRect();
    if (clips(style.overflowX)) {
        left = Math.max(left, box.left + ancestor.clientLeft);
        right = Math.min(right, box.left + ancestor.clientLeft + ancestor.clientWidth);
    }
    if (clips(style.overflowY)) {
        top = Math.max(top, box.top + ancestor.clientTop);
        bottom = Math.min(bottom, box.top + ancestor.clientTop + ancestor.clientHeight);
    }
}
return right <= left || bottom <= top;
"""


def is_fully_clipped(execute_script: Callable[..., Any], element: WebElementProtocol) -> bool:
    """Whether an ancestor with ``overflow: hidden`` or ``clip`` leaves none of ``element`` in view.

    Selenium already counts an element that ``overflow: hidden`` clips away as not displayed; Playwright
    counts it as visible.
    Assumes the element is laid out in normal flow: a positioned element can escape such an ancestor.
    """
    return bool(execute_script(FULLY_CLIPPED_SCRIPT, element))
