import { ref } from "vue";

import type { GenericPair } from "@/components/Collections/common/buildCollectionModal";

import { type AutoPairingResult, autoPairWithCommonFilters, type HasName, splitIntoPairedAndUnpaired } from "./pairing";

import AutoPairing from "./common/AutoPairing.vue";

export function useAutoPairing<T extends HasName>() {
    const currentForwardFilter = ref("");
    const currentReverseFilter = ref("");
    const countPaired = ref(-1);
    const countUnpaired = ref(-1);
    const pairs = ref<GenericPair<T>[]>();
    const unpaired = ref<T[]>();
    let currentItems: T[] | undefined;

    function setSummary(summary: Pick<AutoPairingResult<T>, "pairs" | "unpaired">) {
        pairs.value = summary.pairs;
        unpaired.value = summary.unpaired;
        countPaired.value = summary.pairs.length;
        countUnpaired.value = summary.unpaired.length;
    }

    function onFilters(forwardFilter: string, reverseFilter: string) {
        currentForwardFilter.value = forwardFilter;
        currentReverseFilter.value = reverseFilter;
        if (currentItems) {
            setSummary(splitIntoPairedAndUnpaired(currentItems, forwardFilter, reverseFilter, true));
        }
    }

    function autoPair(selectedItems: T[]) {
        currentItems = selectedItems;
        const thisSummary = autoPairWithCommonFilters(selectedItems, true);
        currentForwardFilter.value = thisSummary.forwardFilter || "";
        currentReverseFilter.value = thisSummary.reverseFilter || "";
        setSummary(thisSummary);
    }

    function clearPairs() {
        currentItems = undefined;
        pairs.value = undefined;
        unpaired.value = undefined;
        countPaired.value = -1;
        countUnpaired.value = -1;
    }

    return {
        AutoPairing,
        autoPair,
        clearPairs,
        countPaired,
        countUnpaired,
        currentForwardFilter,
        currentReverseFilter,
        onFilters,
        pairs,
        unpaired,
    };
}
