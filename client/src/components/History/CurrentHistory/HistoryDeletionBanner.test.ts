import { createTestingPinia } from "@pinia/testing";
import { getFakeHistorySummary, getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { Toast } from "@/composables/toast";
import { useHistoryStore } from "@/stores/historyStore";

import HistoryDeletionBanner from "./HistoryDeletionBanner.vue";

vi.mock("@/composables/toast");

const localVue = getLocalVue();
const { server, http } = useServerMock();

const BANNER = "[data-description='history deletion banner']";
const KEEP_BUTTON = "[data-description='keep history button']";

const CURRENT_USER = getFakeRegisteredUser({ id: "current_user_id" });
const SCHEDULED_TIME = "2026-02-01T12:00:00";

function mountBanner(scheduledDeletionTime: string | null | undefined, historyData: object = {}) {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    const history = { ...getFakeHistorySummary(historyData), scheduled_deletion_time: scheduledDeletionTime };
    const wrapper = mount(HistoryDeletionBanner as object, {
        props: { history, currentUser: CURRENT_USER },
        global: withPlugins(localVue, pinia),
    });
    return { wrapper, historyStore: useHistoryStore(), history };
}

describe("HistoryDeletionBanner", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it("shows the scheduled deletion date and a keep button", () => {
        const { wrapper } = mountBanner(SCHEDULED_TIME);

        expect(wrapper.find(BANNER).exists()).toBe(true);
        expect(wrapper.text()).toContain("This history is scheduled for deletion on");
        expect(wrapper.find(KEEP_BUTTON).exists()).toBe(true);
    });

    it.each([[null], [undefined]])("is hidden when the scheduled deletion time is %s", (value) => {
        const { wrapper } = mountBanner(value);

        expect(wrapper.find(BANNER).exists()).toBe(false);
    });

    it("is hidden on a history owned by someone else", () => {
        const { wrapper } = mountBanner(SCHEDULED_TIME, { user_id: "another_user_id" });

        expect(wrapper.find(BANNER).exists()).toBe(false);
    });

    it("keeps the history, refreshes it and shows a success toast", async () => {
        const keptHistoryIds: string[] = [];
        server.use(
            http.put("/api/histories/{history_id}/keep", ({ params, response }) => {
                keptHistoryIds.push(params.history_id as string);
                return response(204).empty();
            }),
        );
        const { wrapper, historyStore, history } = mountBanner(SCHEDULED_TIME);

        await wrapper.find(KEEP_BUTTON).trigger("click");
        await flushPromises();

        expect(keptHistoryIds).toEqual([history.id]);
        expect(historyStore.loadHistoryById).toHaveBeenCalledWith(history.id);
        expect(Toast.success).toHaveBeenCalledTimes(1);
    });

    it("shows an error toast and does not refresh when keeping fails", async () => {
        server.use(
            http.put("/api/histories/{history_id}/keep", ({ response }) =>
                response("5XX").json({ err_code: 500, err_msg: "Keep failed" }, { status: 500 }),
            ),
        );
        const { wrapper, historyStore } = mountBanner(SCHEDULED_TIME);

        await wrapper.find(KEEP_BUTTON).trigger("click");
        await flushPromises();

        expect(historyStore.loadHistoryById).not.toHaveBeenCalled();
        expect(Toast.error).toHaveBeenCalledTimes(1);
        expect(Toast.success).not.toHaveBeenCalled();
    });
});
