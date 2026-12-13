import { faFile } from "@fortawesome/free-solid-svg-icons";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { GraphNode } from "./types";

import GraphNodeComponent from "./GraphNode.vue";

const NODE: GraphNode = { id: "a", x: 0, y: 0, width: 200, height: 60, label: "a", icon: faFile };

const renderedSize = { width: 0, height: 0 };
let notifyResize: () => void;

function resizeTo(width: number, height: number) {
    Object.assign(renderedSize, { width, height });
    notifyResize();
}

function mountNode() {
    return mount(GraphNodeComponent as object, {
        props: { node: NODE, selected: false },
        global: getLocalVue(),
    });
}

describe("GraphNode", () => {
    beforeEach(() => {
        vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(() => renderedSize.width);
        vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(() => renderedSize.height);
        vi.stubGlobal(
            "ResizeObserver",
            class {
                constructor(callback: () => void) {
                    notifyResize = callback;
                }
                observe() {}
                disconnect() {}
            },
        );
    });

    afterEach(() => {
        vi.unstubAllGlobals();
        vi.restoreAllMocks();
    });

    it("reports its rendered size", () => {
        const wrapper = mountNode();
        resizeTo(200, 75);
        resizeTo(200, 90);
        expect(wrapper.emitted("resize")).toEqual([
            ["a", { width: 200, height: 75, connectorY: undefined }],
            ["a", { width: 200, height: 90, connectorY: undefined }],
        ]);
    });

    it("reports no size while hidden", () => {
        const wrapper = mountNode();
        resizeTo(200, 75);
        resizeTo(0, 0);
        resizeTo(200, 75);
        expect(wrapper.emitted("resize")).toHaveLength(1);
    });
});
