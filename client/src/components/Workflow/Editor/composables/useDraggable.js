import { useEventListener } from "@vueuse/core";
import { isClient, resolveUnref, toRefs } from "@vueuse/shared";
import { computed, ref } from "vue-demi";

/**
 * Make elements draggable.
 *
 * @see https://vueuse.org/useDraggable
 * @param target
 * @param options
 */
export function useDraggable(target, options = {}) {
    const draggingElement = options.draggingElement ?? window;
    const draggingHandle = options.handle ?? target;
    const position = ref(resolveUnref(options.initialValue) ?? { x: 0, y: 0 });
    const pressedDelta = ref();
    const cleanUpPointerMove = ref();
    const cleanUpDragMove = ref();
    let nativeDrag = false;
    /** The pointer that drags. Events of a native drag have no pointer. */
    let dragPointerId;

    const filterEvent = (e) => {
        if (options.pointerTypes) {
            return options.pointerTypes.includes(e.pointerType);
        }
        return true;
    };

    const handleEvent = (e) => {
        if (resolveUnref(options.preventDefault)) {
            e.preventDefault();
        }
        if (resolveUnref(options.stopPropagation)) {
            e.stopPropagation();
        }
    };

    const isOtherPointer = (e) => !nativeDrag && e.pointerId !== dragPointerId;

    const start = (e) => {
        if (!filterEvent(e)) {
            return;
        }
        // a second finger makes the touch a gesture, not another drag
        if (e.isPrimary === false) {
            return;
        }
        if (resolveUnref(options.exact) && e.target !== resolveUnref(target)) {
            return;
        }
        nativeDrag = e.type === "dragstart";
        const rect = resolveUnref(target)?.getBoundingClientRect();
        const pos = {
            x: e.clientX - rect.left,
            y: e.clientY - rect.top,
        };
        if (options.onStart?.(pos, e) === false) {
            return;
        }
        pressedDelta.value = pos;
        dragPointerId = e.pointerId;
        // define move inline because the event lister scope never receives updates to the initial pressedDelta value
        // (interestingly not a problem if using move directly)
        const move = (e) => {
            if (!filterEvent(e)) {
                return;
            }
            if (!pressedDelta.value) {
                return;
            }
            position.value = {
                x: e.clientX - pressedDelta.value.x,
                y: e.clientY - pressedDelta.value.y,
            };
            options.onMove?.(position.value, e);
            handleEvent(e);
        };
        function throttleMove(e) {
            // checked here, because a throttled event replaces the one that waits for the next frame
            if (e.type === "pointermove" && isOtherPointer(e)) {
                return;
            }
            return throttledWrite(() => move(e));
        }

        cleanUpPointerMove.value && cleanUpPointerMove.value();
        cleanUpDragMove.value && cleanUpDragMove.value();
        cleanUpDragMove.value = useEventListener(window, "dragover", throttleMove, options.useCapture ?? true);
        cleanUpPointerMove.value = useEventListener(
            draggingElement,
            "pointermove",
            throttleMove,
            options.useCapture ?? true,
        );
        handleEvent(e);
    };
    const stop = (e) => {
        pressedDelta.value = undefined;
        nativeDrag = false;
        options.onEnd?.(position.value, e);
        cleanUpPointerMove.value && cleanUpPointerMove.value();
        cleanUpDragMove.value && cleanUpDragMove.value();
    };
    const end = (e) => {
        if (!filterEvent(e)) {
            return;
        }
        if (!pressedDelta.value || isOtherPointer(e)) {
            return;
        }
        stop(e);
        handleEvent(e);
    };

    // Two fingers pinch: the drag ends where it is, and the event stays with whoever takes the gesture.
    const endForGesture = (e) => {
        if (pressedDelta.value && e.isPrimary === false) {
            stop(e);
        }
    };

    // The browser cancels a pointer it takes over, a touch it scrolls with for example, and no
    // pointerup follows. A native drag cancels the pointer as well, after its dragstart, and goes
    // on until its dragend.
    const cancel = (e) => {
        if (!nativeDrag) {
            end(e);
        }
    };

    if (isClient) {
        const useCapture = options.useCapture ?? true;
        useEventListener(draggingHandle, "dragstart", start, useCapture);
        useEventListener(draggingHandle, "pointerdown", start, useCapture);
        useEventListener(draggingElement, "dragend", end, useCapture);
        useEventListener(draggingElement, "pointerup", end, useCapture);
        useEventListener(draggingElement, "pointercancel", cancel, useCapture);
        // captured, because the element under the second finger may keep the event to itself
        useEventListener(window, "pointerdown", endForGesture, true);
    }

    return {
        ...toRefs(position),
        position,
        isDragging: computed(() => !!pressedDelta.value),
        style: computed(() => `left:${position.value.x}px;top:${position.value.y}px;`),
    };
}

function throttle(timer) {
    let queuedCallback;
    return (callback) => {
        if (!queuedCallback) {
            timer(() => {
                const cb = queuedCallback;
                queuedCallback = null;
                cb();
            });
        }
        queuedCallback = callback;
    };
}

const throttledWrite = throttle(requestAnimationFrame);
