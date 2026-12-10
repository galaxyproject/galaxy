import { createTestingPinia } from "@pinia/testing";
import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { resetMockConfig, setMockConfig } from "@/composables/__mocks__/config";
import { useUserStore } from "@/stores/userStore";

import HistoryGraphView from "./HistoryGraphView.vue";

vi.mock("@/composables/config");

vi.mock("./useHistoryGraph", () => ({
    useHistoryGraph: () => ({
        history: ref({ name: "My History", update_time: "2026-01-01T00:00:00", count: 1 }),
        loading: ref(false),
        error: ref(null),
        focusNodeId: ref(null),
        graphNodes: ref([{ id: "node" }]),
        graphEdges: ref([]),
        isTruncated: ref(false),
        toolExecutionNodes: ref([{ id: "node" }]),
    }),
}));

const localVue = getLocalVue();

function mountView(tab?: string, { anonymous = false } = {}) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);
    useUserStore().currentUser = anonymous
        ? { isAnonymous: true, nice_total_disk_usage: "0 bytes", total_disk_usage: 0 }
        : getFakeRegisteredUser();
    return mount(HistoryGraphView as object, {
        localVue,
        pinia,
        propsData: { historyId: "history_id", tab },
        stubs: {
            HistoryGraphOverview: true,
            HistoryGraphToolExecutions: true,
            HistoryGraphReport: true,
            HistoryDatasetsBadge: true,
            UtcDate: true,
        },
    });
}

function tabLabels(wrapper: ReturnType<typeof mountView>) {
    return wrapper.findAll(".nav-link").map((w) => w.text());
}

describe("HistoryGraphView", () => {
    beforeEach(() => {
        resetMockConfig();
    });

    it("shows the Summary tab when an LLM is configured", () => {
        setMockConfig({ llm_api_configured: true });
        const wrapper = mountView();
        expect(tabLabels(wrapper)).toEqual(["Overview", "Executions", "Summary"]);
    });

    it("hides the Summary tab when no LLM is configured", () => {
        setMockConfig({ llm_api_configured: false });
        const wrapper = mountView();
        expect(tabLabels(wrapper)).toEqual(["Overview", "Executions"]);
    });

    it("hides the Summary tab for anonymous users", () => {
        setMockConfig({ llm_api_configured: true });
        const wrapper = mountView(undefined, { anonymous: true });
        expect(tabLabels(wrapper)).toEqual(["Overview", "Executions"]);
    });

    it("opens a deep-linked Summary tab when an LLM is configured", () => {
        setMockConfig({ llm_api_configured: true });
        const wrapper = mountView("report");
        expect(wrapper.find(".nav-link.active").text()).toBe("Summary");
        expect(wrapper.findComponent({ name: "HistoryGraphReport" }).exists()).toBe(true);
    });

    it("falls back to Overview and does not request a summary for a deep-linked Summary tab without an LLM", () => {
        setMockConfig({ llm_api_configured: false });
        const wrapper = mountView("report");
        expect(wrapper.find(".nav-link.active").text()).toBe("Overview");
        expect(wrapper.findComponent({ name: "HistoryGraphReport" }).exists()).toBe(false);
    });
});
