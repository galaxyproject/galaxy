import type { HistoryItemSummary } from "@/api";
import { useDatasetCollectionStore } from "@/stores/datasetCollectionStore";
import { useDatasetStore } from "@/stores/datasetStore";
import { useHistoryStore } from "@/stores/historyStore";
import { refreshHistoryFromPush } from "@/watch/watchHistory";

/**
 * Brings the stores up to date after `item` was edited, including its history's count of hidden items.
 * A saved visibility shows at once; everything else once it is fetched.
 */
export async function refreshHistoryItem(item: HistoryItemSummary, saved: { visible?: boolean } = {}) {
    const historyStore = useHistoryStore();
    const datasetStore = useDatasetStore();
    const collectionStore = useDatasetCollectionStore();
    const isDataset = item.history_content_type === "dataset";
    const { id } = item;

    if (saved.visible !== undefined) {
        const stored = isDataset ? datasetStore.storedDatasets[id] : collectionStore.storedCollections[id];
        const updated = [{ ...(stored ?? item), visible: saved.visible }];
        datasetStore.saveDatasets(updated);
        collectionStore.saveCollections(updated);
    }

    const isLoading = () => (isDataset ? datasetStore.isLoadingDataset(id) : collectionStore.isLoadingCollection(id));
    const fetchItem = () => (isDataset ? datasetStore.fetchDataset({ id }) : collectionStore.fetchCollection({ id }));

    async function refreshItem() {
        if (isLoading()) {
            // This request may have read the item before the edit, and a new one would only join it
            await fetchItem();
        }
        if (item.history_id === historyStore.currentHistoryId) {
            await refreshHistoryFromPush();
        } else {
            await fetchItem();
        }
    }

    try {
        await Promise.all([refreshItem(), historyStore.updateContentStats(item.history_id)]);
    } catch (e) {
        console.error("Failed to refresh the history after editing an item", e);
    }
}
