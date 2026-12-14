<script setup lang="ts">
import { faFolder } from "@fortawesome/free-regular-svg-icons";
import { faEye, faPlus, faSpinner, faTimes, faUpload } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import type { CollectionType } from "@/api/datasetCollections";
import type { CollectionBuilderType } from "@/components/Collections/common/buildCollectionModal";
import { COLLECTION_TYPE_SHORT_LABELS } from "@/components/Collections/common/knownCollectionTypes";
import type { DataOption } from "@/components/Form/Elements/FormData/types";
import localize from "@/utils/localization";
import { capitalizeFirstLetter } from "@/utils/strings";

import { buildersForCollectionTypes, unconstrainedCollectionTypeBuilders } from "./collections";
import type { VariantInterface } from "./variants";

import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownItem from "@/components/BaseComponents/GDropdownItem.vue";

const props = defineProps<{
    variant?: VariantInterface[];
    currentField?: number;
    canBrowse?: boolean;
    loading?: boolean;
    workflowRun?: boolean;
    workflowTab: string;
    compact?: boolean;
    /** Lays the buttons out as one row above the field instead of a column beside it */
    toolbar?: boolean;
    collectionTypes?: string[];
    currentSource?: string;
    isPopulated?: boolean;
    showFieldOptions?: boolean;
    showViewCreateOptions?: boolean;
    extensions?: string[];
    multiple?: boolean;
}>();

const emit = defineEmits<{
    (e: "on-browse"): void;
    (e: "set-current-field", value: number): void;
    (e: "update:workflow-tab", value: string): void;
    (e: "create-collection-type", value: CollectionType): void;
    (e: "uploaded-data", value: DataOption[]): void;
}>();

const createTitle = computed(() => {
    const defaultBuilderType = defaultCollectionBuilderType.value;
    return sourceIsCollection.value
        ? `Create a new ${COLLECTION_TYPE_SHORT_LABELS[defaultBuilderType]}`
        : "Upload dataset(s)";
});

function clickedTab(tab: string) {
    emit("update:workflow-tab", props.workflowTab === tab ? "" : tab);
}

function onUpload() {
    emit("update:workflow-tab", "upload");
}

function createCollectionType(colType: CollectionBuilderType) {
    emit("create-collection-type", colType);
    emit("update:workflow-tab", "create");
}

const sourceIsCollection = computed(() => {
    return props.currentSource === "hdca";
});

const availableCollectionBuilders = computed(() => {
    if (props.collectionTypes && props.collectionTypes.length > 0) {
        return buildersForCollectionTypes(props.collectionTypes);
    } else {
        return unconstrainedCollectionTypeBuilders;
    }
});

const hasSingleAvailableCollectionBuilderType = computed(() => {
    return availableCollectionBuilders.value.length === 1;
});

const showCreateSplit = computed(() => {
    return props.showViewCreateOptions && sourceIsCollection.value && !hasSingleAvailableCollectionBuilderType.value;
});

const showCloseCreator = computed(() => showCreateSplit.value && props.workflowTab === "create");

const defaultCollectionBuilderType = computed<CollectionBuilderType>(() => {
    if (availableCollectionBuilders.value.length > 0) {
        return availableCollectionBuilders.value[0] as CollectionBuilderType;
    } else {
        return "list";
    }
});
</script>

<template>
    <div
        class="form-data-context"
        :class="{
            'form-data-context-column': !props.compact && !props.toolbar,
            'form-data-context-toolbar': props.toolbar,
        }">
        <GButtonGroup
            v-if="props.showFieldOptions && props.variant && props.variant.length > 1"
            class="form-data-context-modes">
            <GButton
                v-for="(v, index) in props.variant"
                :key="index"
                v-g-tooltip.hover.bottom
                :pressed="props.currentField === index"
                :title="localize(v.tooltip)"
                :style="v.icon === faFolder && v.multiple ? 'padding: 2px' : ''"
                @click="emit('set-current-field', index)">
                <span v-if="v.icon === faFolder && v.multiple" class="fa-stack" style="height: unset">
                    <FontAwesomeIcon :icon="faFolder" class="fa-stack-1x" />
                    <FontAwesomeIcon :icon="faFolder" class="fa-stack-1x" style="transform: translate(0.2em, -0.2em)" />
                </span>
                <FontAwesomeIcon v-else :icon="v.icon" />
            </GButton>
            <GButton
                v-if="props.canBrowse && !props.workflowRun"
                v-g-tooltip.hover.bottom
                :title="localize('Browse or Upload Datasets')"
                @click="emit('on-browse')">
                <FontAwesomeIcon v-if="props.loading" :icon="faSpinner" spin />
                <span v-else class="font-weight-bold">...</span>
            </GButton>
        </GButtonGroup>

        <GButtonGroup v-if="props.showViewCreateOptions" class="form-data-context-actions">
            <GButton
                v-if="props.isPopulated"
                v-g-tooltip.bottom.hover
                title="View currently selected"
                :pressed="props.workflowTab === 'view'"
                @click="clickedTab('view')">
                <FontAwesomeIcon :icon="faEye" />
                <span v-if="!props.compact" v-localize class="form-data-context-label">View</span>
            </GButton>
            <!-- three options here - source is a collection that has multiple builders exposed, source is a collection
             that has a single builder exposed, or source is dataset(s). -->
            <GDropdown
                v-if="showCreateSplit"
                v-g-tooltip.bottom.hover
                data-description="upload"
                :title="createTitle"
                split
                text="Create"
                @click="createCollectionType(defaultCollectionBuilderType)">
                <GDropdownItem
                    v-for="colType in availableCollectionBuilders"
                    :key="colType"
                    @click="createCollectionType(colType)">
                    {{ capitalizeFirstLetter(COLLECTION_TYPE_SHORT_LABELS[colType] || "collection") }}
                </GDropdownItem>
            </GDropdown>
            <GButton
                v-else-if="sourceIsCollection"
                v-g-tooltip.bottom.hover
                data-description="upload"
                :title="createTitle"
                :pressed="props.workflowTab === 'create'"
                @click="clickedTab('create')">
                <FontAwesomeIcon :icon="faPlus" />
                <span v-localize class="form-data-context-label">Create</span>
            </GButton>
            <GButton v-else v-g-tooltip.bottom.hover data-description="upload" title="Upload data" @click="onUpload">
                <FontAwesomeIcon :icon="faUpload" />
                <span v-localize class="form-data-context-label">Upload</span>
            </GButton>
        </GButtonGroup>

        <!-- Outside the group: a transparent button joined to the Create toggle would leave its right edge open -->
        <GButton
            v-if="showCloseCreator"
            v-g-tooltip.bottom.hover
            aria-label="Close Collection Creator"
            title="Hide Collection Creator"
            transparent
            @click="emit('update:workflow-tab', '')">
            <FontAwesomeIcon :icon="faTimes" />
        </GButton>
    </div>
</template>

<style scoped lang="scss">
.form-data-context {
    display: flex;
    align-self: flex-start;

    &.form-data-context-column {
        flex-direction: column;

        .form-data-context-modes {
            align-self: flex-start;
        }
    }

    &.form-data-context-toolbar {
        align-self: stretch;
        flex-wrap: wrap;
        align-items: stretch;
        gap: var(--spacing-1);
        // The row's own width decides when the labels collapse
        container-type: inline-size;

        :deep(.g-button),
        :deep(.btn) {
            min-height: var(--spacing-8);
        }

        .form-data-context-modes :deep(.g-button) {
            width: var(--spacing-8);
            padding-inline: 0;
        }

        .form-data-context-actions {
            margin-left: auto;
        }
    }
}

// In a narrow row the buttons keep their icon and title, and the label stays for screen readers
@container (max-width: 30rem) {
    .form-data-context-toolbar .form-data-context-label {
        position: absolute;
        width: 1px;
        height: 1px;
        overflow: hidden;
        clip-path: inset(50%);
        white-space: nowrap;
    }
}
</style>
