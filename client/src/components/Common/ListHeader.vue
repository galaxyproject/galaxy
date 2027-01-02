<script setup lang="ts">
import { faAngleDown, faAngleUp, faBars, faCog, faGripVertical, faUndo } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import { type ListViewMode, useUserStore } from "@/stores/userStore";

import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownGroup from "@/components/BaseComponents/GDropdownGroup.vue";
import GDropdownItem from "@/components/BaseComponents/GDropdownItem.vue";

type SortBy = string;

interface ColumnOption {
    key: string;
    label: string;
}

interface SortOption {
    value: string;
    label: string;
}

/** The order the list's server applies when asked for none. It has no direction to toggle. */
interface DefaultSortOption {
    label: string;
    title: string;
}

interface Props {
    listId: string;
    allSelected?: boolean;
    showSelectAll?: boolean;
    showViewToggle?: boolean;
    showSortOptions?: boolean;
    selectAllDisabled?: boolean;
    indeterminateSelected?: boolean;
    columnOptions?: ColumnOption[];
    visibleColumns?: string[];
    sortOptions?: SortOption[];
    /** Offer the server's own ordering as a sort button, selected initially. */
    defaultSortOption?: DefaultSortOption;
}

const props = withDefaults(defineProps<Props>(), {
    allSelected: false,
    showSelectAll: false,
    showViewToggle: false,
    showSortOptions: false,
    selectAllDisabled: false,
    indeterminateSelected: false,
    columnOptions: () => [],
    visibleColumns: () => [],
    sortOptions: () => [],
});

const emit = defineEmits<{
    (e: "select-all"): void;
    (e: "toggle-column", key: string): void;
    (e: "sort-changed", sortBy: string, sortDesc: boolean): void;
    (e: "sort-default"): void;
    (e: "reset-columns"): void;
}>();

const userStore = useUserStore();

const sortDesc = ref(true);

// Default sort options for backward compatibility
const defaultSortOptions: SortOption[] = [
    { value: "name", label: "Name" },
    { value: "update_time", label: "Update time" },
];

// Use provided sortOptions or fall back to defaults
const effectiveSortOptions = computed(() => (props.sortOptions.length > 0 ? props.sortOptions : defaultSortOptions));

function initialSortBy(): SortBy {
    const options = effectiveSortOptions.value;
    if (options.some((option) => option.value === "update_time")) {
        return "update_time";
    }
    return options[0]?.value ?? "update_time";
}

// Null only while defaultSortOption is selected.
const sortBy = ref<SortBy | null>(props.defaultSortOption ? null : initialSortBy());
const currentListViewMode = computed(() => userStore.currentListViewPreferences[props.listId] || "grid");

const isAColumnNotVisible = computed(() => {
    return props.columnOptions.some((column) => !props.visibleColumns.includes(column.key));
});

function onSort(newSortBy: SortBy) {
    if (sortBy.value === newSortBy) {
        sortDesc.value = !sortDesc.value;
    } else {
        sortBy.value = newSortBy;
        sortDesc.value = true; // Reset to descending when changing sort field
    }
    emit("sort-changed", sortBy.value, sortDesc.value);
}

function onSortDefault() {
    if (sortBy.value === null) {
        return;
    }
    sortBy.value = null;
    sortDesc.value = true;
    emit("sort-default");
}

function onResetColumns() {
    emit("reset-columns");
}

function isColumnVisible(key: string) {
    return props.visibleColumns.includes(key);
}

function onToggleColumn(key: string) {
    emit("toggle-column", key);
}

function onToggleView(newView: ListViewMode) {
    userStore.setListViewPreference(props.listId, newView);
}

defineExpose({
    sortBy,
    sortDesc,
});
</script>

<template>
    <div class="list-header">
        <div class="list-header-select-all">
            <slot name="select-all">
                <GCheckbox
                    v-if="showSelectAll"
                    id="list-header-select-all"
                    class="unselectable"
                    :disabled="selectAllDisabled"
                    :model-value="allSelected"
                    :indeterminate="indeterminateSelected"
                    @update:model-value="emit('select-all')">
                    Select all
                </GCheckbox>
            </slot>
        </div>

        <div class="list-header-filters">
            <div v-if="showSortOptions" role="group" aria-label="Sort by">
                <span class="list-header-label">Sort by:</span>
                <GButtonGroup>
                    <GButton
                        v-if="defaultSortOption"
                        id="sortby-default"
                        tooltip
                        size="small"
                        :title="defaultSortOption.title"
                        :pressed="sortBy === null"
                        color="blue"
                        outline
                        @click="onSortDefault">
                        {{ defaultSortOption.label }}
                    </GButton>
                    <GButton
                        v-for="option in effectiveSortOptions"
                        :id="`sortby-${option.value}`"
                        :key="option.value"
                        tooltip
                        size="small"
                        :title="sortDesc ? `Sort by ${option.label} ascending` : `Sort by ${option.label} descending`"
                        :pressed="sortBy === option.value"
                        color="blue"
                        outline
                        @click="onSort(option.value)">
                        <FontAwesomeIcon v-show="sortBy === option.value" :icon="sortDesc ? faAngleDown : faAngleUp" />
                        {{ option.label }}
                    </GButton>
                </GButtonGroup>
            </div>

            <GDropdown
                v-if="columnOptions.length > 0"
                aria-label="Columns"
                size="sm"
                variant="outline-primary"
                right
                no-caret>
                <template v-slot:button-content>
                    <FontAwesomeIcon :icon="faCog" fixed-width />
                </template>

                <GDropdownGroup aria-label="Show/Hide Columns">
                    <template v-slot:header>
                        Show/Hide Columns
                        <GButton
                            v-if="isAColumnNotVisible"
                            transparent
                            tooltip
                            title="Reset columns to default"
                            @click="onResetColumns">
                            <FontAwesomeIcon :icon="faUndo" fixed-width />
                        </GButton>
                    </template>

                    <GDropdownItem
                        v-for="column in columnOptions"
                        :key="column.key"
                        :checked="isColumnVisible(column.key)"
                        :disabled="column.key === 'name'"
                        @click="column.key !== 'name' && onToggleColumn(column.key)">
                        <!-- The item is the checkbox: a click cancelled on the input itself would leave it showing a stale state -->
                        <GCheckbox
                            aria-hidden="true"
                            class="list-header-column-checkbox"
                            tabindex="-1"
                            :model-value="isColumnVisible(column.key)"
                            :disabled="column.key === 'name'">
                            {{ column.label }}
                        </GCheckbox>
                    </GDropdownItem>
                </GDropdownGroup>
            </GDropdown>

            <slot name="extra-filter" />
        </div>

        <div v-if="showViewToggle" class="list-header-view-toggle" role="group" aria-label="Display">
            <span class="list-header-label">Display:</span>
            <GButtonGroup>
                <GButton
                    id="view-grid"
                    tooltip
                    title="Grid view"
                    size="small"
                    :pressed="currentListViewMode === 'grid'"
                    outline
                    color="blue"
                    @click="onToggleView('grid')">
                    <FontAwesomeIcon :icon="faGripVertical" />
                </GButton>

                <GButton
                    id="view-list"
                    tooltip
                    title="List view"
                    size="small"
                    :pressed="currentListViewMode === 'list'"
                    outline
                    color="blue"
                    @click="onToggleView('list')">
                    <FontAwesomeIcon :icon="faBars" />
                </GButton>
            </GButtonGroup>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

.list-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin: 0.5rem 0;

    // An icon has no line of text to size its button: all the buttons are as tall as the small
    // ones with text.
    :deep(.g-button),
    :deep(.btn) {
        min-height: calc(1.5 * var(--font-size-small) + 2 * var(--spacing-1) + 2px);
    }

    .list-header-filters {
        display: flex;
        gap: 1rem;
        flex-wrap: wrap;
        align-items: center;
    }

    // Too narrow for one row: the controls flow into as few rows as they fit, without their labels.
    @include compact-viewport {
        flex-wrap: wrap;
        justify-content: flex-start;
        gap: 0.5rem;

        .list-header-filters {
            display: contents;
        }

        .list-header-select-all:empty {
            display: none;
        }

        // A checkbox above a list of checkboxes selects them all: its label is for screen readers.
        .list-header-select-all :deep(.g-checkbox-label) {
            position: absolute;
            width: 1px;
            height: 1px;
            margin: -1px;
            overflow: hidden;
            clip-path: inset(50%);
            white-space: nowrap;
        }

        .list-header-label,
        :slotted(.list-header-label) {
            display: none;
        }

        .list-header-view-toggle {
            margin-left: auto;
        }
    }
}

.list-header-column-checkbox {
    pointer-events: none;
}
</style>
