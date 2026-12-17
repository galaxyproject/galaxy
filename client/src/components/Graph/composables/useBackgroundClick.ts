import { useEventListener } from "@vueuse/core";
import type { Ref } from "vue";

import { CLICK_TOLERANCE } from "../constants";

interface BackgroundClickOptions {
    onClick: () => void;
    ignoreSelector?: string;
}

export function useBackgroundClick(
    target: Ref<HTMLElement | null>,
    { onClick, ignoreSelector }: BackgroundClickOptions,
) {
    let gesture: { pointerId: number; x: number; y: number; dragged: boolean } | null = null;

    function track(event: PointerEvent) {
        if (gesture && event.pointerId === gesture.pointerId) {
            gesture.dragged ||= Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) > CLICK_TOLERANCE;
        }
    }

    useEventListener(target, "pointerdown", (event: PointerEvent) => {
        const onIgnored = ignoreSelector && (event.target as Element | null)?.closest(ignoreSelector);
        gesture =
            event.isPrimary && event.button === 0 && !onIgnored
                ? { pointerId: event.pointerId, x: event.clientX, y: event.clientY, dragged: false }
                : null;
    });

    useEventListener(window, "pointermove", track);

    useEventListener(window, "pointerup", (event: PointerEvent) => {
        track(event);
        if (gesture && event.pointerId === gesture.pointerId) {
            const isClick = !gesture.dragged;
            gesture = null;
            if (isClick) {
                onClick();
            }
        }
    });

    useEventListener(window, "pointercancel", (event: PointerEvent) => {
        if (gesture && event.pointerId === gesture.pointerId) {
            gesture = null;
        }
    });
}
