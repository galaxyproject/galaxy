<script setup lang="ts">
import {
    faCopy,
    faEyeSlash,
    faFile,
    faInfoCircle,
    faPen,
    faStop,
    faTrash,
    faTrashRestore,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { ScanEye } from "@lucide/vue";
import axios from "axios";
import { computed, type Ref, ref } from "vue";

import { getAppRoot } from "@/onload/loadConfig";
import { useEntryPointStore } from "@/stores/entryPointStore";
import localize from "@/utils/localization";
import { prependPath } from "@/utils/redirect";

import GButton from "@/components/BaseComponents/GButton.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownItem from "@/components/BaseComponents/GDropdownItem.vue";

const props = defineProps({
    writable: { type: Boolean, default: true },
    isDataset: { type: Boolean, required: true },
    isDeleted: { type: Boolean, default: false },
    isHistoryItem: { type: Boolean, required: true },
    isVisible: { type: Boolean, default: true },
    state: { type: String, default: "" },
    itemUrls: { type: Object, required: true },
    isRunningInteractiveTool: { type: Boolean, default: false },
    interactiveToolId: { type: String, default: "" },
});

const emit = defineEmits<{
    (e: "display"): void;
    (e: "showCollectionInfo"): void;
    (e: "edit"): void;
    (e: "delete", recursive?: boolean): void;
    (e: "undelete"): void;
    (e: "unhide"): void;
}>();

const entryPointStore = useEntryPointStore();
const errorMessage = ref("");
const deleteCollectionMenu: Ref<InstanceType<typeof GDropdown> | null> = ref(null);

// A dataset's name and info can be edited while its job runs; a collection's edits change its datasets' metadata.
const DATASET_EDIT_DISABLED_STATES = ["discarded", "upload"];
const COLLECTION_EDIT_DISABLED_STATES = [...DATASET_EDIT_DISABLED_STATES, "new", "queued", "running", "waiting"];
const editDisabled = computed(() =>
    (props.isDataset ? DATASET_EDIT_DISABLED_STATES : COLLECTION_EDIT_DISABLED_STATES).includes(props.state),
);
const editButtonTitle = computed(() =>
    editDisabled.value ? `This ${props.isDataset ? "dataset" : "collection"} is not yet editable.` : "Edit attributes",
);
const editUrl = computed(() => prependPath(props.itemUrls.edit));
const displayUrl = computed(() => (props.itemUrls.display ? prependPath(props.itemUrls.display) : undefined));

const isCollection = computed(() => !props.isDataset);

const canShowCollectionDetails = computed(() => props.itemUrls.showDetails);

const showCollectionDetailsUrl = computed(() => prependPath(props.itemUrls.showDetails));

function onDelete($event: MouseEvent) {
    if (props.isRunningInteractiveTool) {
        stopInteractiveTool();
    } else if (isCollection.value) {
        deleteCollectionMenu.value?.show();
    } else {
        onDeleteItem();
    }
}

async function stopInteractiveTool() {
    if (!props.interactiveToolId) {
        console.error("No interactive tool ID provided");
        return;
    }

    try {
        const root = getAppRoot();
        const url = `${root}api/entry_points/${props.interactiveToolId}`;
        await axios.delete(url);
        entryPointStore.removeEntryPoint(props.interactiveToolId);
    } catch (error) {
        console.error("Failed to stop interactive tool:", error);
        errorMessage.value = "Failed to stop interactive tool";
    }
}

function onDeleteItem() {
    emit("delete");
}

function onDeleteItemRecursively() {
    const recursive = true;
    emit("delete", recursive);
}

function onDisplay($event: MouseEvent) {
    // Wrap display handler to allow ctrl/meta click to open in new tab
    // instead of triggering display.
    if ($event.ctrlKey || $event.metaKey) {
        window.open(displayUrl.value, "_blank");
    } else {
        emit("display");
    }
}
</script>

<template>
    <span class="align-self-start btn-group align-items-center">
        <!-- Special case for collections -->
        <GButton
            v-if="isCollection && canShowCollectionDetails"
            v-g-tooltip.hover
            class="collection-job-details-btn px-1"
            :title="localize('Show Details')"
            size="small"
            transparent
            :href="showCollectionDetailsUrl"
            @click.prevent.stop="emit('showCollectionInfo')">
            <FontAwesomeIcon :icon="faInfoCircle" />
        </GButton>
        <!-- Common for all content items -->
        <GButton
            v-if="isDataset"
            v-g-tooltip.hover
            :title="localize('View')"
            tabindex="0"
            class="display-btn px-1"
            size="small"
            transparent
            :href="displayUrl"
            @click.prevent.stop="onDisplay($event)">
            <ScanEye non-scaling-stroke :size="16" />
        </GButton>
        <GButton
            v-if="writable && isHistoryItem"
            v-g-tooltip.hover
            :disabled="editDisabled"
            :title="localize(editButtonTitle)"
            tabindex="0"
            class="edit-btn px-1"
            size="small"
            transparent
            :href="editUrl"
            @click.prevent.stop="emit('edit')">
            <FontAwesomeIcon :icon="faPen" />
        </GButton>
        <GButton
            v-if="isRunningInteractiveTool"
            v-g-tooltip.hover
            class="delete-btn px-1"
            :title="localize('Stop this Interactive Tool')"
            size="small"
            transparent
            @click.stop="onDelete($event)">
            <FontAwesomeIcon :icon="faStop" />
        </GButton>
        <GButton
            v-else-if="writable && isHistoryItem && !isDeleted"
            v-g-tooltip.hover
            :tabindex="isDataset ? '0' : '-1'"
            class="delete-btn px-1"
            :title="localize('Delete')"
            size="small"
            transparent
            @click.stop="onDelete($event)">
            <FontAwesomeIcon v-if="isDataset" :icon="faTrash" />
            <GDropdown
                v-else
                ref="deleteCollectionMenu"
                size="sm"
                variant="link"
                no-caret
                toggle-class="p-0 m-0 d-flex align-items-center"
                :aria-label="localize('Delete')">
                <template v-slot:button-content>
                    <FontAwesomeIcon :icon="faTrash" />
                </template>
                <GDropdownItem title="Delete collection only" @click.prevent.stop="onDeleteItem">
                    <FontAwesomeIcon :icon="faFile" />
                    Collection only
                </GDropdownItem>
                <GDropdownItem title="Delete collection and elements" @click.prevent.stop="onDeleteItemRecursively">
                    <FontAwesomeIcon :icon="faCopy" />
                    Collection and elements
                </GDropdownItem>
            </GDropdown>
        </GButton>
        <GButton
            v-if="writable && isHistoryItem && isDeleted"
            v-g-tooltip.hover
            tabindex="0"
            class="undelete-btn px-1"
            :title="localize('Undelete')"
            size="small"
            transparent
            @click.stop="emit('undelete')">
            <FontAwesomeIcon :icon="faTrashRestore" />
        </GButton>
        <GButton
            v-if="writable && isHistoryItem && !isVisible"
            v-g-tooltip.hover
            tabindex="0"
            class="unhide-btn px-1"
            :title="localize('Unhide')"
            size="small"
            transparent
            @click.stop="emit('unhide')">
            <FontAwesomeIcon :icon="faEyeSlash" />
        </GButton>
    </span>
</template>

<style lang="css">
.dropdown-menu .dropdown-item {
    font-weight: normal;
}
</style>
```
