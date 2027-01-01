<script setup lang="ts">
import { faCloudUploadAlt, faLaptop, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref, watch } from "vue";

import type { TableField } from "@/components/Common/GTable.types";
import { localUploadOptionVisibility } from "@/components/Panels/Upload/shared/uploadOptionVisibility";
import { getUploadSettingsColumnWidth } from "@/components/Panels/Upload/shared/uploadTableOptionsWidth";
import { useFileDrop } from "@/composables/fileDrop";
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
import { mapToLocalFileUpload } from "@/utils/upload/itemMappers";
import { bytesToString } from "@/utils/utils";

import type { PreparedUpload, UploadMethodComponent, UploadMethodConfig } from "../types";
import type { LocalFileItem } from "../types/uploadItem";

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
    /** Allow creating dataset collections from selected files. */
    allowCollections?: boolean;
    /** Optional list of allowed formats to constrain selectable extensions. */
    formats?: string[];
    /** When false, restrict selection to a single file. */
    multiple?: boolean;
    /** When true, do not persist staging to the shared store (modal use). */
    transient?: boolean;
    /** Files to pre-stage when the component is opened in modal mode. */
    initialFiles?: File[];
}

const props = withDefaults(defineProps<Props>(), {
    allowCollections: true,
    formats: undefined,
    multiple: true,
    transient: false,
    initialFiles: undefined,
});

const emit = defineEmits<{
    (e: "ready", ready: boolean): void;
}>();

const { advancedMode } = useUploadAdvancedMode();

const optionVisibility = computed(() => localUploadOptionVisibility(advancedMode.value));

const { effectiveExtensions, listDbKeys, configurationsReady, createItemDefaults } = useUploadDefaults(props.formats);

const selectedFiles = ref<LocalFileItem[]>([]);
const { clear: clearStaging } = useUploadStaging<LocalFileItem>(props.method.id, selectedFiles, {
    disableStore: props.transient,
});
const { tableSortProps, tableSortEvents } = useUploadTableSorting(selectedFiles);
const uploadFile = ref<HTMLInputElement | null>(null);
const dropZoneElement = ref<HTMLElement | null>(null);
const collectionConfigComponent = ref<InstanceType<typeof CollectionCreationConfig> | null>(null);

const { buildCollectionConfig, collectionState, handleCollectionStateChange, resetCollection } =
    useCollectionCreation(collectionConfigComponent);

const hasFiles = computed(() => selectedFiles.value.length > 0);
const canAddMoreFiles = computed(() => props.multiple !== false || selectedFiles.value.length === 0);
const totalSize = computed(() => {
    const bytes = selectedFiles.value.reduce((sum, item) => sum + item.file.size, 0);
    return bytesToString(bytes);
});

const { isNameValid, restoreOriginalName } = useUploadItemValidation();

const bulk = useBulkUploadOperations(selectedFiles, effectiveExtensions);
const { headerOptionProps, headerOptionEvents, getRowOptionProps, getRowOptionEvents } = useUploadOptionBindings(
    bulk,
    optionVisibility,
);

const { isReadyToUpload } = useUploadReadyState(hasFiles, collectionState);

const showDragOverlay = computed(() => hasFiles.value && isFileOverDropZone.value);

const tableFields = computed<TableField[]>(() => [
    {
        key: "name",
        label: "Name",
        sortable: true,
        width: "200px",
        align: "center",
        class: "file-name-cell",
    },
    {
        key: "size",
        label: "Size",
        sortable: true,
        width: "80px",
        align: "center",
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

watch(isReadyToUpload, (ready) => emit("ready", ready), { immediate: true });

function onDrop(evt: DragEvent) {
    if (evt.dataTransfer?.files) {
        addFiles(evt.dataTransfer.files);
    }
}

const { isFileOverDropZone } = useFileDrop({
    dropZone: dropZoneElement,
    onDrop,
    onDropCancel: () => {},
    solo: false,
    idleTime: 10000,
    ignoreChildrenOnLeave: true,
});

function addFiles(files: FileList | File[] | null) {
    if (!files) {
        return;
    }

    const fileArray = Array.from(files);
    const defaults = createItemDefaults();

    // Enforce single file limit if multiple is false
    const filesToAdd = props.multiple === false ? fileArray.slice(0, 1) : fileArray;

    for (const file of filesToAdd) {
        // If multiple is false, replace existing files
        if (props.multiple === false) {
            selectedFiles.value = [];
        }
        selectedFiles.value.push({
            file,
            name: file.name,
            size: file.size,
            ...defaults,
        });
    }
}

watch(
    () => props.initialFiles,
    (files) => {
        if (!files || files.length === 0) {
            return;
        }

        const existingSignatures = new Set(
            selectedFiles.value.map((item) => `${item.file.name}:${item.file.size}:${item.file.lastModified}`),
        );
        const filesToAdd = files.filter(
            (file) => !existingSignatures.has(`${file.name}:${file.size}:${file.lastModified}`),
        );
        if (filesToAdd.length > 0) {
            addFiles(filesToAdd);
        }
    },
    { immediate: true },
);

function removeFile(item: LocalFileItem) {
    const index = selectedFiles.value.indexOf(item);
    if (index !== -1) {
        selectedFiles.value.splice(index, 1);
    }
}

function addFileFromInput(eventTarget: EventTarget | null) {
    const input = eventTarget as HTMLInputElement | null;
    const files = input?.files;
    if (files) {
        addFiles(files);
    }
    // Reset the input so subsequent selections don't accumulate files
    if (input) {
        input.value = "";
    }
}

function handleBrowse() {
    uploadFile.value?.click();
}

function reset() {
    selectedFiles.value = [];
    resetCollection();
    clearStaging();
}

function prepareUpload(): PreparedUpload | null {
    if (selectedFiles.value.length === 0) {
        return null;
    }

    const uploads = selectedFiles.value.map((item) => mapToLocalFileUpload(item, props.targetHistoryId));
    return buildPreparedUpload(uploads, buildCollectionConfig(props.targetHistoryId));
}

defineExpose<UploadMethodComponent>({ prepareUpload, reset });
</script>

<template>
    <div class="local-file-upload">
        <!-- Drop Zone -->
        <div
            ref="dropZoneElement"
            tabindex="0"
            class="drop-zone"
            data-galaxy-file-drop-target
            :class="{ 'drop-zone-active': isFileOverDropZone, 'has-files': hasFiles }">
            <div v-if="!hasFiles" class="drop-zone-content">
                <FontAwesomeIcon :icon="faCloudUploadAlt" class="drop-zone-icon" />
                <p class="drop-zone-text">Drag files here</p>
                <p class="drop-zone-subtext">or</p>
                <GButton color="blue" @click="handleBrowse">
                    <FontAwesomeIcon :icon="faLaptop" class="mr-1" />
                    Browse Files
                </GButton>
            </div>

            <!-- File Table with Metadata Editing -->
            <div v-else class="file-list">
                <div class="file-list-header">
                    <div class="d-flex justify-content-between align-items-center">
                        <span class="font-weight-bold">{{ selectedFiles.length }} file(s) selected</span>
                        <span class="text-muted">Total: {{ totalSize }}</span>
                    </div>
                </div>

                <div class="file-table-container">
                    <GTable
                        v-bind="tableSortProps"
                        hover
                        striped
                        compact
                        fixed
                        :items="selectedFiles"
                        :fields="tableFields"
                        class="file-table"
                        v-on="tableSortEvents">
                        <template v-slot:cell(name)="{ item, index }">
                            <UploadTableNameCell
                                :data-test-id="`upload-row-${index + 1}-name`"
                                :model-value="item.name"
                                :state="isNameValid(item.name)"
                                tooltip="Dataset name in your history (required)"
                                @update:model-value="item.name = $event"
                                @blur="restoreOriginalName(item, item.file.name)" />
                        </template>

                        <template v-slot:cell(size)="{ item }">
                            {{ bytesToString(item.size) }}
                        </template>

                        <template v-slot:head(extension)>
                            <UploadTableBulkExtensionHeader
                                :model-value="bulk.bulkExtension.value"
                                :extensions="effectiveExtensions"
                                :warning="bulk.bulkExtensionWarning.value"
                                :disabled="!configurationsReady"
                                tooltip="Set file format for all files"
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

                        <template v-slot:head(dbKey)>
                            <UploadTableBulkDbKeyHeader
                                :model-value="bulk.bulkDbKey.value"
                                :db-keys="listDbKeys"
                                :disabled="!configurationsReady"
                                tooltip="Set database key for all files"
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

                        <template v-slot:head(options)>
                            <UploadTableOptionsHeader v-bind="headerOptionProps" v-on="headerOptionEvents" />
                        </template>

                        <template v-slot:cell(options)="{ item, index }">
                            <UploadTableOptionsCell
                                :data-test-id="`upload-row-${index + 1}-options`"
                                v-bind="getRowOptionProps(item)"
                                v-on="getRowOptionEvents(item)" />
                        </template>

                        <template v-slot:cell(actions)="{ item, index }">
                            <GButton
                                v-g-tooltip.hover
                                class="remove-btn"
                                :data-test-id="`upload-row-${index + 1}-remove`"
                                outline
                                transparent
                                title="Remove file from list"
                                @click="removeFile(item)">
                                <FontAwesomeIcon :icon="faTrash" />
                            </GButton>
                        </template>
                    </GTable>
                </div>

                <!-- Collection Creation Section -->
                <CollectionCreationConfig
                    v-if="props.allowCollections !== false"
                    ref="collectionConfigComponent"
                    :files="selectedFiles"
                    @update:state="handleCollectionStateChange" />

                <div class="file-list-actions mt-2">
                    <GButton
                        color="grey"
                        tooltip
                        tooltip-placement="top"
                        :disabled="!canAddMoreFiles"
                        :title="
                            canAddMoreFiles
                                ? 'Browse and add more files to the upload list'
                                : 'Only one file can be selected'
                        "
                        @click="handleBrowse">
                        <FontAwesomeIcon :icon="faLaptop" class="mr-1" />
                        Add More Files
                    </GButton>
                    <GButton
                        outline
                        color="grey"
                        tooltip
                        tooltip-placement="top"
                        title="Remove all files from the upload list"
                        @click="reset">
                        Clear All
                    </GButton>
                </div>
            </div>

            <!-- Drag-over overlay -->
            <div v-show="showDragOverlay" class="drag-overlay">
                <div class="drag-overlay-content">
                    <FontAwesomeIcon :icon="faCloudUploadAlt" class="drag-overlay-icon" />
                    <p class="drag-overlay-text">Drop files to add them to the list</p>
                </div>
            </div>

            <!-- Hidden file input -->
            <label for="local-file-input" class="sr-only">Select files to upload</label>
            <input
                id="local-file-input"
                ref="uploadFile"
                type="file"
                :multiple="props.multiple !== false"
                class="d-none"
                @change="addFileFromInput($event.target)" />
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "../shared/upload-table-shared.scss";

.local-file-upload {
    height: 100%;
    display: flex;
    flex-direction: column;
    overflow: hidden;
}

.drop-zone {
    border: 2px dashed $border-color;
    border-radius: $border-radius-large;
    text-align: center;
    background-color: $gray-100;
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    overflow: hidden;
    min-height: 0;
    position: relative;

    &.drop-zone-active {
        border-color: $brand-primary;
        background-color: lighten($brand-primary, 60%);

        .drop-zone-icon {
            color: $brand-primary;
            transform: scale(1.1);
        }

        .drop-zone-text {
            color: $brand-primary;
        }
    }

    &.has-files {
        padding: 1.5rem;
        align-items: stretch;
    }
}

.drop-zone-content {
    width: 100%;
}

.drop-zone-icon {
    font-size: 4rem;
    color: $border-color;
    margin-bottom: 1rem;
    transition: all 0.3s ease;
}

.drop-zone-text {
    font-size: 1.2rem;
    font-weight: 500;
    color: $text-color;
    margin-bottom: 0.5rem;
}

.drop-zone-subtext {
    font-size: 0.9rem;
    color: $text-muted;
    margin-bottom: 1rem;
}

.file-list {
    width: 100%;
    height: 100%;
    display: flex;
    flex-direction: column;
    text-align: left;
    overflow: hidden;
    min-height: 0;
}

.file-list-header {
    @include upload-list-header;
}

.file-table-container {
    @include upload-table-container;

    :deep(.file-table thead) {
        @include upload-table-header;
    }

    :deep(.file-name-cell) {
        min-width: 200px;
    }
}

.file-list-actions {
    @include upload-list-actions;
}

.drag-overlay {
    position: absolute;
    inset: 0;
    z-index: 101;
    pointer-events: none;
    background-color: rgba($brand-primary, 0.15);
    border: 2px solid $brand-primary;
    border-radius: $border-radius-large;
    display: flex;
    align-items: center;
    justify-content: center;
    opacity: 1;
    transition: opacity 0.2s ease;

    &.v-leave-active {
        transition: opacity 0.1s ease;
    }
}

.drag-overlay-content {
    display: flex;
    flex-direction: column;
    align-items: center;
    text-align: center;
    user-select: none;
}

.drag-overlay-icon {
    font-size: 3rem;
    color: $brand-primary;
    margin-bottom: 0.75rem;
    display: block;
}

.drag-overlay-text {
    font-size: 1.1rem;
    font-weight: 500;
    color: $brand-primary;
    margin: 0;
}
</style>
