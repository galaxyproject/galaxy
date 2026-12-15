import { faFile } from "@fortawesome/free-solid-svg-icons";
import { createEventHook } from "@vueuse/core";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type EffectScope, effectScope, ref } from "vue";

import type { UserTransform } from "@/composables/d3Zoom";

import type { GraphLayout } from "../types";
import { useAutoFit } from "./useAutoFit";

const LAYOUT: GraphLayout = {
    nodes: [
        { id: "a", x: 0, y: 0, width: 100, height: 100, label: "a", icon: faFile },
        { id: "b", x: 900, y: 0, width: 100, height: 100, label: "b", icon: faFile },
    ],
    edges: [],
    width: 1000,
    height: 100,
};

const scopes: EffectScope[] = [];

function setup({ focusNodeId = null as string | null, cornerSize = 0 } = {}) {
    const layout = ref<GraphLayout | null>(null);
    const width = ref(400);
    const height = ref(300);
    const transform = ref({ x: 0, y: 0, k: 1 });
    const selectedNodeId = ref<string | null>(null);
    const setZoom = vi.fn();
    const moveTo = vi.fn();
    const gestures = createEventHook<UserTransform>();
    const scope = effectScope();
    scopes.push(scope);
    const { byUser } = scope.run(() =>
        useAutoFit({
            layout,
            width,
            height,
            transform,
            selectedNodeId,
            focusNodeId,
            cornerSize,
            minZoom: 0.2,
            setZoom,
            moveTo,
            onUserTransform: gestures.on,
        }),
    )!;
    return { layout, width, transform, selectedNodeId, setZoom, moveTo, gestures, byUser };
}

async function nextFrame() {
    await flushPromises();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await flushPromises();
}

async function withLayout(options?: Parameters<typeof setup>[0]) {
    const autoFit = setup(options);
    autoFit.layout.value = LAYOUT;
    await nextFrame();
    autoFit.setZoom.mockClear();
    autoFit.moveTo.mockClear();
    return autoFit;
}

describe("useAutoFit", () => {
    afterEach(() => {
        scopes.splice(0).forEach((scope) => scope.stop());
    });

    it("fits the first layout", async () => {
        const { layout, setZoom, moveTo } = setup();
        layout.value = LAYOUT;
        await nextFrame();
        expect(setZoom).toHaveBeenCalledWith(0.36);
        expect(moveTo).toHaveBeenCalledWith({ x: 500, y: 50 });
    });

    it("waits until the canvas has a size", async () => {
        const { layout, width, setZoom, moveTo } = setup();
        width.value = 0;
        layout.value = LAYOUT;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).not.toHaveBeenCalled();

        width.value = 400;
        await nextFrame();
        expect(setZoom).toHaveBeenCalledWith(0.36);
        expect(moveTo).toHaveBeenCalledWith({ x: 500, y: 50 });
    });

    it("keeps the view while hidden and when shown again at the same size", async () => {
        const { width, selectedNodeId, setZoom, moveTo } = await withLayout();
        selectedNodeId.value = "b";
        width.value = 0;
        await nextFrame();
        width.value = 400;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).not.toHaveBeenCalled();
    });

    it("adjusts the view when the size changed while hidden", async () => {
        const { width, selectedNodeId, moveTo } = await withLayout();
        selectedNodeId.value = "b";
        width.value = 0;
        await nextFrame();
        width.value = 500;
        await nextFrame();
        expect(moveTo).toHaveBeenCalledWith({ x: 950, y: 50 });
    });

    it("refits on resize but not on a new layout", async () => {
        const { layout, width, setZoom } = await withLayout();
        layout.value = { ...LAYOUT, width: 2000 };
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();

        width.value = 800;
        await nextFrame();
        expect(setZoom).toHaveBeenCalledWith(0.38);
    });

    it("centres the focus node instead of fitting", async () => {
        const { width, setZoom, moveTo } = await withLayout({ focusNodeId: "b" });
        width.value = 800;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).toHaveBeenCalledWith({ x: 950, y: 50 });
    });

    it("pans a selected node that is out of view into view without zooming", async () => {
        const { width, selectedNodeId, setZoom, moveTo } = await withLayout();
        selectedNodeId.value = "b";
        width.value = 500;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).toHaveBeenCalledWith({ x: 950, y: 50 });
    });

    it("leaves a selected node in view where it is", async () => {
        const { width, selectedNodeId, setZoom, moveTo } = await withLayout();
        selectedNodeId.value = "a";
        width.value = 500;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).not.toHaveBeenCalled();
    });

    it("pans a selected node out from under the corner overlay", async () => {
        const { width, transform, selectedNodeId, moveTo } = await withLayout({ cornerSize: 150 });
        transform.value = { x: 300, y: 200, k: 1 };
        selectedNodeId.value = "a";
        width.value = 401;
        await nextFrame();
        expect(moveTo).toHaveBeenCalledWith({ x: 50, y: 50 });
    });

    it("stops after a user gesture, also one that returns to its start", async () => {
        const { width, setZoom, gestures } = await withLayout();
        const start = { x: 0, y: 0, k: 1 };
        await gestures.trigger({ start, current: { x: 60, y: 0, k: 1 } });
        await gestures.trigger({ start, current: start });
        width.value = 800;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
    });

    it("still reveals the selected node after a user gesture", async () => {
        const { width, selectedNodeId, setZoom, moveTo, gestures } = await withLayout();
        await gestures.trigger({ start: { x: 0, y: 0, k: 1 }, current: { x: 60, y: 0, k: 1 } });
        selectedNodeId.value = "b";
        width.value = 500;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
        expect(moveTo).toHaveBeenCalledWith({ x: 950, y: 50 });
    });

    it("keeps fitting after a gesture within the click tolerance", async () => {
        const { width, setZoom, gestures } = await withLayout();
        await gestures.trigger({ start: { x: 0, y: 0, k: 1 }, current: { x: 2, y: 1, k: 1 } });
        width.value = 800;
        await nextFrame();
        expect(setZoom).toHaveBeenCalled();
    });

    it("stops after an action taken through byUser", async () => {
        const { width, setZoom, byUser } = await withLayout();
        const action = vi.fn();
        byUser(action)(3);
        expect(action).toHaveBeenCalledWith(3);
        width.value = 800;
        await nextFrame();
        expect(setZoom).not.toHaveBeenCalled();
    });
});
