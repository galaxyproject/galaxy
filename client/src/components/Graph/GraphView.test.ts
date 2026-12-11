import { faFile } from "@fortawesome/free-solid-svg-icons";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import type { GraphLayout, GraphNode } from "./types";

import GraphNodeComponent from "./GraphNode.vue";
import GraphView from "./GraphView.vue";

// The canvas size, as the browser would report it. Tests resize the canvas by
// changing it; both `useElementBounding` and d3-zoom's extent read it.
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

// A 1000 x 200 graph: two nodes side by side.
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

function resizeCanvas(width: number, height: number) {
    canvasSize.width = width;
    canvasSize.height = height;
    bounding.width.value = width;
    bounding.height.value = height;
    bounding.right.value = width;
    bounding.bottom.value = height;
}

async function mountGraph() {
    const nodes: GraphNode[] = LAYOUT.nodes.map((node) => ({ ...node, x: 0, y: 0 }));
    const wrapper = mount(GraphView as object, {
        props: { nodes, edges: [], showMinimap: false },
        global: localVue,
        attachTo: document.body,
    });
    // Report each node's rendered size, as GraphNode's ResizeObserver would.
    for (const node of wrapper.findAllComponents(GraphNodeComponent)) {
        const { id, width, height } = node.props("node") as GraphNode;
        node.vm.$emit("resize", id, { width, height });
    }
    // Layout runs on a timeout once all sizes are in.
    await vi.waitUntil(() => !wrapper.find(".graph-node-area.measuring").exists());
    await flushPromises();
    return wrapper;
}

/** The current pan/zoom, read back from the rendered CSS transform. */
function viewTransform(wrapper: Awaited<ReturnType<typeof mountGraph>>) {
    const style = wrapper.get(".graph-node-area").attributes("style") ?? "";
    const match = /translate\(([-\d.e]+)px, ([-\d.e]+)px\) scale\(([-\d.e]+)\)/.exec(style);
    if (!match) {
        throw new Error(`no transform in style: ${style}`);
    }
    return { x: Number(match[1]), y: Number(match[2]), k: Number(match[3]) };
}

/** The graph's centre must sit at the centre of the canvas, at the fitted zoom. */
function expectFitted(wrapper: Awaited<ReturnType<typeof mountGraph>>, width: number, height: number) {
    const { x, y, k } = viewTransform(wrapper);
    expect(k).toBeCloseTo(Math.min(1, (width - 40) / LAYOUT.width, (height - 40) / LAYOUT.height));
    expect(x + (LAYOUT.width / 2) * k).toBeCloseTo(width / 2);
    expect(y + (LAYOUT.height / 2) * k).toBeCloseTo(height / 2);
}

function pointer(type: string, clientX: number, clientY: number) {
    return new PointerEvent(type, { bubbles: true, clientX, clientY, button: 0, isPrimary: true, pointerId: 1 });
}

/** Press on the canvas background, move along `path`, release at the last point. */
async function dragOnBackground(wrapper: Awaited<ReturnType<typeof mountGraph>>, path: [number, number][]) {
    const canvas = wrapper.get(".canvas-container").element;
    const [startX, startY] = path[0]!;
    canvas.dispatchEvent(pointer("pointerdown", startX, startY));
    for (const [x, y] of path.slice(1)) {
        canvas.dispatchEvent(pointer("pointermove", x, y));
    }
    const [endX, endY] = path[path.length - 1]!;
    canvas.dispatchEvent(pointer("pointerup", endX, endY));
    await flushPromises();
}

async function selectNode(wrapper: Awaited<ReturnType<typeof mountGraph>>, index: number) {
    await wrapper.findAll(".graph-node").at(index)!.trigger("click");
}

function selectedNodeIds(wrapper: Awaited<ReturnType<typeof mountGraph>>) {
    return wrapper.findAll(".graph-node.node-highlight").map((node) => node.text());
}

describe("GraphView", () => {
    beforeEach(() => {
        resizeCanvas(400, 300);
        // d3-zoom takes its viewport extent from the element's client size.
        vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(() => canvasSize.width);
        vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(() => canvasSize.height);
    });

    afterEach(() => {
        vi.restoreAllMocks();
        document.body.innerHTML = "";
    });

    describe("fit to view", () => {
        it("refits the graph when the canvas is resized", async () => {
            const wrapper = await mountGraph();
            expectFitted(wrapper, 400, 300);

            // Side panels collapsed: the canvas gets wider.
            resizeCanvas(1200, 300);
            await flushPromises();
            expectFitted(wrapper, 1200, 300);

            // Details pane opened: the canvas gets shorter.
            resizeCanvas(1200, 120);
            await flushPromises();
            expectFitted(wrapper, 1200, 120);
        });

        it("keeps the user's zoom and pan after a resize", async () => {
            const wrapper = await mountGraph();
            await wrapper.get(".zoom-reset").trigger("click");
            const zoomed = viewTransform(wrapper);
            expect(zoomed.k).toBe(1);

            resizeCanvas(1200, 300);
            await flushPromises();
            expect(viewTransform(wrapper)).toEqual(zoomed);
        });

        it("stops refitting once the user has dragged the canvas", async () => {
            const wrapper = await mountGraph();
            await dragOnBackground(wrapper, [
                [10, 10],
                [40, 10],
            ]);
            const before = viewTransform(wrapper);

            resizeCanvas(1200, 300);
            await flushPromises();
            expect(viewTransform(wrapper)).toEqual(before);
        });

        it("pans a selected node that a resize cut off back into view", async () => {
            const wrapper = await mountGraph();
            // Zoom to 100%: node "b" (x 800..1000) is off to the right of a 400px canvas
            // until we select it and widen the canvas, then shrink it again.
            await wrapper.get(".zoom-reset").trigger("click");
            resizeCanvas(1200, 300);
            await flushPromises();
            await selectNode(wrapper, 1);

            resizeCanvas(400, 300);
            await flushPromises();
            const { x, y, k } = viewTransform(wrapper);
            const b = LAYOUT.nodes[1]!;
            expect(x + (b.x + b.width / 2) * k).toBeCloseTo(200);
            expect(y + (b.y + b.height / 2) * k).toBeCloseTo(150);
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
            resizeCanvas(0, 0);
            await flushPromises();
            resizeCanvas(400, 300);
            await flushPromises();
            expect(viewTransform(wrapper)).toEqual(panned);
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
