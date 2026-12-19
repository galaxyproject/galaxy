import { useMediaQuery } from "@vueuse/core";

/**
 * Viewports narrower than `$breakpoint-md` (see `style/scss/_breakpoints.scss`), such as phones in
 * portrait orientation. There the side panels can't sit next to the center panel, so the layout
 * shows one of them at a time.
 */
export const COMPACT_VIEWPORT_QUERY = "(max-width: 767.98px)";

export function useCompactViewport() {
    const isCompact = useMediaQuery(COMPACT_VIEWPORT_QUERY);
    return { isCompact };
}
