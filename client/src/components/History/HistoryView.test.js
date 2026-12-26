import { getFakeRegisteredUser } from "@tests/test-data";
import { createTestRouter, getLocalVue } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { HttpResponse } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { setupSelectableMock } from "@/components/ObjectStore/mockServices";
import { useHistoryStore } from "@/stores/historyStore";
import { getHistoryByIdFromServer, setCurrentHistoryOnServer } from "@/stores/services/history.services";
import { useUserStore } from "@/stores/userStore";

import ContentItem from "./Content/ContentItem.vue";
import OperationErrorDialog from "./CurrentHistory/HistoryOperations/OperationErrorDialog.vue";
import HistoryView from "./HistoryView.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";

vi.mock("@/stores/services/history.services", () => ({
    getHistoryByIdFromServer: vi.fn(),
    setCurrentHistoryOnServer: vi.fn(),
}));

setupSelectableMock();

let localVue;

const { server, http } = useServerMock();

function create_history(historyId, userId, purged = false, archived = false) {
    const historyName = `${userId}'s History ${historyId}`;
    return {
        model_class: "History",
        id: historyId,
        name: historyName,
        purged: purged,
        archived: archived,
        deleted: purged,
        count: 10,
        annotation: "This is a history",
        tags: ["tag_1", "tag_2"],
        user_id: userId,
        contents_active: {
            deleted: 1,
            hidden: 2,
            active: 8,
        },
    };
}

function create_datasets(historyId, count, overrides = {}) {
    const contents = [];
    for (let index = 1; index <= count; index++) {
        contents.push({
            id: `dataset_${index}`,
            name: `Dataset ${index}`,
            history_id: historyId,
            hid: index,
            history_content_type: "dataset",
            deleted: false,
            visible: true,
            ...overrides[index],
        });
    }
    return {
        stats: {
            total_matches: count,
        },
        contents: contents,
    };
}

async function createWrapper(localVue, currentUserId, history, itemOverrides = {}) {
    getHistoryByIdFromServer.mockResolvedValue({ data: history, error: undefined });
    setCurrentHistoryOnServer.mockResolvedValue(history);
    const history_contents_result = create_datasets(history.id, history.count, itemOverrides);

    setupMockConfig({});
    server.use(
        http.get("/api/histories/{history_id}/contents", ({ response }) => {
            return response(200).json(history_contents_result);
        }),
    );

    const router = createTestRouter([{ path: "/history/:id", component: { template: "<div />" } }]);
    await router.push(`/history/${history.id}`);
    await router.isReady();

    const wrapper = mount(HistoryView, {
        props: { id: history.id },
        global: {
            ...localVue,
            provide: {
                store: {
                    dispatch: vi.fn,
                    getters: {},
                },
            },
        },
        // Passed at the top level (rather than spliced into `global.plugins`
        // by hand) so the VTU adapter replaces getLocalVue()'s default router
        // with this one instead of installing both and crashing with
        // "Cannot redefine property: $route".
        router,
    });
    const userStore = useUserStore();
    userStore.currentUser = getFakeRegisteredUser({ id: currentUserId });
    await flushPromises();
    return wrapper;
}

describe("History center panel View", () => {
    beforeEach(() => {
        localVue = getLocalVue();
    });

    it.each([false, true])("restores an item after a rate-limited deletion (recursive: %s)", async (recursive) => {
        const history = create_history("history_1", "user_1");
        const wrapper = await createWrapper(localVue, "user_1", history);
        const historyStore = useHistoryStore();
        const updateStats = vi.spyOn(historyStore, "updateContentStats").mockResolvedValue();
        const item = wrapper.findComponent(ContentItem).props("item");
        const errorBody = "<html><head><title>429 Too Many Requests</title></head></html>";
        let finishDelete;
        const deleteResponse = new Promise((resolve) => (finishDelete = resolve));
        const deleteRequest = vi.fn(async ({ request, params }) => {
            expect(params.id).toBe(item.id);
            expect(new URL(request.url).searchParams.get("recursive")).toBe(String(recursive));
            await deleteResponse;
            return new HttpResponse(errorBody, { status: 429, headers: { "Content-Type": "text/html" } });
        });
        server.use(http.delete("/api/histories/{history_id}/contents/{type}s/{id}", deleteRequest));

        wrapper.findComponent(ContentItem).vm.$emit("delete", item, recursive);
        await flushPromises();
        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(true);
        expect(wrapper.findAllComponents(ContentItem).length).toBe(9);

        finishDelete();
        await flushPromises();

        expect(deleteRequest).toHaveBeenCalledTimes(1);
        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(false);
        expect(updateStats).not.toHaveBeenCalled();
        expect(wrapper.findAllComponents(ContentItem).length).toBe(10);
        expect(item.deleted).toBe(false);
        const dialog = wrapper.findComponent(OperationErrorDialog);
        expect(dialog.props("operationError").errorMessage.message).toBe(
            "Too many requests, please wait and try again (429)",
        );
        dialog.vm.$emit("hide");
        await flushPromises();
        expect(wrapper.findComponent(OperationErrorDialog).exists()).toBe(false);

        server.use(
            http.delete(
                "/api/histories/{history_id}/contents/{type}s/{id}",
                () => new HttpResponse(null, { status: 204 }),
            ),
        );
        wrapper.findComponent(ContentItem).vm.$emit("delete", item, recursive);
        await flushPromises();
        expect(updateStats).toHaveBeenCalledTimes(1);
        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(false);
        expect(wrapper.findAllComponents(ContentItem).length).toBe(9);
        expect(wrapper.findComponent(OperationErrorDialog).exists()).toBe(false);
        wrapper.unmount();
    });

    it.each([
        ["undelete", "include deleted", true, 1, { 1: { deleted: true } }],
        ["delete", "include deleted", true, 3, {}],
        ["unhide", "include hidden", true, 2, { 2: { visible: false } }],
        ["delete", "include hidden", false, 3, {}],
        ["delete", "show active", false, 3, {}],
    ])("%s with %s filter keeps item shown: %s", async (operation, filter, kept, hid, overrides) => {
        const history = create_history("history_1", "user_1");
        const wrapper = await createWrapper(localVue, "user_1", history, overrides);
        const historyStore = useHistoryStore();
        vi.spyOn(historyStore, "updateContentStats").mockResolvedValue();
        const contentRequest = vi.fn(() => HttpResponse.json({}));
        server.use(
            http.put("/api/histories/{history_id}/contents/{type}s/{id}", contentRequest),
            http.delete("/api/histories/{history_id}/contents/{type}s/{id}", contentRequest),
        );
        const renderedHids = () => wrapper.findAllComponents(ContentItem).map((item) => item.props("id"));

        await wrapper.find(`[data-description='${filter} items button']`).trigger("click");
        await flushPromises();
        const before = renderedHids();
        expect(before).toContain(hid);

        const target = wrapper.findAllComponents(ContentItem).find((item) => item.props("id") === hid);
        await target.find(`.${operation}-btn`).trigger("click");
        await flushPromises();

        expect(contentRequest).toHaveBeenCalledTimes(1);
        if (kept) {
            expect(renderedHids()).toEqual(before);
        } else {
            expect(renderedHids()).toEqual(before.filter((renderedHid) => renderedHid !== hid));
        }
        wrapper.unmount();
    });

    it.each([
        ["undelete", "deleted:true", 1, { 1: { deleted: true } }],
        ["unhide", "visible:false", 2, { 2: { visible: false } }],
    ])("failed %s with %s filter reshows item and reports error", async (operation, filterText, hid, overrides) => {
        const history = create_history("history_1", "user_1");
        const wrapper = await createWrapper(localVue, "user_1", history, overrides);
        const historyStore = useHistoryStore();
        const updateStats = vi.spyOn(historyStore, "updateContentStats").mockResolvedValue();
        const contentRequest = vi.fn(() => HttpResponse.json({ err_msg: "Update failed" }, { status: 400 }));
        server.use(http.put("/api/histories/{history_id}/contents/{type}s/{id}", contentRequest));
        const renderedHids = () => wrapper.findAllComponents(ContentItem).map((item) => item.props("id"));

        vi.useFakeTimers();
        await wrapper.find("[data-description='filter text input']").setValue(filterText);
        vi.runOnlyPendingTimers();
        vi.useRealTimers();
        await flushPromises();
        expect(renderedHids()).toEqual([hid]);

        await wrapper.findComponent(ContentItem).find(`.${operation}-btn`).trigger("click");
        await flushPromises();

        expect(contentRequest).toHaveBeenCalledTimes(1);
        expect(updateStats).not.toHaveBeenCalled();
        expect(renderedHids()).toEqual([hid]);
        expect(wrapper.findComponent(OperationErrorDialog).props("operationError").errorMessage.message).toBe(
            "Update failed",
        );
        wrapper.unmount();
    });

    function expectCorrectLayout(wrapper) {
        // HistoryFilters should exist in HistoryView
        expect(wrapper.find("[data-description='filter text input']").exists()).toBe(true);
        // annotation
        expect(wrapper.find("[data-description='annotation value']").text()).toBe("This is a history");
        // StatelessTags
        const tags = wrapper.find(".stateless-tags");
        expect(tags.text()).toContain("tag_1");
        expect(tags.text()).toContain("tag_2");
        // HistoryCounter
        expect(wrapper.find("[data-description='show active items button']").text()).toEqual("8");
        expect(wrapper.find("[data-description='include deleted items button']").text()).toEqual("1");
        expect(wrapper.find("[data-description='include hidden items button']").text()).toEqual("2");
    }

    function storageDashboardButtonDisabled(wrapper) {
        return wrapper.find("[data-description='storage dashboard button']").classes().includes("g-disabled");
    }

    it("current user's current history", async () => {
        const history = create_history("history_1", "user_1", false);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        const historyStore = useHistoryStore();
        await historyStore.setCurrentHistory(history.id);

        // switch/import buttons: current history, should be a disabled switch
        const switchButton = wrapper.find("[data-description='switch to history button']").classes();
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.includes("g-disabled")).toBeTruthy();
        expect(importButton.exists()).toBe(false);

        // parts of the layout that should be similar for all cases
        expectCorrectLayout(wrapper);

        // storage dashboard button should be enabled
        expect(storageDashboardButtonDisabled(wrapper)).toBeFalsy();

        // make sure all history items show up
        const historyItems = wrapper.findAllComponents(ContentItem);
        expect(historyItems.length).toBe(10);
        for (let i = 0; i < historyItems.length; i++) {
            const hid = historyItems.length - i;
            expect(historyItems.at(i).props("id")).toBe(hid);
            expect(historyItems.at(i).props("name")).toBe(`Dataset ${hid}`);
        }
    });

    it("other user's history", async () => {
        const history = create_history("history_2", "user_2", false);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        // switch/import buttons: external history so should be importable
        const switchButton = wrapper.find("[data-description='switch to history button']");
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.exists()).toBe(false);
        expect(importButton.attributes("disabled")).toBeFalsy();

        // storage dashboard button should be disabled
        expect(storageDashboardButtonDisabled(wrapper)).toBeTruthy();

        // parts of the layout that should be similar for all cases
        expectCorrectLayout(wrapper);
    });

    it("same user, not current history", async () => {
        const history = create_history("history_3", "user_1", false);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        // switch/import buttons: not current history, switchable
        const switchButton = wrapper.find("[data-description='switch to history button']").classes();
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.includes("g-disabled")).toBeFalsy();
        expect(importButton.exists()).toBe(false);

        // storage dashboard button should be enabled
        expect(storageDashboardButtonDisabled(wrapper)).toBeFalsy();

        // parts of the layout that should be similar for all cases
        expectCorrectLayout(wrapper);
    });

    it("same user, purged history", async () => {
        const history = create_history("history_4", "user_1", true);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        // history purged, is switchable but not importable
        const switchButton = wrapper.find("[data-description='switch to history button']").classes();
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.includes("g-disabled")).toBeFalsy();
        expect(importButton.exists()).toBe(false);

        // storage dashboard button can be accessed
        expect(storageDashboardButtonDisabled(wrapper)).toBeFalsy();

        // instead we have an alert
        expect(wrapper.find("[data-description='history messages']").text()).toBe(
            "History has been permanently deleted",
        );
    });

    it("should not display archived message and should be importable when user is not owner and history is archived", async () => {
        const history = create_history("history_2", "user_2", false, true);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        const switchButton = wrapper.find("[data-description='switch to history button']");
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.exists()).toBe(false);
        expect(importButton.exists()).toBe(true);
        expect(importButton.attributes("disabled")).toBeFalsy();

        // storage dashboard button should be disabled
        expect(storageDashboardButtonDisabled(wrapper)).toBeTruthy();

        expectCorrectLayout(wrapper);
        // There is no message about the history status
        expect(wrapper.find("[data-description='history messages']").exists()).toBe(false);
    });

    it("links to the histories list after an import", async () => {
        const history = create_history("history_2", "user_2", false);
        const wrapper = await createWrapper(localVue, "user_1", history);
        await wrapper.setData({ copySuccess: true });

        const link = wrapper.findAll(".g-link").find((element) => element.text() === "View here");
        expect(link?.element.tagName).toBe("A");
        expect(link?.attributes("href")).toBe("/histories/list");
    });

    it("should display archived message and should not be importable when user is owner and history is archived", async () => {
        const history = create_history("history_2", "user_1", false, true);
        const wrapper = await createWrapper(localVue, "user_1", history);
        expect(wrapper.vm.history).toEqual(history);

        const switchButton = wrapper.find("[data-description='switch to history button']");
        const importButton = wrapper.find("[data-description='import history button']");
        expect(switchButton.exists()).toBe(true);
        expect(importButton.exists()).toBe(false);

        // storage dashboard button can be accessed
        expect(storageDashboardButtonDisabled(wrapper)).toBeFalsy();

        expectCorrectLayout(wrapper);
        expect(wrapper.find("[data-description='history messages']").text()).toBe("History has been archived");
    });
});
