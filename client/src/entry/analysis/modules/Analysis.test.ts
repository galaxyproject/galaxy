import { createTestingPinia } from "@pinia/testing";
import { createTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";
import { defineComponent, h, onMounted } from "vue";

import { COMPACT_VIEWPORT_QUERY, NARROW_TOUCH_QUERY } from "@/composables/useCompactViewport";
import { useActivityStore } from "@/stores/activityStore";
import { useChatStore } from "@/stores/chatStore";
import { eventBus } from "@/utils/eventBus";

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

let matchingQueries: string[] = [];
const viewportListeners = new Map<(event: { matches: boolean }) => void, string>();

/**
 * Makes the viewport report as phone-sized (or not) to media queries. Every caller shares one
 * query for it, which outlives a test, so a change is reported as a browser would.
 */
function stubViewport(compact: boolean, narrowTouch = false) {
    matchingQueries = [...(compact ? [COMPACT_VIEWPORT_QUERY] : []), ...(narrowTouch ? [NARROW_TOUCH_QUERY] : [])];
    vi.stubGlobal(
        "matchMedia",
        vi.fn((query: string) => ({
            get matches() {
                return matchingQueries.includes(query);
            },
            media: query,
            addEventListener: (_type: string, listener: (event: { matches: boolean }) => void) =>
                viewportListeners.set(listener, query),
            removeEventListener: (_type: string, listener: (event: { matches: boolean }) => void) =>
                viewportListeners.delete(listener),
        })),
    );
    viewportListeners.forEach((query, listener) => listener({ matches: matchingQueries.includes(query) }));
}

async function mountShell(compact: boolean, narrowTouch = false) {
    stubViewport(compact, narrowTouch);
    const router = createTestRouter([
        { path: "/", component: countingPage("Home", []) },
        { path: "/other", component: countingPage("Other", []) },
        { path: "/galaxyai", component: countingPage("Chat", []) },
    ]);
    await router.push("/");
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    const wrapper = mount(Analysis, { global: { plugins: [router, pinia] } });
    await flushPromises();
    return { wrapper, router, activityStore: useActivityStore("default"), chatStore: useChatStore() };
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

    it("closes the panels when the route that is showing is pushed again", async () => {
        const { wrapper, activityStore } = await mountShell(true);

        await wrapper.find("[data-description='compact history toggle']").trigger("click");
        expect(wrapper.find(".flex-panel.right").exists()).toBe(true);
        eventBus.emit("router-push");
        await flushPromises();
        expect(wrapper.find(".flex-panel.right").exists()).toBe(false);

        activityStore.toggleSideBar("tools");
        await flushPromises();
        eventBus.emit("router-push");
        expect(activityStore.isSideBarOpen).toBe(false);
    });

    it("keeps a side panel that opens along with a push of the route that is showing", async () => {
        const { activityStore } = await mountShell(true);

        activityStore.toggleSideBar("tools");
        eventBus.emit("router-push");
        await flushPromises();
        expect(activityStore.isSideBarOpen).toBe(true);
    });

    it("counts the docked chat as a panel on a compact viewport", async () => {
        const { wrapper, router, activityStore, chatStore } = await mountShell(true);
        const toggle = wrapper.find("[data-description='compact history toggle']");

        activityStore.toggleSideBar("tools");
        await flushPromises();
        chatStore.dockChat("right");
        await flushPromises();
        expect(wrapper.find("#chat-panel").exists()).toBe(true);
        expect(activityStore.isSideBarOpen).toBe(false);

        await toggle.trigger("click");
        expect(wrapper.find("#chat-panel").exists()).toBe(false);
        expect(wrapper.find(".flex-panel.right").exists()).toBe(true);

        chatStore.dockChat("right");
        await flushPromises();
        expect(wrapper.findAll(".flex-panel").length).toBe(1);

        activityStore.toggleSideBar("tools");
        await flushPromises();
        expect(wrapper.find("#chat-panel").exists()).toBe(false);

        chatStore.dockChat("right");
        await router.push("/other");
        await flushPromises();
        expect(wrapper.find("#chat-panel").exists()).toBe(false);
    });

    it("uncovers the chat docked at the bottom when it is toggled under a panel", async () => {
        const { wrapper, router, activityStore, chatStore } = await mountShell(true);
        const toggle = wrapper.find("[data-description='compact history toggle']");
        const chatPanel = () => wrapper.findComponent({ name: "ChatPanel" });
        chatStore.setLocation("bottom");

        await toggle.trigger("click");
        chatStore.toggleChat();
        await flushPromises();
        expect(chatPanel().exists()).toBe(true);
        expect(wrapper.find(".flex-panel.right").exists()).toBe(false);

        // a panel covers the chat without closing it, and the chat that comes back is the same one
        const element = chatPanel().element;
        for (const openPanel of [() => activityStore.toggleSideBar("tools"), () => toggle.trigger("click")]) {
            openPanel();
            await flushPromises();
            expect(chatPanel().exists()).toBe(true);
            chatStore.toggleChat();
            await flushPromises();
            expect(chatPanel().element).toBe(element);
            expect(activityStore.isSideBarOpen).toBe(false);
            expect(wrapper.find(".flex-panel.right").exists()).toBe(false);
        }

        // it covers nothing, so a page that opens leaves it in place
        await router.push("/other");
        await flushPromises();
        expect(chatPanel().exists()).toBe(true);

        // in view, a toggle closes it
        chatStore.toggleChat();
        await flushPromises();
        expect(chatPanel().exists()).toBe(false);
    });

    it("starts with the history panel closed on an upright tablet and shows it on its side", async () => {
        const { wrapper, activityStore } = await mountShell(false, true);

        expect(wrapper.find("#columns").classes()).not.toContain("compact-shell");
        expect(activityStore.isSideBarOpen).toBe(true);
        expect(wrapper.find("#right").exists()).toBe(false);
        expect(wrapper.find(".history-expand-button").exists()).toBe(true);

        stubViewport(false, false);
        await flushPromises();
        expect(wrapper.find("#right").exists()).toBe(true);

        stubViewport(false, true);
        await flushPromises();
        expect(wrapper.find("#right").exists()).toBe(false);
    });

    it("closes the history panel of a phone that is turned on its side", async () => {
        const { wrapper, activityStore } = await mountShell(true, true);
        await wrapper.find("[data-description='compact history toggle']").trigger("click");
        expect(wrapper.find("#right").exists()).toBe(true);

        // wide enough for the desktop layout, whose tool panel is open, but not for a second panel
        stubViewport(false, true);
        await flushPromises();
        expect(activityStore.isSideBarOpen).toBe(true);
        expect(wrapper.find("#right").exists()).toBe(false);
    });

    it("brings the history panel back when a narrow window is wide again", async () => {
        const { wrapper } = await mountShell(false);

        stubViewport(true);
        await flushPromises();
        expect(wrapper.find("#right").exists()).toBe(false);

        stubViewport(false);
        await flushPromises();
        expect(wrapper.find("#right").exists()).toBe(true);
    });

    it("keeps the chat that is docked from the center chat", async () => {
        const { wrapper, router, chatStore } = await mountShell(true);
        await router.push("/galaxyai");
        await flushPromises();

        chatStore.dockChat("right");
        eventBus.emit("router-push");
        await router.push("/");
        await flushPromises();
        expect(wrapper.find("#chat-panel").exists()).toBe(true);
    });

    it("leaves the docked chat next to the other panels on a wide viewport", async () => {
        const { wrapper, router, activityStore, chatStore } = await mountShell(false);

        chatStore.dockChat("right");
        await router.push("/other");
        await flushPromises();
        expect(wrapper.find("#chat-panel").exists()).toBe(true);
        expect(wrapper.find("#right").exists()).toBe(true);
        expect(activityStore.isSideBarOpen).toBe(true);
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
