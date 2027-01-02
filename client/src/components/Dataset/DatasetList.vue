<script setup lang="ts">
import { faBurn, faCheckCircle, faCopy, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed, onMounted, ref } from "vue";

import { type HistoryItemSummary, type HistorySummary, isHDA } from "@/api";
import { copyHistoryItems, deleteDataset, loadDatasets } from "@/api/datasets";
import { updateTags } from "@/api/tags";
import type { RowIcon } from "@/components/Common/GTable.types";
import { STATES } from "@/components/History/Content/model/states";
import { useConfirmDialog } from "@/composables/confirmDialog";
import { useSerialTagSaves } from "@/composables/serialTagSaves";
import { Toast } from "@/composables/toast";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";

import { useDatasetTableActions } from "./useDatasetTableActions";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GPagination from "@/components/BaseComponents/GPagination.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import DelayedInput from "@/components/Common/DelayedInput.vue";
import GTable from "@/components/Common/GTable.vue";
import ListHeader from "@/components/Common/ListHeader.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import SelectorModal from "@/components/History/Modals/SelectorModal.vue";
import SwitchToHistoryLink from "@/components/History/SwitchToHistoryLink.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";
import UtcDate from "@/components/UtcDate.vue";

const breadcrumbItems = [{ title: "Datasets", to: "/datasets/list" }];

const allFields = [
    {
        key: "name",
        label: "Name",
        sortable: true,
    },
    {
        key: "tags",
        label: "Tags",
        sortable: false,
    },
    {
        key: "history_id",
        label: "History",
        sortable: true,
    },
    {
        key: "extension",
        label: "Extension",
        sortable: true,
    },
    {
        key: "update_time",
        label: "Updated",
        sortable: true,
    },
];

const columnOptions = allFields.map((field) => ({ key: field.key, label: field.label }));

const { confirm } = useConfirmDialog();

const query = ref("");
const searchInput = ref<InstanceType<typeof DelayedInput> | null>(null);
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(query, searchInput);
// The table stacks in the phone layout only: a narrow center panel on a desktop keeps the columns.
const { isCompact } = useCompactViewport();
const limit = ref(24);
const offset = ref(0);
const loading = ref(true);
const overlay = ref(false);
const sortDesc = ref(true);
const sortBy = ref("update_time");
const rows = ref<HistoryItemSummary[]>([]);
const selectedItemIds = ref<string[]>([]);
const totalDatasets = ref(0);
const visibleColumns = ref<string[]>(["name", "tags", "history_id", "extension", "update_time"]);
const bulkDeleteOrRestoreLoading = ref(false);
const bulkCopyLoading = ref(false);
const showBulkCopyModal = ref(false);
// one tag save queue per dataset, so an older tag list never lands after a newer one
const tagSaves = new Map<string, ReturnType<typeof useSerialTagSaves>["saveTags"]>();

const { datasetTableActions } = useDatasetTableActions(() => load(true));
const historyStore = useHistoryStore();
const { currentHistoryId, histories } = storeToRefs(historyStore);

const currentPage = computed(() => Math.floor(offset.value / limit.value) + 1);
const fields = computed(() => allFields.filter((field) => visibleColumns.value.includes(field.key)));
const showNotFound = computed(() => {
    return !loading.value && rows.value.length === 0 && query.value;
});
const showNotAvailable = computed(() => {
    return !loading.value && rows.value.length === 0 && !query.value;
});
const allSelected = computed(() => {
    return rows.value.length > 0 && selectedItemIds.value.length === rows.value.length;
});
const indeterminateSelected = computed(() => {
    return selectedItemIds.value.length > 0 && selectedItemIds.value.length < rows.value.length;
});
const selectedIndices = computed(() => {
    return rows.value
        .map((row, index) => (selectedItemIds.value.includes(row.id) ? index : -1))
        .filter((i) => i !== -1);
});
async function load(showOverlay = false) {
    if (showOverlay) {
        overlay.value = true;
    } else {
        loading.value = true;
    }

    try {
        const { data, totalMatches } = await loadDatasets({
            limit: limit.value,
            offset: offset.value,
            sortBy: sortBy.value,
            sortDesc: sortDesc.value,
            search: query.value,
        });

        rows.value = data;
        totalDatasets.value = totalMatches;
    } catch (e: any) {
        Toast.error(`Failed to load datasets: ${e}`);
    } finally {
        loading.value = false;
        overlay.value = false;
    }
}

function tagSavesFor(item: HistoryItemSummary) {
    const { history_content_type: contentType, id } = item;
    // an HDA and an HDCA can share an id
    const key = `${contentType}-${id}`;
    let saveTags = tagSaves.get(key);
    if (!saveTags) {
        saveTags = useSerialTagSaves({
            // looked up by id: a list load during the saves replaces the rows
            setTags: (tags) => {
                const row = rows.value.find((entry) => entry.history_content_type === contentType && entry.id === id);
                if (row) {
                    row.tags = tags;
                }
            },
            onFailed: () => load(true),
        }).saveTags;
        tagSaves.set(key, saveTags);
    }
    return saveTags;
}

function onTags(tags: string[], item: HistoryItemSummary) {
    const itemClass =
        item.history_content_type === "dataset" ? "HistoryDatasetAssociation" : "HistoryDatasetCollectionAssociation";
    tagSavesFor(item)(tags, async () => {
        await updateTags(item.id, itemClass, tags);
        return tags;
    });
}

function onQuery(q: string) {
    query.value = q;
    offset.value = 0;
    selectedItemIds.value = [];
    load();
}

function onSort(sortByValue: string, sortDescValue: boolean) {
    offset.value = 0;
    sortBy.value = sortByValue;
    sortDesc.value = sortDescValue;
    selectedItemIds.value = [];
    load(true);
}

async function onPageChange(page: number) {
    offset.value = (page - 1) * limit.value;
    selectedItemIds.value = [];
    await load(true);
}

function onSelectAll() {
    if (allSelected.value) {
        selectedItemIds.value = [];
    } else {
        selectedItemIds.value = rows.value.map((row) => row.id);
    }
}

function onRowSelect(event: { item: HistoryItemSummary; index: number; selected: boolean }) {
    const index = selectedItemIds.value.indexOf(event.item.id);
    if (index > -1) {
        selectedItemIds.value.splice(index, 1);
    } else {
        selectedItemIds.value.push(event.item.id);
    }
}

function onResetColumns() {
    visibleColumns.value = allFields.map((field) => field.key);
}

function onToggleColumn(key: string) {
    const index = visibleColumns.value.indexOf(key);
    if (index > -1) {
        if (visibleColumns.value.length > 1 && key !== "name") {
            visibleColumns.value.splice(index, 1);
        }
    } else {
        visibleColumns.value.push(key);
    }
}

async function onBulkDelete() {
    const totalSelected = selectedItemIds.value.length;

    const confirmed = await confirm(`Are you sure you want to delete ${totalSelected} datasets?`, {
        title: "Delete datasets",
        okText: "Delete datasets",
        okColor: "red",
        okIcon: faTrash,
    });

    if (confirmed) {
        try {
            overlay.value = true;
            bulkDeleteOrRestoreLoading.value = true;

            const totalSelected = selectedItemIds.value.length;
            const tmpSelected = [...selectedItemIds.value];

            for (const id of selectedItemIds.value) {
                await deleteDataset(id);

                tmpSelected.splice(
                    tmpSelected.findIndex((s) => s === id),
                    1,
                );
            }

            Toast.success(`Deleted ${totalSelected} dataset${totalSelected > 1 ? "s" : ""}.`);

            selectedItemIds.value = [];
        } catch (e: any) {
            Toast.error(`Failed to delete some datasets: ${e}`);
        } finally {
            overlay.value = false;
            bulkDeleteOrRestoreLoading.value = false;

            await load(true);
        }
    }
}

function openBulkCopyModal() {
    if (!currentHistoryId.value) {
        Toast.error("No current history found.");
        return;
    }

    showBulkCopyModal.value = true;
}

async function onBulkCopy(targetHistory: HistorySummary) {
    const itemsToCopy = rows.value.filter((item) => selectedItemIds.value.includes(item.id));
    const totalSelected = itemsToCopy.length;

    try {
        overlay.value = true;
        bulkCopyLoading.value = true;

        const { copiedItems, failedItemIds } = await copyHistoryItems(itemsToCopy, targetHistory.id);

        const copiedCount = copiedItems.length;
        const failedCount = failedItemIds.length;

        if (failedCount === 0) {
            Toast.success(`Copied ${copiedCount} item${copiedCount !== 1 ? "s" : ""} to ${targetHistory.name}.`);
            selectedItemIds.value = [];
        } else if (copiedCount > 0) {
            Toast.error(
                `Copied ${copiedCount} of ${totalSelected} item${totalSelected !== 1 ? "s" : ""}. Failed to copy ${failedCount} item${failedCount !== 1 ? "s" : ""}.`,
            );
            selectedItemIds.value = failedItemIds;
        } else {
            // Keep original selection so the user can retry the failed copy.
            Toast.error(`Failed to copy ${totalSelected} item${totalSelected !== 1 ? "s" : ""}.`);
        }
    } catch (e: any) {
        Toast.error(`Failed to copy history items: ${e?.message ?? String(e)}`);
    } finally {
        bulkCopyLoading.value = false;

        await load(true);
    }
}

function selectCheckboxTitle(item: HistoryItemSummary) {
    return `${localize("Select")} ${item.name}`;
}

function getDatasetStatusIcon(item: HistoryItemSummary): RowIcon | undefined {
    if (!isHDA(item)) {
        return undefined;
    }
    if (item.purged) {
        return { icon: faBurn, class: "text-danger", title: "Purged" };
    }
    if (item.deleted) {
        return { icon: faTrash, class: "text-muted", title: "Deleted" };
    }
    if (item.state === "ok") {
        return { icon: faCheckCircle, class: "text-success", title: "Success" };
    }
    const state = item.state && STATES[item.state];
    if (state?.icon) {
        return {
            icon: state.icon,
            class: `text-${state.status}`,
            title: state.displayName,
            spin: state.spin,
        };
    }
    return undefined;
}

onMounted(() => {
    load();
});
</script>

<template>
    <div class="dataset-list-container h-100 d-flex flex-column">
        <BreadcrumbHeading :items="breadcrumbItems" />
        <div class="dataset-list-header collapsible-search-group">
            <DelayedInput
                v-show="searchVisible"
                ref="searchInput"
                class="collapsible-search-field m-2 mb-3"
                placeholder="Search Datasets"
                :model-value="query"
                @change="onQuery" />

            <ListHeader
                list-id="datasets"
                :select-all-disabled="loading || rows.length === 0"
                :all-selected="allSelected"
                :indeterminate-selected="indeterminateSelected"
                :column-options="columnOptions"
                :visible-columns="visibleColumns"
                @select-all="onSelectAll"
                @reset-columns="onResetColumns"
                @toggle-column="onToggleColumn">
                <template v-slot:extra-filter>
                    <SearchToggle
                        v-if="searchCollapsible"
                        outline
                        color="blue"
                        :pressed="searchVisible"
                        :active="searchActive"
                        @toggle="toggleSearch" />
                </template>
            </ListHeader>
        </div>

        <div v-if="loading" class="dataset-list-content">
            <GAlert variant="info" show>
                <LoadingSpan message="Loading datasets" />
            </GAlert>
        </div>
        <div v-else-if="showNotAvailable" class="dataset-list-content">
            <GAlert id="dataset-list-empty" variant="info" show>
                No datasets found. You may upload new datasets using the button above.
            </GAlert>
        </div>
        <div v-else-if="showNotFound" class="dataset-list-content">
            <GAlert id="no-dataset-found" variant="info" show>
                No matching entries found for: <span class="font-weight-bold">{{ query }}</span>
            </GAlert>
        </div>
        <div v-else class="dataset-list-content overflow-auto">
            <GTable
                id="dataset-table"
                striped
                :stacked="isCompact ? 'sm' : false"
                selectable
                show-select-all
                no-sort-reset
                :local-sorting="false"
                :fields="fields"
                :items="rows"
                :sort-by="sortBy"
                :sort-desc="sortDesc"
                :overlay-loading="overlay"
                :selected-items="selectedIndices"
                :select-checkbox-title="selectCheckboxTitle"
                :actions="datasetTableActions"
                :status-icon="getDatasetStatusIcon"
                @sort-changed="onSort"
                @row-select="onRowSelect"
                @select-all="onSelectAll">
                <template v-slot:cell(name)="row">
                    <span>{{ row.item.name }}</span>
                </template>

                <template v-slot:cell(history_id)="row">
                    <SwitchToHistoryLink
                        :history-id="row.item.history_id"
                        :filters="{
                            deleted: row.item.deleted,
                            visible: row.item.visible,
                            hid: String(row.item.hid),
                        }" />
                </template>

                <template v-slot:cell(tags)="row">
                    <StatelessTags
                        :model-value="row.item.tags"
                        :disabled="row.item.deleted"
                        @update:model-value="(tags: string[]) => onTags(tags, row.item)" />
                </template>

                <template v-slot:cell(update_time)="data">
                    <UtcDate :date="data.value" mode="elapsed" />
                </template>
            </GTable>
        </div>

        <div class="d-flex mt-1 align-items-center mt-2">
            <div v-if="selectedItemIds.length > 0" class="d-flex gap-1 w-100 position-absolute">
                <GButton
                    id="dataset-list-footer-bulk-copy-button"
                    tooltip
                    size="small"
                    color="blue"
                    :disabled="bulkCopyLoading || bulkDeleteOrRestoreLoading"
                    :title="bulkCopyLoading ? 'Copying datasets' : 'Copy selected datasets'"
                    @click="openBulkCopyModal">
                    <FontAwesomeIcon :icon="faCopy" />
                    {{ localize("Copy Selected") }} ({{ selectedItemIds.length }})
                </GButton>

                <GButton
                    id="dataset-list-footer-bulk-delete-button"
                    v-g-tooltip.hover
                    size="small"
                    color="blue"
                    :disabled="bulkDeleteOrRestoreLoading || bulkCopyLoading"
                    :title="bulkDeleteOrRestoreLoading ? 'Deleting datasets' : 'Delete selected datasets'"
                    @click="onBulkDelete">
                    <FontAwesomeIcon :icon="faTrash" />
                    {{ localize("Delete Selected") }} ({{ selectedItemIds.length }})
                </GButton>
            </div>

            <GPagination
                class="mx-0 my-auto w-100"
                :model-value="currentPage"
                :total-rows="totalDatasets"
                :per-page="limit"
                align="right"
                size="small"
                first-number
                last-number
                @change="onPageChange" />
        </div>

        <SelectorModal
            v-model:show-modal="showBulkCopyModal"
            :histories="histories"
            hide-deleted
            title="Copy selected datasets to history"
            selection-instruction="Click a history to copy selected datasets"
            @select-history="onBulkCopy" />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// On a phone the list scrolls with the page instead of in a window under the heading and search.
@include compact-viewport {
    .dataset-list-container {
        height: auto !important;

        .dataset-list-content {
            flex: none;
            overflow: visible !important;
        }
    }
}

.dataset-list-container {
    display: flex;
    flex-direction: column;
    height: 100%;
}

.dataset-list-header {
    flex-shrink: 0;
}

.dataset-list-content {
    flex: 1;
    overflow-y: auto;
}

.dataset-list-footer {
    flex-shrink: 0;
    padding: 0.5rem 1rem;
    background-color: #f8f9fa;
    border-top: 1px solid #dee2e6;
}

.gap-1 {
    gap: 0.25rem;
}
</style>
