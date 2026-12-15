import type { EventHookOn } from "@vueuse/core";
import { type MaybeRefOrGetter, type Ref, toValue, watch } from "vue";

import type { UserTransform, XYPosition } from "@/composables/d3Zoom";
import { useAnimationFrameThrottle } from "@/composables/throttle";
import { AxisAlignedBoundingBox, type Rectangle, type WorkflowTransform } from "@/utils/geometry";

import { CLICK_TOLERANCE } from "../constants";
import type { GraphLayout } from "../types";

const FIT_PADDING = 40;

interface AutoFitOptions {
    layout: Ref<GraphLayout | null>;
    width: Ref<number>;
    height: Ref<number>;
    transform: Ref<WorkflowTransform>;
    selectedNodeId: Ref<string | null>;
    focusNodeId: MaybeRefOrGetter<string | null>;
    cornerSize: MaybeRefOrGetter<number>;
    minZoom: number;
    setZoom: (k: number) => void;
    moveTo: (position: XYPosition) => void;
    onUserTransform: EventHookOn<UserTransform>;
}

function box(rect: Rectangle) {
    const result = new AxisAlignedBoundingBox();
    result.fitRectangle(rect);
    return result;
}

function center(rect: Rectangle): XYPosition {
    return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 };
}

export function useAutoFit(options: AutoFitOptions) {
    const { layout, width, height, transform, selectedNodeId, minZoom, setZoom, moveTo } = options;
    const { throttle } = useAnimationFrameThrottle();
    let userMoved = false;
    let lastWidth = 0;
    let lastHeight = 0;

    function fit(current: GraphLayout) {
        const focusNode = current.nodes.find((node) => node.id === toValue(options.focusNodeId));
        if (focusNode) {
            moveTo(center(focusNode));
        } else {
            if (current.width > 0 && current.height > 0) {
                const zoom = Math.min(
                    1,
                    (width.value - FIT_PADDING) / current.width,
                    (height.value - FIT_PADDING) / current.height,
                );
                setZoom(Math.max(minZoom, zoom));
            }
            moveTo(center({ x: 0, y: 0, width: current.width, height: current.height }));
        }
    }

    function reveal(node: Rectangle) {
        const { x, y, k } = transform.value;
        const corner = toValue(options.cornerSize);
        const nodeBox = box({ x: x + node.x * k, y: y + node.y * k, width: node.width * k, height: node.height * k });
        const view = box({ x: 0, y: 0, width: width.value, height: height.value });
        const overlay = box({ x: width.value - corner, y: height.value - corner, width: corner, height: corner });
        if (!view.contains(nodeBox) || (corner > 0 && overlay.intersects(nodeBox))) {
            moveTo(center(node));
        }
    }

    function update() {
        const current = layout.value;
        const resized = width.value !== lastWidth || height.value !== lastHeight;
        if (current?.nodes.length && width.value > 0 && height.value > 0 && resized) {
            lastWidth = width.value;
            lastHeight = height.value;
            const selected = current.nodes.find((node) => node.id === selectedNodeId.value);
            if (selected) {
                reveal(selected);
            } else if (!userMoved) {
                fit(current);
            }
        }
    }

    function markUserMoved() {
        userMoved = true;
    }

    function byUser<T>(action: (value: T) => void) {
        return (value: T) => {
            markUserMoved();
            action(value);
        };
    }

    options.onUserTransform(({ start, current }) => {
        if (start.k !== current.k || Math.hypot(current.x - start.x, current.y - start.y) > CLICK_TOLERANCE) {
            markUserMoved();
        }
    });
    watch([() => layout.value !== null, width, height], () => throttle(update));

    return { byUser };
}
