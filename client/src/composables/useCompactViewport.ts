import { createSharedComposable, useMediaQuery } from "@vueuse/core";
import type { Ref } from "vue";

/**
 * Viewports narrower than `$breakpoint-md` (see `style/scss/_breakpoints.scss`), such as phones in
 * portrait orientation. There the side panels can't sit next to the center panel, so the layout
 * shows one of them at a time.
 */
export const COMPACT_VIEWPORT_QUERY = "(max-width: 767.98px)";

/**
 * Touch screens narrower than `$breakpoint-lg`, such as tablets held upright. They have the desktop
 * layout from `$breakpoint-md` up, but with both side panels open the center panel would be left a
 * strip. A mouse is not matched: a narrow desktop window keeps the panels its user opened.
 */
export const NARROW_TOUCH_QUERY = "(max-width: 991.98px) and (hover: none) and (pointer: coarse)";

// One ref for every caller. A browser reports a change to each media query list in turn and runs
// watchers in between, so a ref per caller would have some callers act on the new viewport while
// others, the stores among them, still answer for the old one.
let useCompactQuery: (() => Ref<boolean>) | undefined;

export function useCompactViewport() {
    useCompactQuery ??= createSharedComposable(() => useMediaQuery(COMPACT_VIEWPORT_QUERY));
    const isCompact = useCompactQuery();
    return { isCompact };
}

export function useNarrowTouchViewport() {
    const isNarrowTouch = useMediaQuery(NARROW_TOUCH_QUERY);
    return { isNarrowTouch };
}
