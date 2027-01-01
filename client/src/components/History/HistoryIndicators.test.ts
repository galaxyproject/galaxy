import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import type { HistorySummary, RegisteredUser } from "@/api";
import { useUserStore } from "@/stores/userStore";

import HistoryIndicators from "./HistoryIndicators.vue";

function mountIndicators(history: Partial<HistorySummary>) {
    const localVue = getLocalVue();
    useUserStore().setCurrentUser({ id: "user_id", email: "owner@example.org", username: "owner" } as RegisteredUser);
    return mount(HistoryIndicators as object, {
        props: { history: { id: "history_id", count: 1, deleted: false, purged: false, ...history } },
        global: { ...localVue },
    });
}

/** What a screen reader reads from the icon-only pills: visible text plus the hidden text. */
function pillTexts(wrapper: ReturnType<typeof mount>) {
    return wrapper.findAll(".g-badge").map((pill) => pill.text().replace(/\s+/g, " "));
}

describe("HistoryIndicators", () => {
    it("names the tone and the meaning of the deleted pill", () => {
        const wrapper = mountIndicators({ deleted: true });

        expect(pillTexts(wrapper)).toEqual(["Danger: Deleted"]);
    });

    it("names the tone and the meaning of the purged pill", () => {
        const wrapper = mountIndicators({ deleted: true, purged: true });

        expect(pillTexts(wrapper)).toEqual(["Warning: Permanently deleted"]);
    });

    it("draws only its own icon on the deleted and purged pills", () => {
        const deleted = mountIndicators({ deleted: true }).find(".g-badge.g-danger");
        const purged = mountIndicators({ deleted: true, purged: true }).find(".g-badge.g-warning");

        expect(deleted.findAll("svg")).toHaveLength(1);
        expect(purged.findAll("svg")).toHaveLength(1);
    });

    it("names the meaning of the archived pill", () => {
        const wrapper = mountIndicators({ archived: true });

        expect(pillTexts(wrapper)).toEqual(["Archived"]);
    });
});
