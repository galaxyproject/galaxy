<script setup lang="ts">
import { faBroom, faChevronDown, faChevronRight, faStar } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import type { ToolSectionLabel } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";

import { PANEL_LABEL_IDS } from "../panelViews";

import ToolPanelLinks from "./ToolPanelLinks.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const props = withDefaults(
    defineProps<{
        definition: ToolSectionLabel;
        collapsed?: boolean;
    }>(),
    {
        collapsed: undefined,
    },
);

const emit = defineEmits<{
    (e: "toggle", labelId: string): void;
}>();

const favoritesLabelIds = new Set<string>([PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL, PANEL_LABEL_IDS.FAVORITES_LABEL]);
const collapsibleLabelIds = new Set<string>([
    PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL,
    PANEL_LABEL_IDS.FAVORITES_LABEL,
    PANEL_LABEL_IDS.RECENT_TOOLS_LABEL,
]);
const description = computed(() => props.definition.description || undefined);
const isFavoritesDivider = computed(() => favoritesLabelIds.has(props.definition.id));
const isRecentLabel = computed(() => props.definition.id === PANEL_LABEL_IDS.RECENT_TOOLS_LABEL);
const isCollapsible = computed(() => collapsibleLabelIds.has(props.definition.id) && props.collapsed !== undefined);
const isCollapsed = computed(() => props.collapsed ?? false);
const toggleIcon = computed(() => (isCollapsed.value ? faChevronRight : faChevronDown));

const { clearRecentTools } = useUserStore();

function onToggle() {
    emit("toggle", props.definition.id);
}
</script>

<template>
    <div
        v-g-tooltip.topright.hover
        :class="['tool-panel-label', 'unified-panel-divider', { 'tool-panel-label-clickable': isCollapsible }]"
        :data-label-id="definition.id"
        :title="description">
        <span class="tool-panel-label-divider-text unified-panel-divider-text">
            <button
                v-if="isCollapsible"
                type="button"
                class="tool-panel-label-toggle-button"
                :aria-expanded="!isCollapsed ? 'true' : 'false'"
                @click="onToggle">
                <FontAwesomeIcon :icon="toggleIcon" class="tool-panel-label-toggle unified-panel-divider-toggle" />
                <FontAwesomeIcon
                    v-if="isFavoritesDivider"
                    :icon="faStar"
                    class="tool-panel-label-divider-icon unified-panel-divider-icon" />
                {{ definition.text }}
            </button>
            <template v-else>
                <FontAwesomeIcon
                    v-if="isFavoritesDivider"
                    :icon="faStar"
                    class="tool-panel-label-divider-icon unified-panel-divider-icon" />
                {{ definition.text }}
            </template>
            <GButton
                v-if="isRecentLabel"
                class="tool-panel-label-divider-action unified-panel-divider-action"
                size="small"
                color="grey"
                icon-only
                transparent
                title="Clear recent tools"
                data-description="clear-recent-tools"
                @click.stop="clearRecentTools">
                <FontAwesomeIcon :icon="faBroom" />
            </GButton>
            <ToolPanelLinks v-if="definition.links" :links="definition.links" />
        </span>
    </div>
</template>

<style scoped lang="scss">
.tool-panel-label {
    &:deep(.tool-panel-links) {
        display: none;
    }

    &:hover,
    &:focus,
    &:focus-within {
        &:deep(.tool-panel-links) {
            display: inline;
        }
    }
}

.tool-panel-label-clickable {
    position: relative;
    user-select: none;

    // Keeps the actions above the toggle, which covers the whole divider
    .tool-panel-label-divider-action,
    &:deep(.tool-panel-links) {
        position: relative;
        z-index: 1;
    }
}

.tool-panel-label-toggle-button {
    align-items: center;
    background: transparent;
    border: none;
    color: inherit;
    display: inline-flex;
    font: inherit;
    gap: 0.5rem;
    min-height: 24px;
    padding: 0;

    &,
    &:hover,
    &:focus,
    &:not(:disabled):not(.disabled):active {
        background: transparent;
        box-shadow: none;
        color: inherit;
    }

    // The whole divider toggles, not only its text
    &::after {
        content: "";
        inset: 0;
        position: absolute;
    }

    &:focus-visible {
        outline: none;

        &::after {
            outline: 2px solid var(--color-blue-600);
            outline-offset: -2px;
        }
    }
}
</style>
