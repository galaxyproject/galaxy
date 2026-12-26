import type { XYPosition } from "@/stores/workflowEditorStateStore";
import { composedPartialPath, isClickable } from "@/utils/dom";

/** Movement (|dx| + |dy|) up to which a press and release count as a tap and not as a drag. */
const tapMovementThreshold = 9;

/**
 * Tells a tap on a row of a step from a drag of the step that starts on the row, and from a click on
 * a control inside the row.
 *
 * @param enabled read when the press begins, so that the tap that selects a step is not also a tap on its row
 * @param onTap called for a tap
 * @returns handlers for the row's `pointerdown` and `click` events
 */
export function useRowTap(enabled: () => boolean, onTap: () => void) {
    let pressedAt: XYPosition | null = null;

    function onPointerDown(event: PointerEvent) {
        pressedAt = enabled() ? { x: event.clientX, y: event.clientY } : null;
    }

    function onClick(event: MouseEvent) {
        const start = pressedAt;
        pressedAt = null;
        if (!start) {
            return;
        }
        const moved = Math.abs(event.clientX - start.x) + Math.abs(event.clientY - start.y);
        const onControl = composedPartialPath(event).some((target) => isClickable(target as Element));
        if (moved <= tapMovementThreshold && !onControl) {
            onTap();
        }
    }

    return { onPointerDown, onClick };
}
