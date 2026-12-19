import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import { TERMINAL_DROP_EVENT } from "./modules/terminalDrop";
import { mockOffset } from "./test_fixtures";

import Draggable from "./Draggable.vue";

const localVue = getLocalVue();

const dragData = { stepId: 1, output: { name: "out_file1" } };

function pointer(type: string, clientX = 0, clientY = 0) {
    return new MouseEvent(type, { bubbles: true, cancelable: true, clientX, clientY });
}

function nextFrame() {
    return new Promise((resolve) => requestAnimationFrame(resolve));
}

describe("Draggable", () => {
    let pinia: ReturnType<typeof createPinia>;

    beforeEach(() => {
        pinia = createPinia();
        setActivePinia(pinia);
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    // The listeners are attached once the element is known, which is a tick after mounting.
    async function mountDraggable(props = {}) {
        const wrapper = mount(Draggable as object, {
            props: { rootOffset: mockOffset, ...props },
            attachTo: document.body,
            global: {
                ...localVue,
                provide: { transform: ref({ x: 0, y: 0, k: 1 }), workflowId: "mock-workflow" },
            },
            pinia,
        });
        await nextTick();
        return wrapper;
    }

    it("drops what a touch drags on the element under the pointer", async () => {
        const wrapper = await mountDraggable({ dragData });
        const dropTarget = document.createElement("div");
        const onDrop = vi.fn();
        dropTarget.addEventListener(TERMINAL_DROP_EVENT, onDrop);
        document.body.appendChild(dropTarget);
        document.elementFromPoint = vi.fn(() => dropTarget);

        // A touch sends pointer events only: no dragstart, and so no native drop.
        wrapper.element.dispatchEvent(pointer("pointerdown", 10, 10));
        window.dispatchEvent(pointer("pointermove", 60, 40));
        await nextFrame();
        await nextFrame();
        window.dispatchEvent(pointer("pointerup", 60, 40));

        expect(document.elementFromPoint).toHaveBeenCalledWith(60, 40);
        expect(onDrop).toHaveBeenCalledTimes(1);
        expect((onDrop.mock.calls[0]![0] as CustomEvent).detail).toEqual(dragData);
        expect(wrapper.emitted("stop")).toHaveLength(1);

        dropTarget.remove();
        wrapper.unmount();
    });

    it("drops nothing when the pointer did not move", async () => {
        const wrapper = await mountDraggable({ dragData });
        document.elementFromPoint = vi.fn(() => document.body);

        wrapper.element.dispatchEvent(pointer("pointerdown", 10, 10));
        window.dispatchEvent(pointer("pointerup", 10, 10));

        expect(document.elementFromPoint).not.toHaveBeenCalled();
        wrapper.unmount();
    });

    it("ends the drag when the browser cancels the pointer", async () => {
        const wrapper = await mountDraggable();

        wrapper.element.dispatchEvent(pointer("pointerdown", 10, 10));
        expect(wrapper.emitted("stop")).toBeUndefined();
        // the browser takes the touch over, to scroll for example, and sends no pointerup
        window.dispatchEvent(pointer("pointercancel"));

        expect(wrapper.emitted("stop")).toHaveLength(1);
        wrapper.unmount();
    });

    it("keeps a native drag going when it cancels the pointer", async () => {
        const wrapper = await mountDraggable();

        wrapper.element.dispatchEvent(pointer("pointerdown", 10, 10));
        // a mouse drag of a draggable element: dragstart, then the pointer is cancelled
        const dragStart = pointer("dragstart", 12, 12);
        Object.defineProperty(dragStart, "dataTransfer", { value: { setDragImage: vi.fn(), setData: vi.fn() } });
        wrapper.element.dispatchEvent(dragStart);
        window.dispatchEvent(pointer("pointercancel"));
        expect(wrapper.emitted("stop")).toBeUndefined();

        window.dispatchEvent(pointer("dragend", 80, 80));
        expect(wrapper.emitted("stop")).toHaveLength(1);
        wrapper.unmount();
    });

    it("keeps a touch on it from panning the canvas", async () => {
        const wrapper = await mountDraggable();
        const onCanvasTouch = vi.fn();
        document.body.addEventListener("touchstart", onCanvasTouch);

        wrapper.element.dispatchEvent(new Event("touchstart", { bubbles: true }));

        expect(onCanvasTouch).not.toHaveBeenCalled();
        document.body.removeEventListener("touchstart", onCanvasTouch);
        wrapper.unmount();
    });
});
