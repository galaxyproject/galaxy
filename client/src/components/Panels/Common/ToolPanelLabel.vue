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
    if (isCollapsible.value) {
        emit("toggle", props.definition.id);
    }
}

function onKeydown(event: KeyboardEvent) {
    if (!isCollapsible.value) {
        return;
    }
    if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        emit("toggle", props.definition.id);
    }
}
</script>

<template>
    <div
        v-g-tooltip.topright.hover
        :class="['tool-panel-label', 'unified-panel-divider', { 'tool-panel-label-clickable': isCollapsible }]"
        :data-label-id="definition.id"
        :tabindex="isCollapsible ? 0 : undefined"
        :title="description"
        :role="isCollapsible ? 'button' : undefined"
        :aria-expanded="isCollapsible ? (!isCollapsed ? 'true' : 'false') : undefined"
        v-on="isCollapsible ? { click: onToggle, keydown: onKeydown } : {}">
        <span class="tool-panel-label-divider-text unified-panel-divider-text">
            <FontAwesomeIcon
                v-if="isCollapsible"
                :icon="toggleIcon"
                class="tool-panel-label-toggle unified-panel-divider-toggle" />
            <FontAwesomeIcon
                v-if="isFavoritesDivider"
                :icon="faStar"
                class="tool-panel-label-divider-icon unified-panel-divider-icon" />
            {{ definition.text }}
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
    cursor: pointer;
    user-select: none;
}
</style>
