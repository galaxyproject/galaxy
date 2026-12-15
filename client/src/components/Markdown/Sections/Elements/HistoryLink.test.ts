import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import axios from "axios";
import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { embedKey } from "@/composables/embed";

import HistoryLink from "./HistoryLink.vue";

vi.mock("axios");
vi.mock("@/stores/historyStore", () => ({ useHistoryStore: () => ({ getHistoryNameById: () => "Shared history" }) }));

const localVue = getLocalVue();

function mountLink(embed: boolean) {
    return mount(HistoryLink as object, {
        props: { historyId: "h1" },
        global: { ...localVue, provide: { [embedKey]: ref(embed) } },
    });
}

describe("HistoryLink", () => {
    it("imports the history in place", async () => {
        const link = mountLink(false).find('[data-description="history import link"]');
        expect(link.element.tagName).toBe("BUTTON");
        await link.trigger("click");
        expect(axios.post).toHaveBeenCalledWith("/api/histories", { history_id: "h1" });
    });

    it("opens the history in Galaxy when embedded", () => {
        const link = mountLink(true).find('[data-description="history import link"]');
        expect(link.element.tagName).toBe("A");
        expect(link.attributes("href")).toBe("/histories/view?id=h1");
        expect(link.attributes("target")).toBe("_blank");
        expect(link.text()).toBe("Click to View History: Shared history");
    });
});
