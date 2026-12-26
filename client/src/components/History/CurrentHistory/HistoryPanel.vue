<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed, onMounted, ref, unref, watch } from "vue";

import { type HistoryItemSummary, type HistorySummaryExtended, userOwnsHistory } from "@/api";
import ExpandedItems from "@/components/History/Content/ExpandedItems";
import { getClientFilters, HistoryFilters, itemPassesFilters } from "@/components/History/HistoryFilters";
import { deleteContent, updateContentFields } from "@/components/History/model/queries";
import { useSelectedItems } from "@/composables/selectedItems/selectedItems";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import { useHistoryItemsStore } from "@/stores/historyItemsStore";
import { useHistoryStore } from "@/stores/historyStore";
import { useStorageOperationsStore } from "@/stores/storageOperationsStore";
import { useUserStore } from "@/stores/userStore";
import { type Alias, getOperatorForAlias } from "@/utils/filtering";
import { setItemDragstart } from "@/utils/setDrag";
import { refreshHistoryFromPush } from "@/watch/watchHistory";

import { useHistoryDragDrop } from "../../../composables/historyDragDrop";

import HistoryCounter from "./HistoryCounter.vue";
import HistoryDetails from "./HistoryDetails.vue";
import HistoryDropZone from "./HistoryDropZone.vue";
import HistoryEmpty from "./HistoryEmpty.vue";
import HistoryMessages from "./HistoryMessages.vue";
import HistoryOperations from "./HistoryOperations/HistoryOperations.vue";
import OperationErrorDialog from "./HistoryOperations/OperationErrorDialog.vue";
import SelectionChangeWarning from "./HistoryOperations/SelectionChangeWarning.vue";
import HistorySelectionOperations from "./HistoryOperations/SelectionOperations.vue";
import HistorySelectionStatus from "./HistoryOperations/SelectionStatus.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import ContentItem from "@/components/History/Content/ContentItem.vue";
import ListingLayout from "@/components/History/Layout/ListingLayout.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface BackendFilterError {
    err_msg: string;
    err_code: number;
    column?: string;
    col?: string;
    operation?: Alias;
    op?: Alias;
    value?: string;
    val?: string;
    ValueError?: string;
}

interface Props {
    listOffset?: number;
    history: HistorySummaryExtended;
    filter?: string;
    filterable?: boolean;
    isMultiViewItem?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    listOffset: 0,
    filter: "",
    filterable: false,
    isMultiViewItem: false,
});

const emit = defineEmits<{
    (e: "view-collection", item: HistoryItemSummary, currentOffset: number): void;
}>();

const filterClass = HistoryFilters;
const filterText = ref("");
const invisibleHistoryItems = ref<Record<string, any>>({});
const isLoading = ref(false);
const offsetQueryParam = ref(0);
const searchError = ref<BackendFilterError | undefined>(undefined);
const showAdvanced = ref(false);
const filterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
// The toggle of the search is with the other filters, in the counters of the history.
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(filterText, filterMenu, {
    showAdvanced,
    enabled: computed(() => props.filterable),
});
const operationRunning = ref<string | null>(null);
const operationError = ref(null);
const querySelectionBreak = ref(false);

const { currentFilterText, currentHistoryId, pinnedHistories, storedHistories } = storeToRefs(useHistoryStore());
const { lastCheckedTime, isWatching } = storeToRefs(useHistoryItemsStore());

const historyStore = useHistoryStore();
const historyItemsStore = useHistoryItemsStore();
const storageOperationsStore = useStorageOperationsStore();
const { currentUser } = storeToRefs(useUserStore());

const historyIdComputed = computed(() => props.history.id);
const { showDropZone, onDragEnter, onDragLeave, onDragOver, onDrop } = useHistoryDragDrop(historyIdComputed);
const totalMatchesCount = computed(() => historyItemsStore.getTotalMatchesCount(props.history.id));

const currentUserOwnsHistory = computed(() => {
    return userOwnsHistory(currentUser.value, props.history);
});
const canEditHistory = computed(() => {
    return currentUserOwnsHistory.value && !props.history.deleted && !props.history.archived;
});

const historyUpdateTime = computed(() => {
    return props.history.update_time;
});

const queryKey = computed(() => {
    return `${props.history.id}-${filterText.value}`;
});

const queryDefault = computed(() => {
    return !filterText.value;
});

const isProcessing = computed(() => {
    if (!operationRunning.value) {
        return false;
    }
    return operationRunning?.value >= props.history.update_time;
});

const historyItems = computed(() => {
    return historyItemsStore.getHistoryItems(props.history.id, filterText.value);
});

const activeStorageRuns = computed(() => {
    return storageOperationsStore.getActiveRuns(props.history.id);
});

const visibleHistoryItems = computed(() => {
    return historyItems.value.filter((item) => !invisibleHistoryItems.value[item.hid]);
});

const formattedSearchError = computed(() => {
    const newError = unref(searchError);
    if (!newError) {
        return null;
    }

    const { column, col, operation, op, value, val, err_msg, ValueError } = newError;
    const alias = operation || op;
    const operator = alias ? getOperatorForAlias(alias) : ":";

    return {
        filter: `${column || col}${operator}`,
        value: value || val,
        msg: err_msg,
        typeError: ValueError,
    };
});

/** Returns a string that indicates whether all the pinned histories have annotations,
 * tags, both, or none of them.
 * This is used to format the `DetailsLayout` header uniformly for multi-view histories.
 */
const detailsSummarized = computed(() => {
    if (!props.isMultiViewItem) {
        return undefined;
    }
    if (pinnedHistories.value.length === 0) {
        return "hidden";
    }

    let annotation = false;
    let tags = false;
    let loaded = true;

    for (const h of pinnedHistories.value) {
        const history = storedHistories.value[h.id];
        if (!history) {
            loaded = false;
            break;
        }
        if (history.annotation) {
            annotation = true;
        }
        if (history.tags.length > 0) {
            tags = true;
        }
    }

    if (!loaded || (annotation && tags)) {
        return "both";
    } else if (annotation) {
        return "annotation";
    } else if (tags) {
        return "tags";
    } else {
        return "none";
    }
});

const storeFilterText = computed(() => {
    if (props.history.id !== currentHistoryId.value) {
        return "";
    }
    return currentFilterText.value || "";
});

watch(offsetQueryParam, () => loadHistoryItems());

watch(
    () => queryKey.value,
    () => {
        invisibleHistoryItems.value = {};
        offsetQueryParam.value = 0;
        loadHistoryItems();
    },
);

watch(
    () => props.filter,
    (newVal) => (filterText.value = newVal),
);

watch(filterText, (newFilterTextValue) => {
    if (props.filterable) {
        historyStore.setFilterText(props.history.id, newFilterTextValue);
    }
});

watch(storeFilterText, (newFilterTextValue) => {
    if (props.filterable) {
        filterText.value = newFilterTextValue;
    }
});

watch(historyUpdateTime, async () => await loadHistoryItems());

watch(
    () => props.history.id,
    (newValue, currentValue) => {
        if (newValue !== currentValue) {
            operationRunning.value = null;
        }
    },
);

watch(historyItems, (newHistoryItems) => {
    if (!invisibleHistoryItems.value) {
        return;
    }

    // Re-hide invisible history items when `historyItems` changes
    for (const newHistoryItem of newHistoryItems) {
        if (invisibleHistoryItems.value[newHistoryItem.hid]) {
            invisibleHistoryItems.value[newHistoryItem.hid] = false;
        }
    }
});

function getHighlight(item: HistoryItemSummary) {
    if (unref(isLoading)) {
        return undefined;
    }

    const highlightsKey = parseInt(filterClass.getFilterValue(unref(filterText), "related"));
    if (!highlightsKey) {
        return undefined;
    }

    if (highlightsKey === item.hid) {
        return "active";
    }

    if (item.hid > highlightsKey) {
        return "output";
    }

    return "input";
}

function hasMatches(items: HistoryItemSummary[]) {
    return !!items && items.length > 0;
}

function isDataset(item: HistoryItemSummary) {
    return item.history_content_type === "dataset";
}

async function loadHistoryItems() {
    isLoading.value = true;
    try {
        await historyItemsStore.fetchHistoryItems(props.history.id, filterText.value, offsetQueryParam.value);
        searchError.value = undefined;
    } catch (error: any) {
        if (error.response && error.response.data && error.response.data.err_msg) {
            console.debug("HistoryPanel - Load items error:", error.response.data.err_msg);
            searchError.value = error.response.data;
        } else {
            console.debug("HistoryPanel - Load items error.", error);
        }
    } finally {
        isLoading.value = false;
    }
}

async function onDelete(item: HistoryItemSummary, recursive = false) {
    isLoading.value = true;
    hideIfFilteredOut(item, { deleted: true });

    try {
        await deleteContent(item, { recursive: recursive });
        updateContentStats();
    } catch (error) {
        invisibleHistoryItems.value[item.hid] = false;
        onOperationError({ errorMessage: error });
    } finally {
        isLoading.value = false;
    }
}

function onHideSelection(selectedItems: HistoryItemSummary[]) {
    for (const item of selectedItems) {
        setInvisible(item);
    }
}

function onScroll(newOffset: number) {
    offsetQueryParam.value = newOffset;
}

async function onUndelete(item: HistoryItemSummary) {
    await updateItem(item, { deleted: false });
}

async function onUnhide(item: HistoryItemSummary) {
    await updateItem(item, { visible: true });
}

async function updateItem(item: HistoryItemSummary, change: Partial<HistoryItemSummary>) {
    hideIfFilteredOut(item, change);
    isLoading.value = true;

    try {
        await updateContentFields(item, change);
        updateContentStats();
    } catch (error) {
        invisibleHistoryItems.value[item.hid] = false;
        onOperationError({ errorMessage: error });
    } finally {
        isLoading.value = false;
    }
}

function updateContentStats() {
    historyStore.updateContentStats(props.history.id);
}

function reloadContents() {
    // ``startWatchingHistory`` is idempotent, so the prior call did nothing
    // once SSE/polling was already initialized. Force a refresh through the
    // same code path SSE pushes use so the user-initiated click actually
    // re-fetches the history and items.
    refreshHistoryFromPush().catch((err) => console.error("Manual history refresh failed:", err));
}

function setInvisible(item: HistoryItemSummary) {
    unref(invisibleHistoryItems)[item.hid] = true;
}

/** Optimistically hides `item` if `change` takes it out of the current filter. */
function hideIfFilteredOut(item: HistoryItemSummary, change: Partial<HistoryItemSummary>) {
    if (!itemPassesFilters(getClientFilters(filterText.value), { ...item, ...change })) {
        setInvisible(item);
    }
}

function onTagChange(item: HistoryItemSummary, newTags: string[]) {
    item.tags = newTags;
}

function onOperationError(error: any) {
    console.debug("HistoryPanel - Operation error.", error);
    operationError.value = error;
}

function updateFilterValue(filterKey: string, newValue: any) {
    const currentFilterText = filterText.value;
    filterText.value = filterClass.setFilterValue(currentFilterText, filterKey, newValue);
}

function getItemKey(item: HistoryItemSummary) {
    return itemUniqueKey(item);
}

function itemUniqueKey(item: HistoryItemSummary) {
    return `${item.history_content_type}-${item.id}`;
}

onMounted(async () => {
    // `filterable` here indicates if this is the current history panel
    if (props.filterable && !props.filter) {
        filterText.value = storeFilterText.value;
    }
    await loadHistoryItems();
    // if there is a listOffset, we are coming from a collection view, so focus on item at that offset
    if (props.listOffset) {
        resetFocusToOffset(props.listOffset);
    }
});

const {
    selectedItems,
    showSelection,
    isQuerySelection,
    selectionSize,
    setShowSelection,
    selectAllInCurrentQuery,
    isRangeSelectAnchor,
    isSelected,
    setSelected,
    initKeySelection,
    resetFocusToOffset,
    resetSelection,
    itemRefs,
    onClick,
    onKeyDown,
} = useSelectedItems<HistoryItemSummary, typeof ContentItem>({
    scopeKey: queryKey,
    getItemKey: getItemKey,
    filterText: filterText,
    totalItemsInQuery: computed(() => totalMatchesCount.value ?? 0),
    allItems: historyItems,
    filterClass: HistoryFilters,
    selectable: canEditHistory,
    querySelectionBreak: () => {
        querySelectionBreak.value = true;
    },
    onDelete,
    expectedKeyDownClass: "content-item",
    disallowedKeyDownClasses: ["sub-item"],
});
</script>

<template>
    <ExpandedItems
        v-slot="{ expandedCount, isExpanded, setExpanded, collapseAll }"
        :scope-key="props.history.id"
        :get-item-key="getItemKey">
        <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
        <section
            class="history-layout d-flex flex-column w-100 h-100"
            @drop.prevent="onDrop"
            @dragenter.prevent="onDragEnter"
            @dragover="onDragOver"
            @dragleave.prevent="onDragLeave">
            <slot name="navigation" :history="history" />

            <FilterMenu
                v-if="filterable"
                v-show="searchVisible"
                ref="filterMenu"
                :key="props.history.id"
                v-model:filter-text="filterText"
                v-model:show-advanced="showAdvanced"
                class="content-operations-filters mx-3"
                name="History Items"
                placeholder="search datasets"
                :filter-class="filterClass"
                :loading="isLoading"
                :search-error="searchError" />

            <section v-if="!showAdvanced" class="history-panel-details">
                <HistoryDetails :history="history" :writeable="canEditHistory" :summarized="detailsSummarized" />

                <HistoryMessages v-if="!isMultiViewItem" :history="history" :current-user="currentUser" />

                <HistoryCounter
                    v-model:filter-text="filterText"
                    :history="history"
                    :is-watching="isWatching"
                    :last-checked="lastCheckedTime"
                    :show-controls="canEditHistory"
                    :owned-by-current-user="userOwnsHistory(currentUser, history)"
                    :hide-reload="isMultiViewItem"
                    :search-collapsible="searchCollapsible"
                    :search-visible="searchVisible"
                    :search-active="searchActive"
                    @toggle-search="toggleSearch"
                    @reload-contents="reloadContents" />

                <HistoryOperations
                    v-model:operation-running="operationRunning"
                    class="history-panel-operations"
                    :history="history"
                    :editable="canEditHistory"
                    :is-multi-view-item="isMultiViewItem"
                    :active-storage-runs="activeStorageRuns"
                    :show-selection="showSelection"
                    :expanded-count="expandedCount"
                    :has-matches="hasMatches(historyItems)"
                    @update:show-selection="setShowSelection"
                    @collapse-all="collapseAll">
                    <template v-slot:selection-operations>
                        <HistorySelectionOperations
                            v-model:operation-running="operationRunning"
                            :history="history"
                            :is-multi-view-item="isMultiViewItem"
                            :filter-text="filterText"
                            :content-selection="selectedItems"
                            :selection-size="selectionSize"
                            :is-query-selection="isQuerySelection"
                            :total-items-in-query="totalMatchesCount"
                            @update:show-selection="setShowSelection"
                            @operation-error="onOperationError"
                            @hide-selection="onHideSelection"
                            @reset-selection="resetSelection" />

                        <HistorySelectionStatus
                            v-if="showSelection"
                            :selection-size="selectionSize"
                            @select-all="selectAllInCurrentQuery()"
                            @reset-selection="resetSelection" />
                    </template>
                </HistoryOperations>

                <SelectionChangeWarning v-if="!isMultiViewItem" :query-selection-break="querySelectionBreak" />

                <OperationErrorDialog
                    v-if="operationError"
                    :operation-error="operationError"
                    @hide="operationError = null" />
            </section>

            <section
                v-show="!showAdvanced"
                class="history-panel-items position-relative flex-grow-1 scroller overflow-hidden">
                <HistoryDropZone v-if="showDropZone" />
                <div class="h-100">
                    <div v-if="isLoading && historyItems && historyItems.length === 0">
                        <GAlert class="m-2" variant="info" show>
                            <LoadingSpan message="Loading History" />
                        </GAlert>
                    </div>
                    <GAlert v-else-if="isProcessing" class="m-2" variant="info" show>
                        <LoadingSpan message="Processing operation" />
                    </GAlert>
                    <div v-else-if="historyItems.length === 0">
                        <HistoryEmpty v-if="queryDefault" :writable="canEditHistory" class="m-2" />

                        <GAlert v-else-if="formattedSearchError" class="m-2" variant="danger" show>
                            Error in filter:
                            <a href="javascript:void(0)" @click="showAdvanced = true">
                                {{ formattedSearchError.filter }}'{{ formattedSearchError.value }}'
                            </a>
                        </GAlert>
                        <GAlert v-else class="m-2" variant="info" show> No data found for selected filter. </GAlert>
                    </div>
                    <ListingLayout
                        v-else
                        :offset="listOffset"
                        :items="visibleHistoryItems"
                        :query-key="queryKey"
                        data-key="hid"
                        @scroll="onScroll">
                        <template v-slot:item="{ item, currentOffset }">
                            <ContentItem
                                :id="item.hid"
                                :ref="itemRefs[itemUniqueKey(item)]"
                                is-history-item
                                :item="item"
                                :name="item.name"
                                :writable="canEditHistory"
                                :expand-dataset="isExpanded(item)"
                                :is-dataset="isDataset(item)"
                                :is-range-select-anchor="isRangeSelectAnchor(item)"
                                :highlight="getHighlight(item)"
                                :selected="isSelected(item)"
                                :selectable="showSelection"
                                :filterable="filterable"
                                :get-item-key="getItemKey"
                                :select-click-handler="onClick"
                                @on-key-down="onKeyDown(item, $event)"
                                @drag-start="
                                    setItemDragstart(
                                        item,
                                        $event,
                                        showSelection && isSelected(item),
                                        selectionSize,
                                        selectedItems,
                                    )
                                "
                                @init-key-selection="initKeySelection"
                                @tag-click="updateFilterValue('tag', $event)"
                                @tag-change="onTagChange"
                                @toggle-highlights="updateFilterValue('related', item.hid)"
                                @update:expand-dataset="setExpanded(item, $event)"
                                @update:selected="setSelected(item, $event)"
                                @view-collection="emit('view-collection', item, currentOffset)"
                                @delete="onDelete"
                                @undelete="onUndelete(item)"
                                @unhide="onUnhide(item)">
                                <template v-slot:sub_items="slotProps">
                                    <div v-if="slotProps.subItemsVisible" class="pl-2 sub-items-content">
                                        <ContentItem
                                            v-for="subItem in item.sub_items"
                                            :id="subItem.hid"
                                            :key="subItem.id"
                                            :item="subItem"
                                            :name="subItem.name"
                                            :expand-dataset="isExpanded(subItem)"
                                            :is-dataset="isDataset(subItem)"
                                            :is-sub-item="true"
                                            @update:expand-dataset="setExpanded(subItem, $event)" />
                                    </div>
                                </template>
                            </ContentItem>
                        </template>
                    </ListingLayout>
                </div>
            </section>
        </section>
    </ExpandedItems>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.sub-items-content {
    background: $body-bg;
}

// The name, tags and counters above the items take half of a phone screen. There they scroll away
// with the items, and only the operations stay in reach.
@include compact-viewport {
    .history-layout {
        overflow-y: auto;
    }

    .history-panel-details {
        // lets the operations stick to the panel instead of to this block
        display: contents;
    }

    // The search opens under its toggle in the counters, not above the name of the history.
    .content-operations-filters {
        order: 1;
    }

    .history-panel-operations,
    .history-panel-operations ~ *,
    .history-panel-items {
        order: 2;
    }

    .history-panel-operations {
        position: sticky;
        top: calc(-1 * var(--center-scroll-padding, 0px));
        z-index: 10;
    }

    .history-panel-items {
        flex: none !important;
        overflow: visible !important;

        > div {
            height: auto !important;
        }

        :deep(.listing-layout) {
            position: static;
            height: auto;
            overflow: visible;
        }
    }
}
</style>
