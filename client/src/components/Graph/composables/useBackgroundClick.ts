import { onBeforeUnmount } from "vue";

/** How far (px) the pointer may stray from where it went down and still count as a click. */
export const CLICK_TOLERANCE = 4;

interface BackgroundClickOptions {
    /** A primary-button press and release on the background that didn't move. */
    onClick: () => void;
    /** The pointer moved past the tolerance: the gesture is a pan, not a click.
     *  Called once per gesture, as soon as the tolerance is exceeded. */
    onDrag?: () => void;
    /** CSS selector of elements that handle their own clicks (e.g. nodes). */
    ignoreSelector?: string;
}

/**
 * Tell a click on the canvas background apart from a pan.
 *
 * The canvas pans on drag (d3-zoom), so a press-and-release only counts as a
 * click when the pointer stayed within `CLICK_TOLERANCE` px of where it went
 * down for the whole gesture. Movement is tracked on `window`, so a drag that
 * leaves the canvas, or comes back to its start, still counts as a pan.
 *
 * Bind the returned `onPointerDown` to the canvas element.
 */
export function useBackgroundClick({ onClick, onDrag, ignoreSelector }: BackgroundClickOptions) {
    let gesture: { pointerId: number; x: number; y: number; onBackground: boolean; dragged: boolean } | null = null;

    function onPointerMove(event: PointerEvent) {
        if (!gesture || event.pointerId !== gesture.pointerId || gesture.dragged) {
            return;
        }
        if (Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) > CLICK_TOLERANCE) {
            gesture.dragged = true;
            onDrag?.();
        }
    }

    function onPointerUp(event: PointerEvent) {
        if (!gesture || event.pointerId !== gesture.pointerId) {
            return;
        }
        // The release position counts too, in case no pointermove reached us.
        onPointerMove(event);
        const isClick = gesture.onBackground && !gesture.dragged;
        endGesture();
        if (isClick) {
            onClick();
        }
    }

    function endGesture() {
        gesture = null;
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerUp);
        window.removeEventListener("pointercancel", endGesture);
    }

    function onPointerDown(event: PointerEvent) {
        if (!event.isPrimary || event.button !== 0) {
            return;
        }
        endGesture();
        const target = event.target as Element | null;
        gesture = {
            pointerId: event.pointerId,
            x: event.clientX,
            y: event.clientY,
            onBackground: !(ignoreSelector && target?.closest(ignoreSelector)),
            dragged: false,
        };
        window.addEventListener("pointermove", onPointerMove);
        window.addEventListener("pointerup", onPointerUp);
        window.addEventListener("pointercancel", endGesture);
    }

    onBeforeUnmount(endGesture);

    return { onPointerDown };
}
