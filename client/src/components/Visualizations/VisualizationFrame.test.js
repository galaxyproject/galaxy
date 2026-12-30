import { emittedArg } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import axios from "axios";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { ensureDefined } from "@/utils/assertions";

import VisualizationFrame from "./VisualizationFrame.vue";

const PLUGIN = {
    href: "/static/plugins/visualizations/example/static",
    entry_point: { attr: { src: "index.js", css: "index.css" } },
};

vi.mock("axios", () => ({ default: { get: vi.fn(async () => ({ data: PLUGIN })) } }));
vi.mock("@/onload/loadConfig", () => ({ getAppRoot: () => "/" }));

function mountFrame(props) {
    const target = document.createElement("div");
    document.body.appendChild(target);
    onTestFinished(() => target.remove());
    return mount(VisualizationFrame, {
        props: { name: "example", config: {}, ...props },
        attachTo: target,
    });
}

function incomingOf(wrapper) {
    const document = ensureDefined(wrapper.get("iframe").element.contentDocument);
    return JSON.parse(ensureDefined(document.getElementById("app")).getAttribute("data-incoming"));
}

const postFrom = (wrapper, data) =>
    window.dispatchEvent(new MessageEvent("message", { data, source: wrapper.get("iframe").element.contentWindow }));

afterEach(() => {
    vi.clearAllTimers();
    vi.useRealTimers();
    vi.restoreAllMocks();
});

enableAutoUnmount(afterEach);

async function messagingFrame() {
    const wrapper = mountFrame({ config: { dataset_id: "d1" } });
    await flushPromises();
    vi.useFakeTimers();
    return wrapper;
}

const settle = () => vi.advanceTimersByTimeAsync(400);

describe("what the frame hands the plugin", () => {
    it("names the saved visualization it was opened from, and nothing when there is none", async () => {
        const saved = mountFrame({ visualizationId: "abc123" });
        const unsaved = mountFrame({});
        await flushPromises();
        expect(incomingOf(saved).visualization_id).toBe("abc123");
        expect(incomingOf(unsaved).visualization_id).toBeUndefined();
    });

    it("says whether the plugin is embedded", async () => {
        const embedded = mountFrame({ embed: true });
        const standalone = mountFrame({});
        await flushPromises();
        expect(incomingOf(embedded).visualization_embedded).toBe(true);
        expect(incomingOf(standalone).visualization_embedded).toBe(false);
    });

    it("keeps sending the config, plugin and root alongside it", async () => {
        const wrapper = mountFrame({ config: { dataset_id: "d1" }, visualizationId: "abc123" });
        await flushPromises();
        expect(incomingOf(wrapper)).toMatchObject({
            visualization_config: { dataset_id: "d1" },
            visualization_plugin: PLUGIN,
            root: "http://localhost/",
        });
    });
});

describe("several visualizations on one page", () => {
    async function twoFrames() {
        const first = mountFrame({ config: { dataset_id: "d1" } });
        const second = mountFrame({ config: { dataset_id: "d2" } });
        await flushPromises();
        vi.useFakeTimers();
        return { first, second };
    }

    it("routes each update to the visualization that sent it", async () => {
        const { first, second } = await twoFrames();
        postFrom(first, { from: "galaxy-visualization", visualization_config: {}, visualization_title: "one" });
        postFrom(second, { from: "galaxy-visualization", visualization_config: {}, visualization_title: "two" });
        await settle();
        expect(first.emitted("change")).toHaveLength(1);
        expect(second.emitted("change")).toHaveLength(1);
        expect(emittedArg(first, "change").visualization_title).toBe("one");
        expect(emittedArg(second, "change").visualization_title).toBe("two");
    });

    it("ignores a message from a window that is not its frame", async () => {
        const { first, second } = await twoFrames();
        window.dispatchEvent(
            new MessageEvent("message", {
                data: { from: "galaxy-visualization", visualization_config: {}, visualization_title: "impostor" },
                source: window,
            }),
        );
        await settle();
        expect(first.emitted("change")).toBeFalsy();
        expect(second.emitted("change")).toBeFalsy();
    });

    it("does not emit a debounced change after it has been removed", async () => {
        const { first } = await twoFrames();
        postFrom(first, { from: "galaxy-visualization", visualization_config: {}, visualization_title: "in flight" });
        first.unmount();
        await settle();
        expect(first.emitted("change")).toBeFalsy();
    });

    it("takes its listener off the shared window when removed", async () => {
        const added = vi.spyOn(window, "addEventListener");
        const removed = vi.spyOn(window, "removeEventListener");
        mountFrame({}).unmount();
        const handler = added.mock.calls.find(([type]) => type === "message")?.[1];
        expect(handler).toBeDefined();
        expect(removed.mock.calls).toContainEqual(["message", handler]);
    });
});

describe("what a message is allowed to say", () => {
    it("reports saved state without describing the visualization", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", visualization_saved: false });
        await settle();
        expect(wrapper.emitted("saved")).toEqual([[false]]);
        expect(wrapper.emitted("change")).toBeFalsy();
    });

    it("reports saved state at once, without waiting out the debounce", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", visualization_saved: false });
        expect(wrapper.emitted("saved")).toEqual([[false]]);
    });

    it("describes the visualization only when the message carries a config", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", visualization_config: { a: 1 }, visualization_saved: true });
        await settle();
        expect(emittedArg(wrapper, "change").visualization_config).toEqual({ a: 1 });
        expect(wrapper.emitted("saved")).toEqual([[true]]);
    });
});

describe("what counts as a change to the visualization", () => {
    it("a saved report alone is not one, so a host rebuilding cannot lose the config", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", container: "app", visualization_saved: false });
        await settle();
        expect(wrapper.emitted("change")).toBeFalsy();
        expect(wrapper.emitted("saved")).toEqual([[false]]);
    });

    it("a title alone is not one either: a rename travels with the config it renames", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", visualization_title: "renamed" });
        await settle();
        expect(wrapper.emitted("change")).toBeFalsy();
    });

    it("a field the host does not know is not one, so a new status field stays inert", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, { from: "galaxy-visualization", visualization_busy: true });
        await settle();
        expect(wrapper.emitted("change")).toBeFalsy();
    });

    it("a config carries the title and the id along with it", async () => {
        const wrapper = await messagingFrame();
        postFrom(wrapper, {
            from: "galaxy-visualization",
            visualization_config: { a: 1 },
            visualization_title: "renamed",
            visualization_saved: true,
        });
        await settle();
        expect(emittedArg(wrapper, "change").visualization_title).toBe("renamed");
        expect(wrapper.emitted("saved")).toEqual([[true]]);
    });
});

describe("a plugin that cannot be loaded", () => {
    it("shows why the visualization is not available instead of the frame", async () => {
        vi.mocked(axios.get).mockRejectedValueOnce(new Error("Request failed with status code 404"));
        const wrapper = mountFrame({ name: "missing" });
        await flushPromises();
        expect(wrapper.find("iframe").exists()).toBe(false);
        expect(wrapper.text()).toBe(
            "Visualization 'missing' not available: Error: Request failed with status code 404.",
        );
        expect(wrapper.emitted("load")).toBeFalsy();
    });
});
