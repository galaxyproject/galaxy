import { faFile } from "@fortawesome/free-solid-svg-icons";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import type { Rectangle } from "@/utils/geometry";

import type { GraphLayout, GraphNode } from "./types";

import GraphMinimap from "./GraphMinimap.vue";
import GraphNodeComponent from "./GraphNode.vue";
import GraphView from "./GraphView.vue";

const canvasSize = { width: 400, height: 300 };
const bounding = {
    width: ref(canvasSize.width),
    height: ref(canvasSize.height),
    right: ref(canvasSize.width),
    bottom: ref(canvasSize.height),
    top: ref(0),
    left: ref(0),
    x: ref(0),
    y: ref(0),
    update: () => {},
};

vi.mock("@vueuse/core", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    useElementBounding: () => bounding,
}));

const LAYOUT: GraphLayout = {
    nodes: [
        { id: "a", x: 0, y: 0, width: 200, height: 200, label: "a", icon: faFile },
        { id: "b", x: 800, y: 0, width: 200, height: 200, label: "b", icon: faFile },
    ],
    edges: [],
    width: 1000,
    height: 200,
};

vi.mock("./layoutGraph", () => ({
    layoutGraph: async () => LAYOUT,
}));

const localVue = getLocalVue();

type Wrapper = Awaited<ReturnType<typeof mountGraph>>;

async function nextFrame() {
    await flushPromises();
    await new Promise((resolve) => requestAnimationFrame(resolve));
    await flushPromises();
}

async function resizeCanvas(width: number, height: number) {
    canvasSize.width = width;
    canvasSize.height = height;
    bounding.width.value = width;
    bounding.height.value = height;
    bounding.right.value = width;
    bounding.bottom.value = height;
    await nextFrame();
}

const mounted: VueWrapper[] = [];

async function mountGraph(props: Record<string, unknown> = {}) {
    const nodes: GraphNode[] = LAYOUT.nodes.map((node) => ({ ...node, x: 0, y: 0 }));
    const wrapper = mount(GraphView as object, {
        props: { nodes, edges: [], showMinimap: false, ...props },
        global: localVue,
        attachTo: document.body,
    });
    mounted.push(wrapper);
    for (const node of wrapper.findAllComponents(GraphNodeComponent)) {
        const { id, width, height } = node.props("node") as GraphNode;
        node.vm.$emit("resize", id, { width, height });
    }
    await vi.waitUntil(() => !wrapper.find(".graph-node-area.measuring").exists());
    await nextFrame();
    return wrapper;
}

function viewTransform(wrapper: Wrapper) {
    const style = wrapper.get(".graph-node-area").attributes("style") ?? "";
    const match = /translate\(([-\d.e]+)px, ([-\d.e]+)px\) scale\(([-\d.e]+)\)/.exec(style);
    if (!match) {
        throw new Error(`no transform in style: ${style}`);
    }
    return { x: Number(match[1]), y: Number(match[2]), k: Number(match[3]) };
}

function screenRect(wrapper: Wrapper, rect: Rectangle) {
    const { x, y, k } = viewTransform(wrapper);
    return {
        x: x + rect.x * k,
        y: y + rect.y * k,
        endX: x + (rect.x + rect.width) * k,
        endY: y + (rect.y + rect.height) * k,
    };
}

function isInView(wrapper: Wrapper, rect: Rectangle) {
    const node = screenRect(wrapper, rect);
    return node.x >= 0 && node.y >= 0 && node.endX <= canvasSize.width && node.endY <= canvasSize.height;
}

function overlapsMinimap(wrapper: Wrapper, rect: Rectangle) {
    const size = (wrapper.findComponent(GraphMinimap).vm as unknown as { outerSize: number }).outerSize;
    const node = screenRect(wrapper, rect);
    return node.endX > canvasSize.width - size && node.endY > canvasSize.height - size;
}

function fittedZoom(width: number, height: number) {
    return Math.min(1, (width - 40) / LAYOUT.width, (height - 40) / LAYOUT.height);
}

function expectCentered(wrapper: Wrapper, rect: { x: number; y: number; width: number; height: number }) {
    const { x, y, k } = viewTransform(wrapper);
    expect(x + (rect.x + rect.width / 2) * k).toBeCloseTo(canvasSize.width / 2);
    expect(y + (rect.y + rect.height / 2) * k).toBeCloseTo(canvasSize.height / 2);
}

function expectFitted(wrapper: Wrapper) {
    expect(viewTransform(wrapper).k).toBeCloseTo(fittedZoom(canvasSize.width, canvasSize.height));
    expectCentered(wrapper, { x: 0, y: 0, width: LAYOUT.width, height: LAYOUT.height });
}

function pointerEvent(type: string, clientX: number, clientY: number) {
    return new PointerEvent(type, { bubbles: true, clientX, clientY, button: 0, isPrimary: true, pointerId: 1 });
}

function mouseEvent(type: string, clientX: number, clientY: number) {
    return new MouseEvent(type, { bubbles: true, cancelable: true, clientX, clientY, button: 0, view: window });
}

async function dragOnBackground(wrapper: Wrapper, path: [number, number][]) {
    const canvas = wrapper.get(".canvas-container").element;
    const [startX, startY] = path[0]!;
    canvas.dispatchEvent(pointerEvent("pointerdown", startX, startY));
    canvas.dispatchEvent(mouseEvent("mousedown", startX, startY));
    for (const [x, y] of path.slice(1)) {
        canvas.dispatchEvent(pointerEvent("pointermove", x, y));
        canvas.dispatchEvent(mouseEvent("mousemove", x, y));
    }
    const [endX, endY] = path[path.length - 1]!;
    canvas.dispatchEvent(pointerEvent("pointerup", endX, endY));
    canvas.dispatchEvent(mouseEvent("mouseup", endX, endY));
    await new Promise((resolve) => setTimeout(resolve));
    await flushPromises();
}

async function selectNode(wrapper: Wrapper, index: number) {
    await wrapper.findAll(".graph-node").at(index)!.trigger("click");
}

function selectedNodeIds(wrapper: Wrapper) {
    return wrapper.findAll(".graph-node.node-highlight").map((node) => node.text());
}

describe("GraphView", () => {
    beforeEach(async () => {
        await resizeCanvas(400, 300);
        vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => canvasSize.width);
        vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => canvasSize.height);
        const context = new Proxy(
            {},
            { get: (_target, name) => (name === "canvas" ? { width: 0, height: 0 } : () => {}) },
        );
        vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(context as CanvasRenderingContext2D);
    });

    afterEach(() => {
        mounted.splice(0).forEach((wrapper) => wrapper.unmount());
        vi.restoreAllMocks();
    });

    describe("fit to view", () => {
        it("refits the graph when the canvas is resized", async () => {
            const wrapper = await mountGraph();
            expectFitted(wrapper);

            await resizeCanvas(1200, 300);
            expectFitted(wrapper);

            await resizeCanvas(1200, 120);
            expectFitted(wrapper);
        });

        it("keeps the user's zoom and pan after a resize", async () => {
            const wrapper = await mountGraph();
            await wrapper.get(".zoom-reset").trigger("click");
            const zoomed = viewTransform(wrapper);
            expect(zoomed.k).toBe(1);

            await resizeCanvas(1200, 300);
            expect(viewTransform(wrapper)).toEqual(zoomed);
        });

        it("stops refitting once the user has dragged the canvas", async () => {
            const wrapper = await mountGraph();
            const fitted = viewTransform(wrapper);
            await dragOnBackground(wrapper, [
                [10, 10],
                [40, 10],
            ]);
            const before = viewTransform(wrapper);
            expect(before.x).toBeCloseTo(fitted.x + 30);

            await resizeCanvas(1200, 300);
            expect(viewTransform(wrapper)).toEqual(before);
        });

        it("stops refitting after a drag that returns to its start", async () => {
            const wrapper = await mountGraph();
            await dragOnBackground(wrapper, [
                [10, 10],
                [70, 10],
                [10, 10],
            ]);
            const before = viewTransform(wrapper);

            await resizeCanvas(1200, 300);
            expect(viewTransform(wrapper)).toEqual(before);
        });

        it("keeps refitting after a click with a little jitter", async () => {
            const wrapper = await mountGraph();
            await dragOnBackground(wrapper, [
                [10, 10],
                [12, 11],
            ]);

            await resizeCanvas(1200, 300);
            expectFitted(wrapper);
        });

        it("recentres the focus node on resize", async () => {
            const wrapper = await mountGraph({ focusNodeId: "b" });
            expectCentered(wrapper, LAYOUT.nodes[1]!);

            await resizeCanvas(1200, 300);
            expectCentered(wrapper, LAYOUT.nodes[1]!);
        });
    });

    describe("revealing the selected node", () => {
        it("pans a node that a resize cut off into view without changing the zoom", async () => {
            const wrapper = await mountGraph();
            const { k } = viewTransform(wrapper);
            await selectNode(wrapper, 1);

            await resizeCanvas(400, 120);
            expect(viewTransform(wrapper).k).toBeCloseTo(k);
            expectCentered(wrapper, LAYOUT.nodes[1]!);
        });

        it("returns to the fitted view once the selection is cleared", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 1);
            await resizeCanvas(400, 120);

            await dragOnBackground(wrapper, [
                [10, 10],
                [10, 10],
            ]);
            await resizeCanvas(400, 300);
            expect(selectedNodeIds(wrapper)).toEqual([]);
            expectFitted(wrapper);
        });

        it("pans a node out from under the minimap", async () => {
            const wrapper = await mountGraph({ showMinimap: true });
            const nodeB = LAYOUT.nodes[1]!;
            expect(overlapsMinimap(wrapper, nodeB)).toBe(true);
            await selectNode(wrapper, 1);

            await resizeCanvas(400, 299);
            expect(overlapsMinimap(wrapper, nodeB)).toBe(false);
            expect(isInView(wrapper, nodeB)).toBe(true);
        });

        it("still reveals the selected node after the user moved the view", async () => {
            const wrapper = await mountGraph();
            await dragOnBackground(wrapper, [
                [10, 10],
                [40, 10],
            ]);
            const { k } = viewTransform(wrapper);
            await selectNode(wrapper, 1);

            await resizeCanvas(400, 120);
            expect(viewTransform(wrapper).k).toBeCloseTo(k);
            expectCentered(wrapper, LAYOUT.nodes[1]!);
        });

        it("keeps the view while the canvas is hidden", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);
            await dragOnBackground(wrapper, [
                [10, 10],
                [40, 10],
            ]);
            const panned = viewTransform(wrapper);

            // Switching to another tab hides the graph behind v-show: 0x0.
            await resizeCanvas(0, 0);
            await resizeCanvas(400, 300);
            expect(viewTransform(wrapper)).toEqual(panned);
        });

        it("keeps a selected node panned out of view after the canvas is shown again", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);
            await dragOnBackground(wrapper, [
                [300, 10],
                [200, 10],
            ]);
            const panned = viewTransform(wrapper);
            expect(isInView(wrapper, LAYOUT.nodes[0]!)).toBe(false);

            await resizeCanvas(0, 0);
            await resizeCanvas(400, 300);
            expect(viewTransform(wrapper)).toEqual(panned);
        });

        it("reveals the selected node when the canvas was resized while hidden", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);
            await dragOnBackground(wrapper, [
                [300, 10],
                [200, 10],
            ]);

            await resizeCanvas(0, 0);
            await resizeCanvas(400, 120);
            expectCentered(wrapper, LAYOUT.nodes[0]!);
        });
    });

    describe("clearing the selection", () => {
        it("clears the selection on a click on the background", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);
            expect(selectedNodeIds(wrapper)).toEqual(["a"]);

            await dragOnBackground(wrapper, [
                [10, 10],
                [11, 12],
            ]);
            expect(selectedNodeIds(wrapper)).toEqual([]);
            expect(wrapper.emitted("nodeSelected")?.at(-1)).toEqual([null]);
        });

        it("keeps the selection after a short pan", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);

            await dragOnBackground(wrapper, [
                [10, 10],
                [13, 12],
                [15, 13],
            ]);
            expect(selectedNodeIds(wrapper)).toEqual(["a"]);
        });

        it("keeps the selection after a pan that returns to its start", async () => {
            const wrapper = await mountGraph();
            await selectNode(wrapper, 0);

            await dragOnBackground(wrapper, [
                [10, 10],
                [70, 10],
                [10, 10],
            ]);
            expect(selectedNodeIds(wrapper)).toEqual(["a"]);
        });
    });
});
