<script setup lang="ts">
import { faCheckSquare, faSquare } from "@fortawesome/free-regular-svg-icons";
import {
    faArrowCircleDown,
    faArrowCircleUp,
    faBurn,
    faCheckCircle,
    faExchangeAlt,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import type { ItemUrls } from "@/components/History/Content/Dataset/index";
import { useUid } from "@/composables/utils/uid";
import { useWindowAwareNavigation } from "@/composables/windowAwareNavigation";
import { useEntryPointStore } from "@/stores/entryPointStore";
import DATASET_STATES from "@/utils/datasetStates";
import localize from "@/utils/localization";
import { clearDrag } from "@/utils/setDrag";

import { getContentItemState, isContentItemPurged, type State, STATES } from "./model/states";
import { useContentItemTagSaves } from "./useContentItemTagSaves";

import CollectionDescription from "./Collection/CollectionDescription.vue";
import ContentExpirationIndicator from "./ContentExpirationIndicator.vue";
import ContentOptions from "./ContentOptions.vue";
import DatasetDetails from "./Dataset/DatasetDetails.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCollapse from "@/components/BaseComponents/GCollapse.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

const router = useRouter();
const route = useRoute();
const { pushToFrameOrPage } = useWindowAwareNavigation();

interface Props {
    id: number;
    item: any;
    name: string;
    expandDataset?: boolean;
    writable?: boolean;
    addHighlightBtn?: boolean;
    highlight?: string;
    isDataset?: boolean;
    isRangeSelectAnchor?: boolean;
    isHistoryItem?: boolean;
    selected?: boolean;
    selectable?: boolean;
    filterable?: boolean;
    isPlaceholder?: boolean;
    isSubItem?: boolean;
    getItemKey?: (item: any) => string;
    selectClickHandler?: (item: any, event: Event) => boolean;
}

const props = withDefaults(defineProps<Props>(), {
    expandDataset: false,
    writable: true,
    addHighlightBtn: false,
    highlight: undefined,
    isDataset: true,
    isRangeSelectAnchor: false,
    isHistoryItem: false,
    selected: false,
    selectable: false,
    filterable: false,
    isPlaceholder: false,
    isSubItem: false,
    getItemKey: (item: any) => {
        return `${item.history_content_type}-${item.id}`;
    },
    selectClickHandler: (item: any, event: Event) => {
        return true;
    },
});

const emit = defineEmits<{
    (e: "update:selected", selected: boolean): void;
    (e: "update:expand-dataset", expand: boolean): void;
    (e: "init-key-selection"): void;
    (e: "delete", item: any, recursive: boolean): void;
    (e: "undelete"): void;
    (e: "unhide"): void;
    (e: "view-collection", item: any, name: string): void;
    (e: "drag-start", evt: DragEvent): void;
    (e: "tag-change", item: any, newTags: Array<string>): void;
    (e: "tag-click", tag: string): void;
    (e: "toggleHighlights", item: any): void;
    (e: "on-key-down", event: KeyboardEvent): void;
}>();

const entryPointStore = useEntryPointStore();

const contentItem = ref<HTMLElement | null>(null);
const subItemsVisible = ref(false);
const onTags = useContentItemTagSaves(
    () => props.item,
    (item) => props.getItemKey(item),
    (item, tags) => emit("tag-change", item, tags),
);
// A drag that starts inside a draggable element moves the element instead of selecting text,
// so the item stops being draggable while the pointer is over its peek.
const pointerOnPeek = ref(false);

const draggable = computed(() => {
    return !(props.item.accessible === false || props.isSubItem || subItemsVisible.value || pointerOnPeek.value);
});

const itemIsRunningInteractiveTool = computed(() => {
    // If our dataset id is in the entrypOintStore it's a running it
    return !isCollection.value && entryPointStore.entryPointsForHda(props.item.id).length > 0;
});

const contentId = computed(() => props.getItemKey(props.item));

const itemLabel = computed(() => `${props.id}: ${props.name}`);

/** What Enter, or a click on the item, does: shown to screen readers as a button of its own */
const activateLabel = computed(() => {
    const action = props.isDataset ? localize("Details of") : localize("View collection");
    return `${action} ${itemLabel.value}`;
});

const stateDescriptionId = useUid("content-item-state-");
const stateDescription = computed(() => {
    const states: string[] = [];
    if (props.isDataset && !props.isPlaceholder) {
        states.push(localize(props.expandDataset ? "Expanded" : "Collapsed"));
    }
    if (props.selected) {
        states.push(localize("Selected"));
    }
    return states.join(", ");
});

const contentCls = computed(() => {
    const status = contentState.value && contentState.value.status;
    if (props.item.accessible === false) {
        return "alert-inaccessible";
    } else if (props.selected) {
        return "alert-info";
    } else if (!status) {
        return `alert-success`;
    } else {
        return `alert-${status}`;
    }
});
const computedClass = computed(() => {
    return {
        "content-item m-1 p-0 rounded btn-transparent-background": true,
        [contentCls.value]: true,
        "being-used": Object.values(itemUrls.value).includes(route.path),
        "range-select-anchor": props.isRangeSelectAnchor,
        "sub-item": props.isSubItem,
    };
});
const contentState = computed(() => {
    return STATES[state.value] && STATES[state.value];
});

const hasTags = computed(() => {
    return tags.value && tags.value.length > 0;
});

const hasStateIcon = computed(() => {
    return contentState.value && contentState.value.icon;
});

const state = computed<State>(() => {
    if (props.isPlaceholder) {
        return "placeholder";
    }
    return getContentItemState(props.item);
});

const dataState = computed(() => {
    if (props.item.accessible === false) {
        return "inaccessible";
    } else if (state.value === "new_populated_state") {
        return "new";
    } else {
        return state.value;
    }
});

const tags = computed(() => {
    return props.item.tags;
});

const tagsDisabled = computed(() => {
    return !props.writable || !props.expandDataset || !props.isHistoryItem;
});

const isCollection = computed(() => {
    return "collection_type" in props.item || props.item.element_type === "dataset_collection";
});

const isPurged = computed(() => isContentItemPurged(props.item));

// Collection elements carry `purged` but not `deleted`, so a purged dataset hides its options on its own;
// a collection whose datasets are all purged keeps them until the collection itself is deleted.
const hideOptions = computed(() => isPurged.value && (!isCollection.value || props.item.deleted));

const purgedTitle = computed(() => {
    return isCollection.value
        ? "All datasets in this collection have been permanently deleted"
        : "This dataset has been permanently deleted";
});

const itemUrls = computed<ItemUrls>(() => {
    const id = props.item.id;
    if (isCollection.value) {
        return {
            edit: `/collection/${id}/edit`,
            showDetails:
                props.item.job_source_id && props.item.job_source_type === "Job"
                    ? `/jobs/${props.item.job_source_id}/view`
                    : null,
        };
    }
    let display = `/datasets/${id}`;
    if (props.item.extension == "tool_markdown") {
        display = `/datasets/${id}/report`;
    } else if (!DATASET_STATES.OK_STATES.includes(state.value)) {
        display = `/datasets/${id}/details`;
    }
    return {
        display: display,
        edit: `/datasets/${id}/edit`,
        showDetails: `/datasets/${id}/details`,
        reportError: `/datasets/${id}/error`,
        rerun: `/tool_runner/rerun?id=${id}`,
        visualize: `/visualizations?dataset_id=${id}`,
    };
});

function onKeyDown(event: KeyboardEvent) {
    // Keys pressed on the item's own controls, or on a converted item inside it, are not for this item
    if (event.target !== event.currentTarget) {
        return;
    }

    if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        onClick();
    } else {
        emit("on-key-down", event);
    }
}

function onClick(e?: Event) {
    const event = e as KeyboardEvent;
    if (event && props.writable && !props.selectClickHandler(props.item, event)) {
        return;
    }
    if (props.isPlaceholder) {
        return;
    }
    if (props.isDataset) {
        emit("update:expand-dataset", !props.expandDataset);
    } else {
        emit("view-collection", props.item, props.name);
    }
}

function onDisplay() {
    const entryPointsForHda = entryPointStore.entryPointsForHda(props.item.id);
    if (entryPointsForHda && entryPointsForHda.length > 0) {
        // there can be more than one entry point, choose the first
        const url = entryPointsForHda[0]?.target;
        window.open(url, "_blank");
        return;
    }
    const inlineUrl = itemUrls.value.display;
    if (!inlineUrl) {
        return;
    }
    const framedUrl = inlineUrl + (inlineUrl.includes("?") ? "&displayOnly=true" : "?displayOnly=true");
    const hidInfo = props.item.hid ? `${props.item.hid}: ` : "";
    pushToFrameOrPage({
        framedUrl,
        inlineUrl,
        title: `${hidInfo} ${props.name}`,
        // Force a re-push (via the __vkey__ trick) only when we'd otherwise
        // navigate to the URL we're already on, so the component re-renders.
        force: route.path === inlineUrl,
    });
}

function onDelete(recursive = false) {
    emit("delete", props.item, recursive);
    emit("update:selected", false);
    emit("init-key-selection");
}

function onUndelete() {
    emit("undelete");
    emit("update:selected", false);
    emit("init-key-selection");
}

function onDragStart(evt: DragEvent) {
    emit("drag-start", evt);
}

function onDragEnd() {
    clearDrag();
}

function onPointerOver(event: PointerEvent) {
    pointerOnPeek.value = event.target instanceof Element && event.target.closest(".dataset-peek") !== null;
}

function onEdit() {
    router.push(itemUrls.value.edit!);
}

function onView() {
    router.push(itemUrls.value.view!);
}

function onShowCollectionInfo() {
    router.push(itemUrls.value.showDetails!);
}

function onTagClick(tag: string) {
    if (props.filterable) {
        emit("tag-click", tag);
    }
}

function onButtonSelect(e: Event) {
    const event = e as KeyboardEvent;
    if (event.shiftKey) {
        onClick(e);
    } else {
        emit("init-key-selection");
    }
    contentItem.value?.focus();
    emit("update:selected", !props.selected);
}

function toggleHighlights() {
    emit("toggleHighlights", props.item);
}

function unexpandedClick(event: Event) {
    if (!props.expandDataset) {
        onClick(event);
    }
}
</script>

<template>
    <!-- A focusable group rather than a button, which could not contain the item's own buttons, links and tags -->
    <div
        :id="contentId"
        ref="contentItem"
        :class="computedClass"
        :data-hid="id"
        :data-state="dataState"
        tabindex="0"
        role="group"
        :aria-label="itemLabel"
        :aria-describedby="stateDescription ? stateDescriptionId : undefined"
        :draggable="draggable"
        @dragstart="onDragStart"
        @pointerover="onPointerOver"
        @pointerleave="pointerOnPeek = false"
        @dragend="onDragEnd"
        @keydown="onKeyDown">
        <span :id="stateDescriptionId" hidden>{{ stateDescription }}</span>
        <!-- Not a tab stop: the item itself is one, and already handles Enter and Space -->
        <button
            v-if="!isPlaceholder"
            type="button"
            class="sr-only"
            tabindex="-1"
            :aria-expanded="isDataset ? String(expandDataset) : undefined"
            :aria-label="activateLabel"
            @click.stop="onClick()" />
        <!-- eslint-disable-next-line vuejs-accessibility/click-events-have-key-events, vuejs-accessibility/no-static-element-interactions -->
        <div class="p-1 cursor-pointer" @click.stop="onClick">
            <div class="d-flex justify-content-between">
                <span class="p-1" data-description="content item header info">
                    <GButton
                        v-if="selectable"
                        icon-only
                        class="selector p-0"
                        :aria-label="`${localize('Select')} ${itemLabel}`"
                        :aria-pressed="String(selected)"
                        @click.stop="onButtonSelect">
                        <FontAwesomeIcon v-if="selected" fixed-width size="lg" :icon="faCheckSquare" />
                        <FontAwesomeIcon v-else fixed-width size="lg" :icon="faSquare" />
                    </GButton>
                    <GButton
                        v-if="highlight == 'input'"
                        v-g-tooltip.hover
                        transparent
                        icon-only
                        class="p-0"
                        title="Input"
                        @click.stop="toggleHighlights">
                        <FontAwesomeIcon class="text-info" :icon="faArrowCircleUp" />
                    </GButton>
                    <GButton
                        v-else-if="highlight == 'active'"
                        v-g-tooltip.hover
                        transparent
                        icon-only
                        class="p-0"
                        title="Inputs/Outputs highlighted for this item"
                        @click.stop="toggleHighlights">
                        <FontAwesomeIcon :icon="faCheckCircle" />
                    </GButton>
                    <GButton
                        v-else-if="highlight == 'output'"
                        v-g-tooltip.hover
                        transparent
                        icon-only
                        class="p-0"
                        title="Output"
                        @click.stop="toggleHighlights">
                        <FontAwesomeIcon class="text-info" :icon="faArrowCircleDown" />
                    </GButton>
                    <span v-if="hasStateIcon" class="state-icon">
                        <FontAwesomeIcon
                            fixed-width
                            :icon="contentState.icon!"
                            :spin="contentState.spin"
                            :title="item.populated_state_message || contentState.text" />
                    </span>
                    <span class="id hid">{{ id }}: </span>
                    <span class="content-title name font-weight-bold">{{ name }}</span>
                </span>
                <span v-if="isPurged" class="content-purged ml-auto align-self-start btn-group p-1">
                    <GBadge variant="secondary" :title="purgedTitle">
                        <FontAwesomeIcon :icon="faBurn" /> Purged
                    </GBadge>
                </span>
                <span class="align-self-start btn-group">
                    <GButton
                        v-if="item.sub_items?.length && !isSubItem"
                        v-g-tooltip.hover
                        title="Show converted items"
                        :aria-expanded="String(subItemsVisible)"
                        :aria-label="`${localize('Show converted items')} (${item.sub_items.length})`"
                        tabindex="0"
                        class="display-btn"
                        size="small"
                        icon-only
                        transparent
                        color="blue"
                        @click.prevent.stop="subItemsVisible = !subItemsVisible">
                        <FontAwesomeIcon :icon="faExchangeAlt" />
                        <span class="indicator">{{ item.sub_items?.length }}</span>
                    </GButton>
                    <ContentOptions
                        v-if="!isPlaceholder && !hideOptions"
                        :writable="writable"
                        :is-dataset="isDataset"
                        :is-deleted="item.deleted"
                        :is-history-item="isHistoryItem"
                        :is-visible="item.visible"
                        :state="state"
                        :item-urls="itemUrls"
                        :is-running-interactive-tool="itemIsRunningInteractiveTool"
                        :interactive-tool-id="
                            itemIsRunningInteractiveTool ? entryPointStore.entryPointsForHda(item.id)[0]?.id : ''
                        "
                        @delete="onDelete"
                        @display="onDisplay"
                        @view="onView"
                        @showCollectionInfo="onShowCollectionInfo"
                        @edit="onEdit"
                        @undelete="onUndelete"
                        @unhide="emit('unhide')" />
                </span>
            </div>
        </div>
        <ContentExpirationIndicator :item="item" class="ml-auto align-self-start btn-group p-1" />
        <!-- eslint-disable-next-line vuejs-accessibility/click-events-have-key-events, vuejs-accessibility/no-static-element-interactions -->
        <span @click.stop="unexpandedClick">
            <CollectionDescription
                v-if="!isDataset"
                class="px-2 pb-2 cursor-pointer"
                :hdca="item"
                :hide-all-purged-count="isPurged" />
            <StatelessTags
                v-if="!tagsDisabled || hasTags"
                class="px-2 pb-2"
                :class="{ 'cursor-pointer': !expandDataset }"
                :model-value="tags"
                :disabled="tagsDisabled"
                :clickable="filterable"
                :use-toggle-link="false"
                @update:model-value="onTags"
                @tag-click="onTagClick" />
        </span>
        <!-- collections are not expandable, so we only need the DatasetDetails component here -->
        <GCollapse v-slot="{ contentActive }" :visible="expandDataset" class="px-2 pb-2">
            <div v-if="item.accessible === false">You are not allowed to access this dataset</div>
            <DatasetDetails
                v-else-if="contentActive && item.id"
                :id="item.id"
                :writable="writable"
                :show-highlight="(isHistoryItem && filterable) || addHighlightBtn"
                :item-urls="itemUrls"
                @edit="onEdit"
                @toggleHighlights="toggleHighlights" />
        </GCollapse>
        <slot name="sub_items" :sub-items-visible="subItemsVisible" />
    </div>
</template>

<style lang="scss" scoped>
@import "bootstrap/scss/_functions.scss";
@import "@/style/scss/theme/blue.scss";

.content-item {
    cursor: default;

    .name {
        word-break: break-all;
    }

    .indicator {
        align-items: center;
        border-radius: 50%;
        color: $brand-primary;
        display: flex;
        justify-content: center;
        height: 1.2rem;
        position: absolute;
        top: -0.3rem;
        width: 1.2rem;
    }

    // improve focus visibility
    &:deep(.btn:focus) {
        box-shadow: 0 0 0 0.2rem transparentize($brand-primary, 0.75);
    }

    &.range-select-anchor {
        box-shadow: 0 0 0 0.2rem transparentize($brand-primary, 0.75);
    }

    &.being-used {
        border-left: 0.25rem solid $brand-primary;
        margin-left: 0rem !important;
    }
}
</style>
