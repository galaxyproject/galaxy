<script setup lang="ts">
import { faChevronDown, faChevronRight, faPlus, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, nextTick, onMounted, ref, watch } from "vue";

import type { TableField } from "@/components/Common/GTable.types";
import { localUploadOptionVisibility } from "@/components/Panels/Upload/shared/uploadOptionVisibility";
import { getUploadSettingsColumnWidth } from "@/components/Panels/Upload/shared/uploadTableOptionsWidth";
import { useBulkUploadOperations } from "@/composables/upload/bulkUploadOperations";
import { useCollectionCreation } from "@/composables/upload/collectionCreation";
import { useUploadAdvancedMode } from "@/composables/upload/uploadAdvancedMode";
import { useUploadDefaults } from "@/composables/upload/uploadDefaults";
import { useUploadItemValidation } from "@/composables/upload/uploadItemValidation";
import { useUploadOptionBindings } from "@/composables/upload/uploadOptionBindings";
import { useUploadReadyState } from "@/composables/upload/uploadReadyState";
import { useUploadTableSorting } from "@/composables/upload/uploadTableSorting";
import { useUploadStaging } from "@/composables/upload/useUploadStaging";
import localize from "@/utils/localization";
import { buildPreparedUpload } from "@/utils/upload";
import { mapToPasteContentUpload } from "@/utils/upload/itemMappers";
import { bytesToString } from "@/utils/utils";

import type { PreparedUpload, UploadMethodComponent, UploadMethodConfig } from "../types";
import type { PasteContentItem } from "../types/uploadItem";

import CollectionCreationConfig from "../CollectionCreationConfig.vue";
import UploadTableBulkDbKeyHeader from "../shared/UploadTableBulkDbKeyHeader.vue";
import UploadTableBulkExtensionHeader from "../shared/UploadTableBulkExtensionHeader.vue";
import UploadTableDbKeyCell from "../shared/UploadTableDbKeyCell.vue";
import UploadTableExtensionCell from "../shared/UploadTableExtensionCell.vue";
import UploadTableNameCell from "../shared/UploadTableNameCell.vue";
import UploadTableOptionsCell from "../shared/UploadTableOptionsCell.vue";
import UploadTableOptionsHeader from "../shared/UploadTableOptionsHeader.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GTable from "@/components/Common/GTable.vue";

interface Props {
    method: UploadMethodConfig;
    /** History ID where uploaded datasets will be added. */
    targetHistoryId: string;
    /** Allow creating dataset collections from pasted datasets. */
    allowCollections?: boolean;
    /** Optional list of allowed formats to constrain selectable extensions. */
    formats?: string[];
    /** When false, restrict to a single pasted dataset. */
    multiple?: boolean;
    /** When true, do not persist staging to the shared store (modal use). */
    transient?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    allowCollections: true,
    formats: undefined,
    multiple: true,
    transient: false,
});

const emit = defineEmits<{
    (e: "ready", ready: boolean): void;
}>();

const { advancedMode } = useUploadAdvancedMode();

const optionVisibility = computed(() => localUploadOptionVisibility(advancedMode.value));

const { effectiveExtensions, listDbKeys, configurationsReady, createItemDefaults } = useUploadDefaults(props.formats);

const tableContainerRef = ref<HTMLElement | null>(null);
const collectionConfigComponent = ref<InstanceType<typeof CollectionCreationConfig> | null>(null);

const { buildCollectionConfig, collectionState, handleCollectionStateChange, resetCollection } =
    useCollectionCreation(collectionConfigComponent);

let nextId = 1;

function createPasteContentItem(id: number, name: string): PasteContentItem {
    return {
        id,
        name,
        content: "",
        ...createItemDefaults(),
    };
}

const pasteItems = ref<PasteContentItem[]>([createPasteContentItem(nextId++, "Pasted Dataset 1")]);
const expandedItemIds = ref<Set<number>>(new Set());
const rowToggleMap = ref<Map<number, () => void>>(new Map());
const { clear: clearStaging } = useUploadStaging<PasteContentItem>(props.method.id, pasteItems, {
    disableStore: props.transient,
});

function contentByteSize(content: string): number {
    return new Blob([content]).size;
}

const { tableSortProps, tableSortEvents } = useUploadTableSorting(pasteItems, {
    size: (item) => contentByteSize(item.content),
});

const isSingleMode = computed(() => props.multiple === false);

const hasItems = computed(() => pasteItems.value.some((item) => item.content.trim().length > 0));

const { isNameValid, restoreOriginalName } = useUploadItemValidation();

const bulk = useBulkUploadOperations(pasteItems, effectiveExtensions);
const { headerOptionProps, headerOptionEvents, getRowOptionProps, getRowOptionEvents } = useUploadOptionBindings(
    bulk,
    optionVisibility,
);

const { isReadyToUpload } = useUploadReadyState(hasItems, collectionState);

watch(isReadyToUpload, (ready) => emit("ready", ready), { immediate: true });

function addPasteItem() {
    const newId = nextId++;
    pasteItems.value.push(createPasteContentItem(newId, `Pasted Dataset ${pasteItems.value.length + 1}`));
    scrollToBottom();
    nextTick(() => expandRow(newId));
}

function scrollToBottom() {
    nextTick(() => {
        if (tableContainerRef.value) {
            const container = tableContainerRef.value;
            container.scrollTop = container.scrollHeight;
        }
    });
}

function removeItem(id: number) {
    if (pasteItems.value.length === 1) {
        // Keep at least one item but clear it
        const firstItem = pasteItems.value[0];
        if (firstItem) {
            firstItem.content = "";
            firstItem.name = "Pasted Dataset 1";
        }
        return;
    }
    pasteItems.value = pasteItems.value.filter((item) => item.id !== id);
    rowToggleMap.value.delete(id);
    const nextExpanded = new Set(expandedItemIds.value);
    nextExpanded.delete(id);
    expandedItemIds.value = nextExpanded;
}

function reset() {
    clearStaging();
    // Reset to single empty item
    const newItemId = nextId++;
    rowToggleMap.value = new Map();
    expandedItemIds.value = new Set();
    pasteItems.value = [createPasteContentItem(newItemId, "Pasted Dataset 1")];
    resetCollection();
}

function getItemSize(content: string) {
    return bytesToString(contentByteSize(content));
}

function getExpandToggleTitle(detailsShowing: boolean): string {
    return detailsShowing ? "Collapse content" : "Expand content";
}

function getExpandAllToggleTitle(allExpanded: boolean): string {
    return allExpanded ? "Collapse all" : "Expand all";
}

const allExpanded = computed(
    () => pasteItems.value.length > 0 && pasteItems.value.every((item) => expandedItemIds.value.has(item.id)),
);

function registerRowToggle(itemId: number, toggleDetails: () => void) {
    rowToggleMap.value.set(itemId, toggleDetails);
    return "";
}

function isExpanded(itemId: number) {
    return expandedItemIds.value.has(itemId);
}

function setExpanded(itemId: number, expanded: boolean) {
    const nextExpanded = new Set(expandedItemIds.value);
    if (expanded) {
        nextExpanded.add(itemId);
    } else {
        nextExpanded.delete(itemId);
    }
    expandedItemIds.value = nextExpanded;
}

function expandRow(itemId: number) {
    if (isExpanded(itemId)) {
        return;
    }
    const toggle = rowToggleMap.value.get(itemId);
    if (!toggle) {
        return;
    }
    setExpanded(itemId, true);
    toggle();
}

function collapseRow(itemId: number) {
    if (!isExpanded(itemId)) {
        return;
    }
    const toggle = rowToggleMap.value.get(itemId);
    if (!toggle) {
        return;
    }
    setExpanded(itemId, false);
    toggle();
}

function toggleRow(item: PasteContentItem, toggleDetails: () => void) {
    const shouldExpand = !isExpanded(item.id);
    setExpanded(item.id, shouldExpand);
    toggleDetails();
}

function toggleAllExpanded() {
    const shouldExpand = !allExpanded.value;
    pasteItems.value.forEach((item) => {
        if (shouldExpand) {
            expandRow(item.id);
        } else {
            collapseRow(item.id);
        }
    });
}

// Table configuration
const tableFields = computed<TableField[]>(() => [
    {
        key: "expand",
        label: "",
        sortable: false,
        width: "40px",
        align: "center",
    },
    {
        key: "name",
        label: "Name",
        sortable: true,
        width: "200px",
        class: "paste-name-cell",
    },
    {
        key: "size",
        label: "Size",
        sortable: true,
        width: "80px",
    },
    {
        key: "preview",
        label: "Content Preview",
        sortable: false,
        width: "120px",
        align: "center",
        class: "preview-column",
    },
    {
        key: "extension",
        label: "Type",
        sortable: false,
        width: "180px",
        align: "center",
    },
    {
        key: "dbKey",
        label: "Reference",
        sortable: false,
        width: "200px",
        align: "center",
        class: "reference-column",
    },
    {
        key: "options",
        label: "Upload Settings",
        sortable: false,
        width: getUploadSettingsColumnWidth(optionVisibility.value),
        align: "center",
    },
    {
        key: "actions",
        label: localize("Actions"),
        hideLabel: true,
        sortable: false,
        width: "50px",
        align: "center",
    },
]);

onMounted(() => {
    nextTick(() => {
        pasteItems.value.forEach((item) => expandRow(item.id));
    });
});

function prepareUpload(): PreparedUpload | null {
    const validItems = pasteItems.value.filter((item) => item.content.trim().length > 0);
    if (validItems.length === 0) {
        return null;
    }

    const uploads = validItems.map((item) => mapToPasteContentUpload(item, props.targetHistoryId));
    return buildPreparedUpload(uploads, buildCollectionConfig(props.targetHistoryId));
}

defineExpose<UploadMethodComponent>({ prepareUpload, reset });
</script>

<template>
    <div class="paste-content-upload">
        <div class="paste-list">
            <div class="paste-list-header mb-2">
                <div class="d-flex justify-content-between align-items-center">
                    <span class="font-weight-bold">{{ pasteItems.length }} dataset(s)</span>
                </div>
            </div>

            <div ref="tableContainerRef" class="paste-table-container">
                <GTable
                    v-bind="tableSortProps"
                    hover
                    compact
                    fixed
                    stripped
                    :items="pasteItems"
                    :fields="tableFields"
                    class="paste-table"
                    v-on="tableSortEvents">
                    <!-- Expand toggle column header -->
                    <template v-slot:head(expand)>
                        <button
                            v-g-tooltip.hover
                            class="btn btn-link btn-sm p-0"
                            :title="getExpandAllToggleTitle(allExpanded)"
                            :aria-label="getExpandAllToggleTitle(allExpanded)"
                            @click="toggleAllExpanded">
                            <FontAwesomeIcon :icon="allExpanded ? faChevronDown : faChevronRight" fixed-width />
                        </button>
                    </template>

                    <!-- Expand toggle column -->
                    <template v-slot:cell(expand)="{ item, index, toggleDetails }">
                        <span class="sr-only">{{ registerRowToggle(item.id, toggleDetails) }}</span>
                        <button
                            v-g-tooltip.hover
                            class="btn btn-link btn-sm p-0"
                            :data-test-id="`paste-content-toggle-${index + 1}`"
                            :title="getExpandToggleTitle(isExpanded(item.id))"
                            :aria-label="getExpandToggleTitle(isExpanded(item.id))"
                            @click="toggleRow(item, toggleDetails)"
                            @keydown.enter.prevent="toggleRow(item, toggleDetails)"
                            @keydown.space.prevent="toggleRow(item, toggleDetails)">
                            <FontAwesomeIcon :icon="isExpanded(item.id) ? faChevronDown : faChevronRight" fixed-width />
                        </button>
                    </template>

                    <!-- Name column -->
                    <template v-slot:cell(name)="{ item, index }">
                        <UploadTableNameCell
                            :data-test-id="`upload-row-${index + 1}-name`"
                            :model-value="item.name"
                            :state="isNameValid(item.name)"
                            tooltip="Dataset name in your history (required)"
                            @update:model-value="item.name = $event"
                            @blur="restoreOriginalName(item, `Pasted Dataset ${index + 1}`)" />
                    </template>

                    <!-- Size column -->
                    <template v-slot:cell(size)="{ item, toggleDetails }">
                        <span
                            class="clickable-cell"
                            role="button"
                            tabindex="0"
                            @click="toggleRow(item, toggleDetails)"
                            @keydown.enter.prevent="toggleRow(item, toggleDetails)"
                            @keydown.space.prevent="toggleRow(item, toggleDetails)">
                            {{ getItemSize(item.content) }}
                        </span>
                    </template>

                    <!-- Preview column -->
                    <template v-slot:cell(preview)="{ item, toggleDetails }">
                        <div
                            class="clickable-cell"
                            role="button"
                            tabindex="0"
                            @click="toggleRow(item, toggleDetails)"
                            @keydown.enter.prevent="toggleRow(item, toggleDetails)"
                            @keydown.space.prevent="toggleRow(item, toggleDetails)">
                            <div v-if="item.content" class="preview-text">
                                <span class="text-muted small font-italic">
                                    {{ item.content }}
                                </span>
                            </div>
                            <span
                                v-else-if="!item.content"
                                v-g-tooltip.hover
                                title="This dataset is empty and will be skipped during upload."
                                class="small font-italic text-danger">
                                No content
                            </span>
                        </div>
                    </template>

                    <!-- Extension column with bulk operations -->
                    <template v-slot:head(extension)>
                        <UploadTableBulkExtensionHeader
                            :model-value="bulk.bulkExtension.value"
                            :extensions="effectiveExtensions"
                            :warning="bulk.bulkExtensionWarning.value"
                            :disabled="!configurationsReady"
                            tooltip="Set file format for all datasets"
                            @update:model-value="bulk.setAllExtensions" />
                    </template>

                    <template v-slot:cell(extension)="{ item, index }">
                        <UploadTableExtensionCell
                            :data-test-id="`upload-row-${index + 1}-extension`"
                            :model-value="item.extension"
                            :extensions="effectiveExtensions"
                            :warning="bulk.getExtensionWarning(item.extension)"
                            :disabled="!configurationsReady"
                            @update:model-value="item.extension = $event" />
                    </template>

                    <!-- DbKey column with bulk operations -->
                    <template v-slot:head(dbKey)>
                        <UploadTableBulkDbKeyHeader
                            :model-value="bulk.bulkDbKey.value"
                            :db-keys="listDbKeys"
                            :disabled="!configurationsReady"
                            tooltip="Set database key for all datasets"
                            @update:model-value="bulk.setAllDbKeys" />
                    </template>

                    <template v-slot:cell(dbKey)="{ item, index }">
                        <UploadTableDbKeyCell
                            :data-test-id="`upload-row-${index + 1}-dbkey`"
                            :model-value="item.dbkey"
                            :db-keys="listDbKeys"
                            :disabled="!configurationsReady"
                            @update:model-value="item.dbkey = $event" />
                    </template>

                    <!-- Options column with bulk checkboxes -->
                    <template v-slot:head(options)>
                        <UploadTableOptionsHeader v-bind="headerOptionProps" v-on="headerOptionEvents" />
                    </template>

                    <template v-slot:cell(options)="{ item, index }">
                        <UploadTableOptionsCell
                            :data-test-id="`upload-row-${index + 1}-options`"
                            v-bind="getRowOptionProps(item)"
                            v-on="getRowOptionEvents(item)" />
                    </template>

                    <!-- Actions column -->
                    <template v-slot:cell(actions)="{ item, index }">
                        <GButton
                            v-g-tooltip.hover
                            class="remove-btn"
                            :data-test-id="`upload-row-${index + 1}-remove`"
                            outline
                            transparent
                            title="Remove dataset from list"
                            @click="removeItem(item.id)">
                            <FontAwesomeIcon :icon="faTrash" />
                        </GButton>
                    </template>

                    <!-- Row details for textarea -->
                    <template v-slot:row-details="{ item, index }">
                        <div class="paste-content-row">
                            <label :for="`paste-content-${item.id}`" class="sr-only">
                                Paste data for {{ item.name }}
                            </label>
                            <textarea
                                :id="`paste-content-${item.id}`"
                                v-model="item.content"
                                :data-test-id="`paste-content-textarea-${index + 1}`"
                                class="form-control paste-textarea"
                                rows="6"
                                placeholder="Paste your data here"
                                @keydown.stop></textarea>
                        </div>
                    </template>
                </GTable>
            </div>

            <!-- Collection Creation Section -->
            <CollectionCreationConfig
                v-if="props.allowCollections !== false"
                ref="collectionConfigComponent"
                :files="pasteItems"
                @update:state="handleCollectionStateChange" />

            <div class="paste-list-actions mt-2">
                <GButton
                    v-if="!isSingleMode"
                    data-test-id="add-another-dataset"
                    color="grey"
                    tooltip
                    tooltip-placement="top"
                    title="Add another dataset to paste content into"
                    @click="addPasteItem">
                    <FontAwesomeIcon :icon="faPlus" class="mr-1" />
                    Add Another Dataset
                </GButton>
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "../shared/upload-table-shared.scss";

.paste-content-upload {
    height: 100%;
    display: flex;
    flex-direction: column;
    overflow: hidden;
}

.paste-list {
    width: 100%;
    height: 100%;
    display: flex;
    flex-direction: column;
    overflow: hidden;
    min-height: 0;
}

.paste-list-header {
    @include upload-list-header;
}

.paste-table-container {
    @include upload-table-container;

    :deep(.paste-table thead) {
        @include upload-table-header;
    }

    :deep(.paste-name-cell) {
        min-width: 200px;
    }

    :deep(.preview-column) {
        max-width: 300px;
        overflow: hidden;
    }

    .clickable-cell {
        cursor: pointer;
        user-select: none;
        display: block;
        width: 100%;
        height: 100%;
        padding: 0.25rem;
        margin: -0.25rem;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;

        .preview-text {
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
        }
    }
}

.paste-content-row {
    padding: 1rem;
    background-color: $gray-100;

    .paste-textarea {
        font-family: monospace;
        font-size: 0.9rem;
        width: 100%;
        border: 1px solid $border-color;
        border-radius: $border-radius-base;

        &:focus {
            border-color: $brand-primary;
            box-shadow: 0 0 0 0.2rem rgba($brand-primary, 0.25);
        }
    }
}

.paste-list-actions {
    @include upload-list-actions;
}
</style>
