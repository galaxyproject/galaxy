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

function touchPointer(type: string, pointerId: number, clientX: number) {
    return new PointerEvent(type, {
        bubbles: true,
        cancelable: true,
        pointerType: "touch",
        pointerId,
        isPrimary: pointerId === 1,
        clientX,
    });
}

function touchStart(fingers: number) {
    return Object.assign(new Event("touchstart", { bubbles: true }), { touches: Array(fingers).fill({}) });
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

    it("follows only the finger that drags it", async () => {
        const wrapper = await mountDraggable();

        wrapper.element.dispatchEvent(touchPointer("pointerdown", 1, 10));
        window.dispatchEvent(touchPointer("pointermove", 1, 60));
        window.dispatchEvent(touchPointer("pointermove", 2, 300));
        await nextFrame();
        await nextFrame();
        window.dispatchEvent(touchPointer("pointerup", 2, 300));

        expect(wrapper.emitted("move")).toHaveLength(1);
        expect(wrapper.emitted("move")![0]![0]).toMatchObject({ unscaled: { x: 50 } });
        expect(wrapper.emitted("stop")).toBeUndefined();

        window.dispatchEvent(touchPointer("pointerup", 1, 60));
        expect(wrapper.emitted("stop")).toHaveLength(1);
        wrapper.unmount();
    });

    it("gives way to a pinch when a second finger touches the screen", async () => {
        const wrapper = await mountDraggable({ dragData });
        document.elementFromPoint = vi.fn(() => document.body);

        wrapper.element.dispatchEvent(touchPointer("pointerdown", 1, 10));
        window.dispatchEvent(touchPointer("pointermove", 1, 60));
        await nextFrame();
        await nextFrame();
        const moves = wrapper.emitted("move")!.length;

        // the second finger lands on the element as well, and does not start a drag of its own
        wrapper.element.dispatchEvent(touchPointer("pointerdown", 2, 300));
        expect(wrapper.emitted("stop")).toHaveLength(1);
        window.dispatchEvent(touchPointer("pointermove", 1, 20));
        window.dispatchEvent(touchPointer("pointermove", 2, 400));
        await nextFrame();
        await nextFrame();

        expect(wrapper.emitted("move")).toHaveLength(moves);
        expect(wrapper.emitted("start")).toHaveLength(1);
        expect(document.elementFromPoint).not.toHaveBeenCalled();
        wrapper.unmount();
    });

    it("keeps a touch on it from panning the canvas, but not a pinch from zooming it", async () => {
        const wrapper = await mountDraggable();
        const onCanvasTouch = vi.fn();
        document.body.addEventListener("touchstart", onCanvasTouch);

        wrapper.element.dispatchEvent(touchStart(1));
        expect(onCanvasTouch).not.toHaveBeenCalled();

        wrapper.element.dispatchEvent(touchStart(2));
        expect(onCanvasTouch).toHaveBeenCalledTimes(1);
        document.body.removeEventListener("touchstart", onCanvasTouch);
        wrapper.unmount();
    });
});
