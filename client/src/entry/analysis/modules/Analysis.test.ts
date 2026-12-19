import { createTestingPinia } from "@pinia/testing";
import { createTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, onMounted } from "vue";

import { COMPACT_VIEWPORT_QUERY } from "@/composables/useCompactViewport";
import { useActivityStore } from "@/stores/activityStore";

import Analysis from "./Analysis.vue";

vi.mock("@/components/ActivityBar/ActivityBar.vue", () => ({ default: { name: "ActivityBar", render: () => null } }));
vi.mock("@/components/History/Index.vue", () => ({ default: { name: "HistoryIndex", render: () => null } }));
vi.mock("@/components/GalaxyAI.vue", () => ({ default: { name: "GalaxyAI", render: () => null } }));
vi.mock("@/components/GalaxyAI/ChatPanel.vue", () => ({ default: { name: "ChatPanel", render: () => null } }));
vi.mock("@/components/Upload/DragAndDropModal.vue", () => ({
    default: { name: "DragAndDropModal", render: () => null },
}));
vi.mock("@/entry/analysis/modules/CenterFrame.vue", () => ({
    default: { name: "CenterFrame", render: () => null },
}));

function countingPage(name: string, mounts: string[]) {
    return defineComponent({
        name,
        setup() {
            onMounted(() => mounts.push(name));
            return () => h("div", name);
        },
    });
}

async function mountAnalysis() {
    const mounts: string[] = [];
    const router = createTestRouter([
        { path: "/tools/list", component: countingPage("ToolsList", mounts), meta: { reuseOnQueryChange: true } },
        { path: "/other", component: countingPage("Other", mounts) },
    ]);
    await router.push("/tools/list?search=fastqc");
    mount(Analysis, {
        global: {
            plugins: [router, createTestingPinia({ createSpy: vi.fn })],
            stubs: { FlexPanel: true, GButton: true },
        },
    });
    await flushPromises();
    return { mounts, router };
}

/** Makes the viewport report as phone-sized (or not) to media queries. */
function stubViewport(compact: boolean) {
    vi.stubGlobal(
        "matchMedia",
        vi.fn((query: string) => ({
            matches: compact && query === COMPACT_VIEWPORT_QUERY,
            media: query,
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
        })),
    );
}

async function mountShell(compact: boolean) {
    stubViewport(compact);
    const router = createTestRouter([
        { path: "/", component: countingPage("Home", []) },
        { path: "/other", component: countingPage("Other", []) },
    ]);
    await router.push("/");
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    const wrapper = mount(Analysis, { global: { plugins: [router, pinia] } });
    await flushPromises();
    return { wrapper, router, activityStore: useActivityStore("default") };
}

describe("Analysis", () => {
    afterEach(() => {
        vi.unstubAllGlobals();
    });

    it("shows the history panel next to the center panel on a wide viewport", async () => {
        const { wrapper, activityStore } = await mountShell(false);

        expect(wrapper.find("#columns").classes()).not.toContain("compact-shell");
        expect(wrapper.find(".flex-panel.right").exists()).toBe(true);
        expect(wrapper.find("[data-description='compact history toggle']").exists()).toBe(false);
        expect(activityStore.isSideBarOpen).toBe(true);
    });

    it("starts with the panels closed on a compact viewport", async () => {
        const { wrapper, activityStore } = await mountShell(true);

        expect(wrapper.find("#columns").classes()).toContain("compact-shell");
        expect(wrapper.find(".flex-panel.right").exists()).toBe(false);
        expect(activityStore.isSideBarOpen).toBe(false);
    });

    it("opens one panel at a time on a compact viewport and closes it on navigation", async () => {
        const { wrapper, router, activityStore } = await mountShell(true);
        const toggle = wrapper.find("[data-description='compact history toggle']");

        activityStore.toggleSideBar("tools");
        await toggle.trigger("click");
        expect(wrapper.find(".flex-panel.right").exists()).toBe(true);
        expect(toggle.attributes("aria-pressed")).toBe("true");
        expect(activityStore.isSideBarOpen).toBe(false);

        activityStore.toggleSideBar("tools");
        await flushPromises();
        expect(wrapper.find(".flex-panel.right").exists()).toBe(false);

        await toggle.trigger("click");
        await router.push("/other");
        await flushPromises();
        expect(wrapper.find(".flex-panel.right").exists()).toBe(false);
        expect(activityStore.isSideBarOpen).toBe(false);
    });

    it("keeps a reuseOnQueryChange page mounted while only its query changes", async () => {
        const { mounts, router } = await mountAnalysis();
        expect(mounts).toEqual(["ToolsList"]);

        await router.push("/tools/list?tag=collection_ops");
        await router.push("/tools/list");
        await flushPromises();
        expect(mounts).toEqual(["ToolsList"]);
    });

    it("mounts other pages afresh when their query changes", async () => {
        const { mounts, router } = await mountAnalysis();

        await router.push("/other?x=1");
        await router.push("/other?x=2");
        await flushPromises();
        expect(mounts).toEqual(["ToolsList", "Other", "Other"]);
    });
});
