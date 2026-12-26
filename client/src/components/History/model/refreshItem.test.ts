import { createTestingPinia } from "@pinia/testing";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HDADetailed, HistoryItemSummary } from "@/api";
import { useDatasetCollectionStore } from "@/stores/datasetCollectionStore";
import { useDatasetStore } from "@/stores/datasetStore";
import { useHistoryStore } from "@/stores/historyStore";
import { refreshHistoryFromPush } from "@/watch/watchHistory";

import { refreshHistoryItem } from "./refreshItem";

vi.mock("@/watch/watchHistory", () => ({ refreshHistoryFromPush: vi.fn(() => Promise.resolve()) }));

function item(history_id: string, history_content_type: string) {
    return { id: "item-id", history_id, history_content_type } as HistoryItemSummary;
}

describe("refreshHistoryItem", () => {
    beforeEach(() => {
        vi.clearAllMocks();
        setActivePinia(createTestingPinia({ createSpy: vi.fn }));
        useHistoryStore().setCurrentHistoryId("current");
        // @ts-expect-error computed values are writable with the testing pinia
        useHistoryStore().currentHistoryId = "current";
    });

    it("refreshes the current history", async () => {
        await refreshHistoryItem(item("current", "dataset"));
        expect(refreshHistoryFromPush).toHaveBeenCalledOnce();
        expect(useDatasetStore().fetchDataset).not.toHaveBeenCalled();
        expect(useHistoryStore().updateContentStats).toHaveBeenCalledWith("current");
    });

    it("fetches the item itself when it is in another history", async () => {
        await refreshHistoryItem(item("other", "dataset"));
        await refreshHistoryItem(item("other", "dataset_collection"));
        expect(refreshHistoryFromPush).not.toHaveBeenCalled();
        expect(useDatasetStore().fetchDataset).toHaveBeenCalledExactlyOnceWith({ id: "item-id" });
        expect(useDatasetCollectionStore().fetchCollection).toHaveBeenCalledExactlyOnceWith({ id: "item-id" });
    });

    it("shows a saved visibility at once, on what is stored now", () => {
        const store = useDatasetStore();
        vi.mocked(store.saveDatasets).mockImplementation(() => {});
        store.storedDatasets["item-id"] = { ...item("other", "dataset"), name: "stored" } as HDADetailed;
        refreshHistoryItem(item("other", "dataset"), { visible: false });
        expect(store.saveDatasets).toHaveBeenCalledWith([expect.objectContaining({ name: "stored", visible: false })]);
    });

    it("fetches again after a request that was already in flight", async () => {
        const store = useDatasetStore();
        // @ts-expect-error computed values are writable with the testing pinia
        store.isLoadingDataset = () => true;
        await refreshHistoryItem(item("other", "dataset"));
        expect(store.fetchDataset).toHaveBeenCalledTimes(2);
    });
});
