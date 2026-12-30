import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HDCADetailed, HistoryContentItemBase } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { refreshHistoryItem } from "@/components/History/model/refreshItem";
import { useDatasetCollectionStore } from "@/stores/datasetCollectionStore";

import CollectionEditView from "./CollectionEditView.vue";

const COLLECTION_ID = "collection-id";

vi.mock("@/components/History/model/refreshItem", () => ({ refreshHistoryItem: vi.fn() }));
vi.mock("@/composables/config", () => ({
    useConfig: () => ({ config: { value: {} }, isConfigLoaded: { value: true } }),
}));

const localVue = getLocalVue();
const { server, http } = useServerMock();

function detailedCollection() {
    return {
        id: COLLECTION_ID,
        hid: 3,
        history_id: "history-id",
        history_content_type: "dataset_collection",
        name: "my list",
        visible: true,
        elements: [],
    } as unknown as HDCADetailed;
}

async function mountView() {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);
    server.use(
        http.untyped.get(`/api/dataset_collections/${COLLECTION_ID}/attributes`, () =>
            HttpResponse.json({ dbkey: "?", extension: "txt" }),
        ),
        http.untyped.get(`/api/dataset_collections/${COLLECTION_ID}/suitable_converters`, () => HttpResponse.json([])),
    );
    useDatasetCollectionStore().saveCollection(detailedCollection());
    const wrapper = mount(CollectionEditView as object, {
        props: { collectionId: COLLECTION_ID },
        global: { ...localVue, stubs: { DbKeyProvider: true, DatatypesProvider: true } },
        pinia,
    });
    await flushPromises();
    return { wrapper };
}

describe("CollectionEditView", () => {
    function captureUpdates(respond = () => Promise.resolve()) {
        const updates: unknown[] = [];
        server.use(
            http.untyped.put(
                `/api/histories/history-id/contents/dataset_collections/${COLLECTION_ID}`,
                async ({ request }) => {
                    updates.push(await request.json());
                    await respond();
                    return HttpResponse.json({});
                },
            ),
        );
        return updates;
    }

    beforeEach(() => {
        vi.clearAllMocks();
    });

    it("saves the name and visibility together", async () => {
        const { wrapper } = await mountView();
        const updates = captureUpdates();

        await wrapper.find("input#name").setValue("new name");
        await wrapper.find("#form-element-visible input").setValue(false);
        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await vi.waitFor(() => expect(refreshHistoryItem).toHaveBeenCalledOnce());

        expect(updates).toEqual([{ name: "new name", visible: false }]);
    });

    it("saves while a history update has replaced the details with a summary", async () => {
        const { wrapper } = await mountView();
        const updates = captureUpdates();
        const { elements: _elements, ...summary } = detailedCollection();
        server.use(http.untyped.get(`/api/dataset_collections/${COLLECTION_ID}`, () => new Promise<never>(() => {})));
        useDatasetCollectionStore().saveCollections([summary as unknown as HistoryContentItemBase]);
        await flushPromises();

        await wrapper.find("#form-element-visible input").setValue(false);
        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await vi.waitFor(() => expect(refreshHistoryItem).toHaveBeenCalledOnce());

        expect(updates).toEqual([{ name: "my list", visible: false }]);
        expect(wrapper.find(".alert-danger").exists()).toBe(false);
    });

    it("keeps a choice made while the previous one is being saved", async () => {
        const { wrapper } = await mountView();
        let finishSave = () => {};
        const updates = captureUpdates(() => new Promise((resolve) => (finishSave = resolve)));
        const visibleSwitch = wrapper.find("#form-element-visible input");

        await visibleSwitch.setValue(false);
        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await vi.waitFor(() => expect(updates).toHaveLength(1));
        await visibleSwitch.setValue(true);
        finishSave();
        await vi.waitFor(() => expect(refreshHistoryItem).toHaveBeenCalledOnce());
        useDatasetCollectionStore().saveCollection({ ...detailedCollection(), visible: false });
        await flushPromises();

        expect((visibleSwitch.element as HTMLInputElement).checked).toBe(true);
    });
});
