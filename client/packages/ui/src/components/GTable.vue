<script setup lang="ts" generic="T extends Record<string, any>">
import { faEllipsisV, faSort, faSortDown, faSortUp, faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon, type FontAwesomeIconProps } from "@fortawesome/vue-fontawesome";
import { computed, ref, watch } from "vue";

import { useUid } from "../composables/uid";
import { vGTooltip } from "../directives/vGTooltip";
import type {
    BootstrapSize,
    FieldAlignment,
    RowClickEvent,
    RowIcon,
    RowSelectEvent,
    TableAction,
    TableEmptyState,
    TableField,
    TableItemClassMeta,
} from "./GTable.types";

import GAlert from "./GAlert.vue";
import GCheckbox from "./GCheckbox.vue";
import GDropdown from "./GDropdown.vue";
import GDropdownDivider from "./GDropdownDivider.vue";
import GDropdownItem from "./GDropdownItem.vue";
import GOverlay from "./GOverlay.vue";

interface Props {
    /**
     * Unique identifier for the table
     * @default useUid("g-table-").value
     */
    id?: string;

    /**
     * Table actions displayed above the table
     * @default []
     */
    actions?: TableAction<T>[];

    /**
     * Whether to show borders
     * @default false
     */
    bordered?: boolean;

    /**
     * Whether to place table caption at the top (above the table)
     * @default false
     */
    captionTop?: boolean;

    /**
     * Whether rows are clickable
     * @default false
     */
    clickableRows?: boolean;

    /**
     * Whether to use compact table spacing (BootstrapVue `small`)
     * @default false
     */
    compact?: boolean;

    /**
     * Additional CSS classes for the table container
     * @default ""
     */
    containerClass?: string | string[];

    /**
     * Current page number for pagination (1-based)
     * @default undefined
     */
    currentPage?: number;

    /**
     * Empty state configuration
     * @default { message: "No data available" }
     */
    emptyState?: TableEmptyState;

    /**
     * Table field definitions
     * @default []
     */
    fields?: TableField[];

    /**
     * Filter string to filter items
     * @default ""
     */
    filter?: string;

    /**
     * Array of field keys to exclude from filtering
     * @default undefined
     */
    filterIgnoredFields?: string[];

    /**
     * Array of field keys to include in filtering
     * If specified, only these fields will be searched
     * @default undefined
     */
    filterIncludedFields?: string[];

    /**
     * Whether to use fixed table layout (BootstrapVue `fixed`)
     * @default false
     */
    fixed?: boolean;

    /**
     * Whether to show hover effect on rows
     * @default true
     */
    hover?: boolean;

    /**
     * Header variant style for the table header
     * @default light
     */
    headVariant?: "light" | "dark";

    /**
     * Whether to hide the table header
     * @default false
     */
    hideHeader?: boolean;

    /**
     * Table data items
     * @default []
     */
    items?: T[];

    /**
     * Whether the table is in loading state
     * @default false
     */
    loading?: boolean;

    /**
     * Loading message to display
     * @default "Loading..."
     */
    loadingMessage?: string;

    /**
     * Whether to show load-more loading indicator at bottom (for pagination/scroll)
     * @default false
     */
    loadMoreLoading?: boolean;

    /**
     * Load-more loading message
     * @default "Loading more..."
     */
    loadMoreMessage?: string;

    /**
     * Whether to use local filtering (client-side) or rely on external filtering (server-side)
     * @default true
     */
    localFiltering?: boolean;

    /**
     * Whether to use local sorting (client-side) or rely on external sorting (server-side)
     * @default true
     */
    localSorting?: boolean;

    /**
     * Prevent text selection when clicking on table rows.
     * When true and selectable is true, rows can only be selected via checkbox clicks.
     * When false and selectable is true, rows can be selected by clicking anywhere on the row.
     * @default false
     */
    noSelectOnClick?: boolean;

    /**
     * Whether to show overlay loading (for sorting/filtering operations)
     * @default false
     */
    overlayLoading?: boolean;

    /**
     * Number of items per page for pagination
     * @default undefined
     */
    perPage?: number;

    /**
     * Item field to expose as each row's `data-pk` attribute, enabling row
     * selection by key (e.g. in selenium selectors). When unset, no `data-pk`
     * is rendered.
     * @default ""
     */
    primaryKey?: string;

    /**
     * Shows a row's details when it returns true, instead of the table tracking them by row index.
     * With this set, `toggleDetails` has no effect: expand or collapse a row by changing the state this function checks.
     */
    rowDetailsShown?: (item: T) => boolean;

    /**
     * Whether to show striped rows
     * @default true
     */
    striped?: boolean;

    /**
     * Whether to show selection checkboxes
     * @default false
     */
    selectable?: boolean;

    /**
     * Title for the selection checkboxes (for accessibility and tooltips).
     * A function gets the row item, so each row's checkbox can carry its own name.
     * @default "Select for bulk actions"
     */
    selectCheckboxTitle?: string | ((item: T) => string);

    /**
     * Array of selected item indices
     * @default []
     */
    selectedItems?: number[];

    /**
     * Array of item indices whose selection is partial/mixed. Their row checkbox
     * renders as indeterminate (e.g. a folder with only some children selected).
     * @default []
     */
    indeterminateItems?: number[];

    /**
     * Whether to show the empty state message when no items are available
     * @default false
     */
    showEmpty?: boolean;

    /**
     * Current sort field key; "" for no sorted column. The table follows later changes.
     * @default "update_time"
     */
    sortBy?: string;

    /**
     * Whether sorting in descending order
     * @default false
     */
    sortDesc?: boolean;

    /**
     * Whether to show select all checkbox in header
     * @default false
     */
    showSelectAll?: boolean;

    /**
     * Whether to use responsive stacked layout on small screens
     * @default false
     */
    stacked?: boolean | BootstrapSize;

    /**
     * Row status icon getter - renders icon inline with first data column
     * Return undefined to skip icon for a row
     * @default undefined
     */
    statusIcon?: (item: T, index: number) => RowIcon | undefined;

    /**
     * Whether to use sticky header with optional max height (e.g. "300px")
     * @default false
     */
    stickyHeader?: boolean | string;

    /**
     * Additional CSS classes for the table element
     * @default ""
     */
    tableClass?: string | string[];
}

const props = withDefaults(defineProps<Props>(), {
    id: () => useUid("g-table-").value,
    actions: undefined,
    bordered: false,
    captionTop: false,
    clickableRows: false,
    compact: false,
    containerClass: "",
    currentPage: undefined,
    emptyState: () => ({ message: "No data available" }),
    fields: () => [],
    filter: "",
    filterIgnoredFields: undefined,
    filterIncludedFields: undefined,
    fixed: false,
    hover: true,
    headVariant: "light",
    hideHeader: false,
    items: () => [],
    loading: false,
    loadingMessage: "Loading...",
    loadMoreLoading: false,
    loadMoreMessage: "Loading more...",
    localFiltering: true,
    localSorting: true,
    noSelectOnClick: false,
    overlayLoading: false,
    perPage: undefined,
    primaryKey: "",
    rowDetailsShown: undefined,
    selectable: false,
    selectCheckboxTitle: "Select for bulk actions",
    selectedItems: () => [],
    indeterminateItems: () => [],
    showEmpty: false,
    showSelectAll: false,
    sortBy: "update_time",
    sortDesc: false,
    striped: true,
    stacked: false,
    statusIcon: undefined,
    stickyHeader: false,
    tableClass: "",
});

/**
 * Events emitted by the GTable component
 */
const emit = defineEmits<{
    /**
     * Emitted when items are filtered
     * @event filtered
     */
    (e: "filtered", filteredItems: T[]): void;

    /**
     * Emitted when sort changes
     * @event sort-changed
     */
    (e: "sort-changed", sortBy: string, sortDesc: boolean): void;

    /**
     * Emitted when select all checkbox is toggled
     * @event select-all
     */
    (e: "select-all", selected: boolean): void;

    /**
     * Emitted when a row is selected/deselected
     * @event row-select
     */
    (e: "row-select", event: RowSelectEvent<T>): void;

    /**
     * Emitted when a row is clicked
     * @event row-click
     */
    (e: "row-click", event: RowClickEvent<T>): void;
}>();

const sortBy = ref<string>(props.sortBy);
const sortDesc = ref<boolean>(props.sortDesc);

// a parent that owns the sort (e.g. resets it on navigation) keeps the header in step
watch(
    () => props.sortBy,
    (value) => {
        sortBy.value = value;
    },
);
watch(
    () => props.sortDesc,
    (value) => {
        sortDesc.value = value;
    },
);
const expandedRows = ref<Set<number>>(new Set());

const stackedClass = computed(() => {
    if (!props.stacked) {
        return undefined;
    }
    if (props.stacked === true) {
        return "g-table-stacked";
    }
    return `g-table-stacked-${props.stacked}`;
});

const stickyHeaderMaxHeight = computed(() => {
    if (!props.stickyHeader) {
        return undefined;
    }
    return props.stickyHeader === true ? "300px" : props.stickyHeader;
});

const headerVariantClass = computed(() => {
    return props.headVariant === "dark" ? "g-header-dark" : undefined;
});

const paginatedLocalItems = computed(() => {
    if (!props.currentPage || !props.perPage) {
        return localItems.value;
    }

    const startIndex = (props.currentPage - 1) * props.perPage;
    return localItems.value.slice(startIndex, startIndex + props.perPage);
});

const localItems = computed(() => {
    let items = props.items || [];

    // If local sorting is disabled, return items as-is
    if (!props.localSorting) {
        return items;
    }

    // Apply local filtering if enabled and filter string is provided
    if (props.localFiltering && props.filter && props.filter.trim() !== "") {
        const filterLower = props.filter.toLowerCase().trim();
        items = items.filter((item) => {
            // Search through specified fields based on filterIncludedFields and filterIgnoredFields
            return Object.entries(item).some(([key, value]) => {
                // Skip if field is in ignored list
                if (props.filterIgnoredFields && props.filterIgnoredFields.includes(key)) {
                    return false;
                }

                // Skip if included list is specified and field is not in it
                if (props.filterIncludedFields && !props.filterIncludedFields.includes(key)) {
                    return false;
                }

                // Skip null/undefined values
                if (value == null) {
                    return false;
                }

                return String(value).toLowerCase().includes(filterLower);
            });
        });

        // Emit filtered event with the filtered items
        emit("filtered", items);
    }

    // If no sort field is set, return items as-is
    if (!sortBy.value) {
        return items;
    }

    // Create a shallow copy to avoid mutating the original array
    const sortedItems = [...items];

    // Find the field definition for the current sort key
    const field = props.fields.find((f) => f.key === sortBy.value);

    // Sort the items
    sortedItems.sort((a, b) => {
        let aVal = a[sortBy.value];
        let bVal = b[sortBy.value];

        // Apply formatter if available
        if (field?.formatter) {
            aVal = field.formatter(aVal, sortBy.value, a);
            bVal = field.formatter(bVal, sortBy.value, b);
        }

        // Handle null/undefined values
        if (aVal == null && bVal == null) {
            return 0;
        }
        if (aVal == null) {
            return 1;
        }
        if (bVal == null) {
            return -1;
        }

        // Compare values
        let comparison: number;
        if (typeof aVal === "string" && typeof bVal === "string") {
            comparison = aVal.localeCompare(bVal);
        } else if (typeof aVal === "number" && typeof bVal === "number") {
            comparison = aVal - bVal;
        } else {
            // Convert to strings for comparison
            comparison = String(aVal).localeCompare(String(bVal));
        }

        return sortDesc.value ? -comparison : comparison;
    });

    return sortedItems;
});

const selectAllDisabled = computed(() => {
    return props.selectable && localItems.value.length === 0;
});
const indeterminateSelected = computed(() => {
    return props.selectable && props.selectedItems.length > 0 && props.selectedItems.length < localItems.value.length;
});
const allSelected = computed(() => {
    return props.selectable && localItems.value.length > 0 && props.selectedItems.length === localItems.value.length;
});

/** An action's `title`, `visible` or `disabled` for one row, which may be set per row */
function actionValue<V>(value: V | ((item: T) => V) | undefined, item: T, fallback: V): V {
    return typeof value === "function" ? (value as (item: T) => V)(item) : (value ?? fallback);
}

/** The actions shown in a row's menu, each marking whether a divider goes before it (a new group) */
function rowActions(item: T): { action: TableAction<T>; divided: boolean }[] {
    const visible = (props.actions ?? []).filter((action) => actionValue(action.visible, item, true));
    return visible.map((action, index) => ({
        action,
        divided: index > 0 && action.groupId !== visible[index - 1]!.groupId,
    }));
}

/**
 * Get the global index for a paginated item
 */
function getGlobalIndex(paginatedIndex: number): number {
    if (!props.currentPage || !props.perPage) {
        return paginatedIndex;
    }
    return (props.currentPage - 1) * props.perPage + paginatedIndex;
}

/**
 * Handle column header click for sorting
 */
function onHeaderClick(field: TableField) {
    if (!field.sortable) {
        return;
    }

    if (sortBy.value === field.key) {
        sortDesc.value = !sortDesc.value;
    } else {
        sortBy.value = field.key;
        sortDesc.value = false;
    }

    emit("sort-changed", sortBy.value || "", sortDesc.value);
}

/**
 * Sort from the keyboard. Only keys pressed on the header itself: a control inside a head() slot
 * keeps its own Enter and Space.
 */
function onHeaderKeydown(field: TableField, event: KeyboardEvent) {
    if (event.target !== event.currentTarget) {
        return;
    }
    event.preventDefault();
    onHeaderClick(field);
}

/**
 * Sort state for assistive tech; only sortable columns carry it
 */
function getAriaSort(field: TableField) {
    if (!field.sortable) {
        return undefined;
    }
    if (sortBy.value !== field.key) {
        return "none";
    }
    return sortDesc.value ? "descending" : "ascending";
}

/**
 * Get sort icon for a field
 */
function getSortIcon(field: TableField) {
    if (!field.sortable) {
        return null;
    }

    if (sortBy.value !== field.key) {
        return faSort;
    }

    return sortDesc.value ? faSortDown : faSortUp;
}

/**
 * Handle row click
 */
function onRowClick(item: T, index: number, event: MouseEvent | KeyboardEvent) {
    // Handle row selection on click if selectable and noSelectOnClick is false
    if (props.selectable && !props.noSelectOnClick) {
        onRowSelect(item, index);
    }

    // Emit row-click event if rows are clickable
    if (props.clickableRows) {
        emit("row-click", { item, index, event, toggleDetails: () => toggleRowDetails(index) });
    }
}

function onSelectAll(selected: boolean) {
    emit("select-all", selected);
}

/**
 * Handle row selection toggle
 */
function onRowSelect(item: T, index: number) {
    const isSelected = props.selectedItems.includes(index);
    emit("row-select", { item, index, selected: !isSelected });
}

/**
 * Check if row details are expanded
 */
function isRowExpanded(item: T, index: number) {
    return props.rowDetailsShown ? props.rowDetailsShown(item) : expandedRows.value.has(index);
}

/**
 * Toggle row details expansion
 */
function toggleRowDetails(index: number) {
    if (expandedRows.value.has(index)) {
        expandedRows.value.delete(index);
    } else {
        expandedRows.value.add(index);
    }
    // Trigger reactivity
    expandedRows.value = new Set(expandedRows.value);
}

/**
 * Get cell value with optional formatter
 */
function getCellValue(item: T, field: TableField) {
    const value = item[field.key];

    if (field.formatter) {
        return field.formatter(value, field.key, item);
    }

    return value;
}

/**
 * Get text alignment class for header labels
 */
function getTextAlignmentClass(align?: FieldAlignment) {
    if (!align || align === "left") {
        return "";
    }
    return `text-${align}`;
}

/**
 * Get alignment class for body cells
 */
function getAlignmentClass(align?: FieldAlignment) {
    if (!align || align === "left") {
        return "";
    }
    return `text-${align}`;
}

/**
 * Get row class from item metadata
 */
function getRowClass(item: T) {
    return (item as TableItemClassMeta).class;
}

/**
 * Get cell class from item metadata
 */
function getItemCellClass(item: T, fieldKey: string) {
    return (item as TableItemClassMeta).cellClass?.[fieldKey];
}

/**
 * Check if row is selected
 */
function isRowSelected(index: number) {
    return props.selectedItems.includes(index);
}

function isRowIndeterminate(index: number) {
    return props.indeterminateItems.includes(index);
}

function getSelectCheckboxTitle(item: T) {
    const title = props.selectCheckboxTitle;
    return typeof title === "function" ? title(item) : title;
}

/**
 * Get status icon for a row
 */
function getStatusIcon(item: T, index: number): RowIcon | undefined {
    return props.statusIcon?.(item, index);
}

/**
 * Get icon props for FontAwesomeIcon component
 * Computes icon attributes once per call
 */
function getIconProps(item: T, index: number) {
    const icon = getStatusIcon(item, index);
    if (!icon) {
        return {};
    }
    return {
        icon: icon.icon,
        class: [icon.class],
        title: icon.title,
        spin: icon.spin,
        size: icon.size,
    };
}

/**
 * Helper functions for generating consistent element IDs
 */
const getFieldId = (tableId: string, fieldKey: string) => `g-table-field-${fieldKey}-${tableId}`;
const getRowId = (tableId: string, index: number) => `g-table-row-${index}-${tableId}`;
const getCellId = (tableId: string, fieldKey: string, index: number) => `g-table-cell-${fieldKey}-${index}-${tableId}`;

/**
 * Refresh the table - useful for manual recalculation of computed properties
 */
function refresh() {
    // Force reactivity by re-assigning the expanded rows set
    expandedRows.value = new Set(expandedRows.value);
}

/**
 * Expose refresh method to parent components
 */
defineExpose({
    refresh,
});
</script>

<template>
    <div
        :id="`g-table-container-${props.id}`"
        class="g-table-container"
        :class="containerClass"
        :aria-busy="props.loading ? 'true' : 'false'">
        <!-- Table wrapper -->
        <GOverlay :show="overlayLoading" class="position-relative w-100">
            <div
                :id="`g-table-wrapper-${props.id}`"
                class="position-relative w-100"
                :class="{ 'g-table-sticky-header': props.stickyHeader }">
                <table
                    :id="`g-table-${props.id}`"
                    class="g-table table w-100 mb-0"
                    :class="[
                        { 'table-striped': striped },
                        { 'table-hover': hover },
                        { 'table-bordered': bordered },
                        { 'g-table-compact': compact },
                        { 'g-table-fixed': fixed },
                        { 'caption-top': captionTop },
                        { 'g-table-no-select': props.noSelectOnClick },
                        stackedClass,
                        tableClass,
                    ]">
                    <caption v-if="$slots['table-caption']" :class="{ 'caption-top': captionTop }">
                        <slot name="table-caption" />
                    </caption>

                    <thead v-if="!props.hideHeader">
                        <tr>
                            <th v-if="selectable" class="g-table-select-column" :class="headerVariantClass">
                                <slot name="head-select">
                                    <!-- A native listener, so the stop holds under @vue/compat too, where @click on a
                                         component is a component event; otherwise the click also reaches the row -->
                                    <span class="g-table-select-control" @click.stop>
                                        <GCheckbox
                                            v-if="showSelectAll"
                                            :id="`g-table-select-all-${props.id}`"
                                            v-g-tooltip.hover
                                            :disabled="selectAllDisabled"
                                            :model-value="allSelected"
                                            :indeterminate="indeterminateSelected"
                                            title="Select all for bulk actions"
                                            aria-label="Select all for bulk actions"
                                            @update:model-value="onSelectAll($event)" />
                                    </span>
                                </slot>
                            </th>

                            <!-- Field columns -->
                            <th
                                v-for="field in props.fields"
                                :id="getFieldId(props.id, field.key)"
                                :key="field.key"
                                :class="[
                                    field.headerClass,
                                    headerVariantClass,
                                    { 'g-table-sortable': field.sortable },
                                    { 'g-table-sorted': sortBy === field.key },
                                    { 'hide-on-small': field.hideOnSmall },
                                ]"
                                :style="field.width ? { width: field.width, minWidth: field.width } : undefined"
                                :tabindex="field.sortable ? 0 : undefined"
                                :aria-sort="getAriaSort(field)"
                                @click="onHeaderClick(field)"
                                @keydown.enter="onHeaderKeydown(field, $event)"
                                @keydown.space="onHeaderKeydown(field, $event)">
                                <div class="d-flex align-items-center">
                                    <div class="flex-grow-1" :class="getTextAlignmentClass(field.align)">
                                        <slot :name="`head(${field.key})`" :field="field">
                                            <span :class="{ 'g-table-sr-only': field.hideLabel }">{{
                                                field.label ?? field.key
                                            }}</span>
                                        </slot>
                                    </div>
                                    <FontAwesomeIcon
                                        v-if="field.sortable && getSortIcon(field)"
                                        :icon="getSortIcon(field)!"
                                        :class="{ 'g-table-sort-icon': sortBy !== field.key }"
                                        class="ml-1 flex-shrink-0" />
                                </div>
                            </th>

                            <th v-if="props.actions" class="g-table-actions-column">
                                <slot name="head-actions">Actions</slot>
                            </th>
                        </tr>
                    </thead>

                    <tbody>
                        <tr v-if="props.showEmpty && !props.items.length" class="g-table-empty-row">
                            <td :colspan="(selectable ? 1 : 0) + props.fields.length + (props.actions ? 1 : 0)">
                                <slot name="empty">
                                    <GAlert v-if="!loading" variant="info" show class="w-100 m-0">
                                        {{ props.emptyState?.message ?? "No data available" }}
                                    </GAlert>
                                </slot>
                            </td>
                        </tr>

                        <template
                            v-for="(item, paginatedIndex) in paginatedLocalItems"
                            :key="`tr` + getGlobalIndex(paginatedIndex)">
                            <tr
                                :id="getRowId(props.id, getGlobalIndex(paginatedIndex))"
                                :aria-rowindex="getGlobalIndex(paginatedIndex) + 1"
                                :data-pk="props.primaryKey ? item[props.primaryKey] : undefined"
                                :class="[
                                    {
                                        'g-table-row-clickable': clickableRows || (selectable && !noSelectOnClick),
                                        'g-table-row-selected': isRowSelected(getGlobalIndex(paginatedIndex)),
                                    },
                                    getRowClass(item),
                                ]"
                                @click="onRowClick(item, getGlobalIndex(paginatedIndex), $event)">
                                <!-- Selection checkbox column -->
                                <td v-if="selectable" class="g-table-select-column">
                                    <!-- A native listener, so the stop holds under @vue/compat too, where @click on a
                                         component is a component event; otherwise the click also reaches the row -->
                                    <span class="g-table-select-control" @click.stop>
                                        <GCheckbox
                                            :id="`${getRowId(props.id, getGlobalIndex(paginatedIndex))}-select`"
                                            v-g-tooltip.hover
                                            :model-value="isRowSelected(getGlobalIndex(paginatedIndex))"
                                            :indeterminate="isRowIndeterminate(getGlobalIndex(paginatedIndex))"
                                            :title="getSelectCheckboxTitle(item)"
                                            :aria-label="getSelectCheckboxTitle(item)"
                                            @update:model-value="onRowSelect(item, getGlobalIndex(paginatedIndex))" />
                                    </span>
                                </td>

                                <!-- Data columns -->
                                <td
                                    v-for="(field, fieldIndex) in props.fields"
                                    :id="getCellId(props.id, field.key, getGlobalIndex(paginatedIndex))"
                                    :key="field.key"
                                    :data-label="field.hideLabel ? undefined : (field.label ?? field.key)"
                                    :class="[
                                        field.cellClass,
                                        field.class,
                                        getAlignmentClass(field.align),
                                        getItemCellClass(item, field.key),
                                        { 'hide-on-small': field.hideOnSmall },
                                    ]">
                                    <template
                                        v-if="fieldIndex === 0 && getStatusIcon(item, getGlobalIndex(paginatedIndex))">
                                        <FontAwesomeIcon
                                            v-if="getStatusIcon(item, getGlobalIndex(paginatedIndex))"
                                            v-g-tooltip.hover
                                            v-bind="
                                                getIconProps(
                                                    item,
                                                    getGlobalIndex(paginatedIndex),
                                                ) as FontAwesomeIconProps
                                            "
                                            fixed-width />
                                        {{ " " }}
                                    </template>

                                    <slot
                                        :name="`cell(${field.key})`"
                                        :value="item[field.key]"
                                        :item="item"
                                        :index="getGlobalIndex(paginatedIndex)"
                                        :toggle-details="() => toggleRowDetails(getGlobalIndex(paginatedIndex))">
                                        <span>{{ getCellValue(item, field) }}</span>
                                    </slot>
                                </td>

                                <!-- Actions column -->
                                <td v-if="props.actions" class="g-table-actions-column">
                                    <slot name="actions" :item="item" :index="getGlobalIndex(paginatedIndex)">
                                        <GDropdown
                                            v-g-tooltip.hover
                                            no-caret
                                            right
                                            title="More actions"
                                            variant="link"
                                            size="lg"
                                            toggle-class="text-decoration-none p-0"
                                            @click.stop>
                                            <template v-slot:button-content>
                                                <FontAwesomeIcon :icon="faEllipsisV" fixed-width />
                                            </template>

                                            <template v-for="{ action: ac, divided } in rowActions(item)" :key="ac.id">
                                                <GDropdownDivider v-if="divided" />
                                                <GDropdownItem
                                                    :id="ac.id"
                                                    :disabled="actionValue(ac.disabled, item, false)"
                                                    :size="ac.size || 'sm'"
                                                    :variant="ac.variant || 'link'"
                                                    :to="ac.to"
                                                    :title="actionValue(ac.title, item, '')"
                                                    :href="ac.href"
                                                    :target="ac.externalLink ? '_blank' : undefined"
                                                    @click.stop="
                                                        ac.handler && ac.handler(item, getGlobalIndex(paginatedIndex))
                                                    ">
                                                    <FontAwesomeIcon v-if="ac.icon" :icon="ac.icon" fixed-width />
                                                    {{ ac.label }}
                                                </GDropdownItem>
                                            </template>
                                        </GDropdown>
                                    </slot>
                                </td>
                            </tr>

                            <!-- Row details expansion -->
                            <tr
                                v-if="isRowExpanded(item, getGlobalIndex(paginatedIndex))"
                                :key="`details-${getGlobalIndex(paginatedIndex)}`"
                                class="g-table-details-row">
                                <td :colspan="props.fields.length + (selectable ? 1 : 0) + (props.actions ? 1 : 0)">
                                    <slot
                                        name="row-details"
                                        :item="item"
                                        :index="getGlobalIndex(paginatedIndex)"
                                        :toggle-details="() => toggleRowDetails(getGlobalIndex(paginatedIndex))" />
                                </td>
                            </tr>
                        </template>
                    </tbody>
                </table>

                <!-- Load more loading indicator -->
                <div v-if="loadMoreLoading && localItems.length > 0" class="g-table-load-more py-3 text-center">
                    <span>
                        <FontAwesomeIcon :icon="faSpinner" spin aria-hidden="true" />
                        {{ " " }}
                        <span class="loading-message" data-description="loading message">
                            {{ props.loadMoreMessage }}...
                        </span>
                    </span>
                </div>
            </div>
        </GOverlay>
    </div>
</template>

<style scoped lang="scss">
@use "../styles/visually-hidden" as *;

// Copies of the client's _breakpoints.scss; container queries can't read CSS variables
$breakpoint-sm: 576px;
$breakpoint-md: 768px;
$breakpoint-lg: 992px;
$breakpoint-xl: 1200px;

// Essential custom styles that cannot be replaced with utility classes
.g-table-container {
    container-type: inline-size;
    container-name: g-table;

    .g-table-sticky-header {
        overflow-y: auto;
        max-height: v-bind(stickyHeaderMaxHeight);
    }

    @mixin g-table-stacked-layout {
        display: block;
        overflow-x: visible;

        // What is left of the header are its controls, in a row that wraps: select all, the
        // columns that sort, and the columns marked with `g-table-stacked-header`.
        thead {
            display: block;
            position: sticky;
            top: 0;
            background-color: var(--background-color);
            z-index: 9;

            tr {
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                gap: 0.25rem 0.5rem;
                border: none;

                &:has(th.g-table-select-column, th.g-table-sortable, th.g-table-stacked-header) {
                    padding: 0.5rem 0.75rem;
                    border-bottom: 2px solid var(--color-grey-200);
                }
            }

            th {
                display: none;
                position: static;
                // a flex item with a z-index would cover the menu that a header before it opens
                z-index: auto;
                border: none;

                &.g-table-select-column {
                    display: flex;
                    align-items: center;
                    gap: 0.5rem;
                    width: auto;
                    margin-right: 0.5rem;
                    padding: 0.25rem 0;

                    &::after {
                        content: "Select all";
                        font-weight: 500;
                        color: inherit;
                    }
                }

                &.g-table-sortable,
                &.g-table-stacked-header {
                    display: block;
                    // a column sets its width for the table layout
                    width: auto !important;
                    min-width: 0 !important;
                    padding: 0.25rem 0.5rem;
                    border-radius: 0.25rem;
                    white-space: nowrap;
                }
            }
        }

        tbody,
        tr {
            display: block;
            border: none;
        }

        tr {
            margin-bottom: 1rem;
            border: 1px solid var(--color-grey-200);
            border-radius: 0.25rem;
        }

        td {
            // contains the floated label, also in a cell without a value
            display: flow-root;
            width: 100%;
            text-align: right;
            padding: 0.5rem;
            border-bottom: 1px solid var(--color-grey-200);

            &[data-label]::before {
                content: attr(data-label);
                float: left;
                margin-right: 1rem;
                font-weight: 600;
                text-align: left;
            }
        }

        td.g-table-select-column,
        td.g-table-actions-column {
            display: flex;
            width: 100%;
            justify-content: center;
            text-align: center;

            &::before {
                content: none;
            }
        }
    }

    .g-table {
        &.g-table-fixed {
            table-layout: fixed;
            width: 100%;
        }

        .g-table-sr-only {
            @include visually-hidden;
        }

        thead th {
            position: sticky;
            top: 0;
            background-color: var(--background-color);
            z-index: 10;
            border-bottom: 2px solid var(--color-grey-200);
            font-weight: 600;
            padding: 0.75rem;

            &.g-header-dark {
                background-color: var(--color-blue-600);
                color: var(--background-color);
            }

            &.g-table-sortable {
                cursor: pointer;
                user-select: none;

                &:hover {
                    background-color: var(--color-grey-100);
                }
            }

            &.g-table-sorted {
                background-color: var(--color-grey-100);
            }

            .g-table-sort-icon {
                color: var(--color-grey-200);
            }
        }

        tbody {
            tr {
                &.g-table-row-clickable {
                    cursor: pointer;

                    &:hover {
                        background-color: var(--color-grey-100);
                    }
                }

                box-shadow: inset 0 -1px 0 0 color-mix(in srgb, var(--color-blue-600) 20%, transparent);

                &.g-table-row-selected {
                    background-color: var(--color-grey-100);
                }

                &.g-table-details-row {
                    background-color: var(--color-grey-100);
                }
            }

            td {
                padding: 0.75rem;
                vertical-align: middle;
            }
        }

        &.g-table-compact {
            thead th,
            tbody td {
                padding: 0.3rem;
            }
        }

        .g-table-select-column {
            width: 40px;
            text-align: center;
        }

        .g-table-actions-column {
            width: 60px;
            text-align: center;
        }

        @media (max-width: $breakpoint-sm) {
            .hide-on-small {
                display: none;
            }
        }

        &.g-table-stacked {
            @include g-table-stacked-layout;
        }

        &.g-table-stacked-sm {
            @container g-table (max-width: #{$breakpoint-sm}) {
                @include g-table-stacked-layout;
            }
        }

        &.g-table-stacked-md {
            @container g-table (max-width: #{$breakpoint-md}) {
                @include g-table-stacked-layout;
            }
        }

        &.g-table-stacked-lg {
            @container g-table (max-width: #{$breakpoint-lg}) {
                @include g-table-stacked-layout;
            }
        }

        &.g-table-stacked-xl {
            @container g-table (max-width: #{$breakpoint-xl}) {
                @include g-table-stacked-layout;
            }
        }

        &.caption-top {
            caption {
                caption-side: top;
            }
        }

        &.g-table-no-select {
            tbody tr {
                user-select: none;
            }
        }
    }

    .g-table-load-more {
        border-top: 1px solid var(--color-grey-200);
    }
}
</style>

<style lang="scss">
// Baseline for consumers without Bootstrap (the Tool Shed), scoped to the table's own container
// so it adds no global utilities. Every rule sits in :where() at zero specificity, and only sets
// properties Bootstrap's table, reboot and (!important) utility rules also set, so the client's
// look is unchanged.
:where(.g-table-container) {
    :where(.table) {
        width: 100%;
        margin-bottom: var(--spacing-4);
        border-collapse: collapse;
    }
    // Browsers center <th> by default; Bootstrap's reboot resets it to the row's alignment
    :where(th) {
        text-align: inherit;
    }
    :where(.table th, .table td) {
        padding: var(--spacing-3);
        vertical-align: top;
        border-top: 1px solid var(--color-grey-300);
    }
    :where(.table thead th) {
        vertical-align: bottom;
        border-bottom: 2px solid var(--color-grey-300);
    }
    :where(.table-striped tbody tr:nth-of-type(odd)) {
        background-color: rgba(0, 0, 0, 0.05);
    }
    :where(.table-hover tbody tr:hover) {
        background-color: rgba(0, 0, 0, 0.075);
    }
    :where(.table-bordered, .table-bordered th, .table-bordered td) {
        border: 1px solid var(--color-grey-300);
    }
    :where(caption) {
        padding-top: var(--spacing-3);
        padding-bottom: var(--spacing-3);
        color: var(--color-grey-600);
        text-align: left;
        caption-side: bottom;
    }
    :where(.caption-top) {
        caption-side: top;
    }

    // Utilities last: at equal (zero) specificity they must win over the .table defaults above,
    // e.g. the table's own mb-0 over .table's margin
    :where(.position-relative) {
        position: relative;
    }
    :where(.w-100) {
        width: 100%;
    }
    :where(.m-0) {
        margin: 0;
    }
    :where(.mb-0) {
        margin-bottom: 0;
    }
    :where(.ml-1) {
        margin-left: 0.25rem;
    }
    :where(.py-3) {
        padding-top: 1rem;
        padding-bottom: 1rem;
    }
    :where(.d-flex) {
        display: flex;
    }
    :where(.align-items-center) {
        align-items: center;
    }
    :where(.flex-grow-1) {
        flex-grow: 1;
    }
    :where(.flex-shrink-0) {
        flex-shrink: 0;
    }
    :where(.text-left) {
        text-align: left;
    }
    :where(.text-center) {
        text-align: center;
    }
    :where(.text-right) {
        text-align: right;
    }
}
</style>
