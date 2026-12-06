import { createTestingPinia } from "@pinia/testing";
import { createTestRouter, getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import HistoryScrollList from "./HistoryScrollList.vue";

const localVue = getLocalVue();

function mountList(filter: string) {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    return mount(HistoryScrollList as object, {
        props: { filter },
        global: {
            ...localVue,
            stubs: { ...localVue.stubs, ScrollList: { template: '<div><slot name="search" /></div>' } },
        },
        pinia,
        router: createTestRouter(),
    });
}

describe("HistoryScrollList", () => {
    it("announces a too short search term politely instead of interrupting", () => {
        const wrapper = mountList("ab");

        const notice = wrapper.find(".alert-warning");

        expect(notice.text()).toContain("Search term is too short");
        // A warning alert is assertive by default; the search feedback is a status message
        expect(notice.attributes("role")).toBe("status");
    });

    it("shows no too short notice for a long enough term", () => {
        const wrapper = mountList("abc");

        expect(wrapper.text()).not.toContain("Search term is too short");
    });
});
