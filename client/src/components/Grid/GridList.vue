<script setup lang="ts">
import { faCaretDown, faCaretUp, faShieldAlt } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { useDebounceFn, useEventBus } from "@vueuse/core";
import { BCard } from "bootstrap-vue";
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { useFilterTextValidation } from "@/composables/filterTextValidation";
import { useSerialTagSaves } from "@/composables/serialTagSaves";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import localize from "@/utils/localization";

import type { BatchOperation, FieldEntry, FieldHandler, GridConfig, Operation, RowData } from "./configs/types";
import { useColumnFilters } from "./useColumnFilters";

import LoadingOverlay from "../Common/LoadingOverlay.vue";
import HelpText from "../Help/HelpText.vue";
import SwitchToHistoryLink from "../History/SwitchToHistoryLink.vue";
import GridColumnFilter from "./GridColumnFilter.vue";
import GridColumnFilterChips from "./GridColumnFilterChips.vue";
import GridBoolean from "./GridElements/GridBoolean.vue";
import GridExpand from "./GridElements/GridExpand.vue";
import GridLink from "./GridElements/GridLink.vue";
import GridOperations from "./GridElements/GridOperations.vue";
import GridText from "./GridElements/GridText.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GPagination from "@/components/BaseComponents/GPagination.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import Heading from "@/components/Common/Heading.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import SharingIndicators from "@/components/Indices/SharingIndicators.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";
import UtcDate from "@/components/UtcDate.vue";

const eventBus = useEventBus<string>("grid-router-push");
const router = useRouter();

interface Props {
    // provide a grid configuration
    gridConfig: GridConfig;
    // incoming initial message
    gridMessage?: string;
    // no data message
    noDataMessage?: string;
    // debounce delay
    delay?: number;
    // embedded
    embedded?: boolean;
    // rows per page to be shown
    limit?: number;
    // username for initial search
    usernameSearch?: string;
    // any extra props to be passed to `getData`
    extraProps?: Record<string, unknown>;
}

const props = withDefaults(defineProps<Props>(), {
    delay: 5000,
    embedded: false,
    limit: 25,
    gridMessage: "",
    noDataMessage: "No data available.",
    usernameSearch: "",
    extraProps: undefined,
});

// contains the current grid data provided by the corresponding api endpoint
const gridData = ref();

// one tag save queue per row id, so an older tag list of a row never lands after a newer one
const tagSaves = new Map<unknown, ReturnType<typeof useSerialTagSaves>["saveTags"]>();
// rows without an id have no id to look up, so their queue is keyed by the row object
const rowTagSaves = new WeakMap<RowData, ReturnType<typeof useSerialTagSaves>["saveTags"]>();

// message references
const errorMessage = ref("");
const operationMessage = ref("");
const operationStatus = ref("");

// selection references
const selected = ref(new Set<RowData>());
const selectedAll = computed(() => gridData.value.length === selected.value.size);
const selectedIndeterminate = computed(() => ![0, gridData.value.length].includes(selected.value.size));

// expand references
const expanded = ref(new Set<RowData>());

// page references
const currentPage = ref(1);
const totalRows = ref(0);

// loading indicators
const initDataLoading = ref(true);
const resultsLoading = ref(false);

// check if `initDataLoading` has completed and data rows are available
const isAvailable = computed(() => !initDataLoading.value && totalRows.value > 0);

// sort references
const sortBy = ref(props.gridConfig ? props.gridConfig.sortBy : "");
const sortDesc = ref(props.gridConfig ? props.gridConfig.sortDesc : false);

// filtering refs and handlers
const filterText = ref("");
const showAdvanced = ref(false);
const filterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(filterText, filterMenu, {
    showAdvanced,
});
// The toggle is one of the buttons next to the title. An embedded grid has no title: whoever embeds
// it shows the toggle next to its own.
defineExpose({ searchCollapsible, searchVisible, searchActive, toggleSearch });
const filterClass = props.gridConfig.filtering;
const { rawFilters, invalidFilters, hasInvalidFilters, validatedFilterText } = useFilterTextValidation(
    filterClass,
    filterText,
    false,
);

const {
    hasColumnFilters,
    columnFilterSelection,
    activeColumnFilters,
    reachedColumnFilterLimit,
    onColumnFilter,
    removeColumnFilterOption,
} = useColumnFilters(
    () => props.gridConfig.fields.map((fieldEntry) => ({ ...fieldEntry, title: fieldTitle(fieldEntry) })),
    filterClass,
    filterText,
    rawFilters,
    () => props.gridConfig.maxColumnFilterPicks,
);

// column filters stay reachable when the current filters match nothing
const showTable = computed(
    () => !hasInvalidFilters.value && (isAvailable.value || (hasColumnFilters.value && !!filterText.value)),
);

// hide message helper
const hideMessage = useDebounceFn(() => {
    operationMessage.value = "";
}, props.delay);

/**
 * Manually set filter value, used for tags and `SharingIndicators`
 */
function applyFilter(filter: string, value: string | boolean, quoted = false) {
    const filtering = props.gridConfig?.filtering;
    const quotedValue = quoted ? `'${value}'` : value;
    if (filtering) {
        filterText.value = filtering.setFilterValue(filterText.value, filter, quotedValue.toString()) || "";
    }
}

/**
 * Display initial message parsed through route query
 */
function displayInitialMessage() {
    if (props.gridMessage) {
        operationMessage.value = props.gridMessage;
        operationStatus.value = "success";
    }
}

/**
 * Returns the appropriate text for a field entry
 */
function fieldText(fieldEntry: FieldEntry, rowData: RowData): string {
    if (fieldEntry.converter) {
        return fieldEntry.converter(rowData);
    } else {
        return rowData[fieldEntry.key] as string;
    }
}

/**
 * Returns the appropriate column header title for a field entry
 */
function fieldTitle(fieldEntry: FieldEntry): string | null {
    if (fieldEntry.title) {
        return fieldEntry.title;
    } else if (fieldEntry.title === undefined || fieldEntry.title === "") {
        return fieldEntry.key.charAt(0).toUpperCase() + fieldEntry.key.slice(1).replace(/_/g, " ").toLowerCase();
    } else {
        return null;
    }
}

function isSortable(fieldEntry: FieldEntry): boolean {
    return props.gridConfig.sortKeys.includes(fieldEntry.key);
}

/**
 * A compact viewport shows each row as a card: the primary field is the card's title and the other
 * fields follow it with their column title as a label.
 */
const primaryFieldIndex = computed(() =>
    props.gridConfig.fields.findIndex((fieldEntry) => ["operations", "link", "text"].includes(fieldEntry.type)),
);

function cellLabel(fieldEntry: FieldEntry): string | undefined {
    const hasOwnLabel = ["expand", "button", "operations"].includes(fieldEntry.type);
    return hasOwnLabel ? undefined : (fieldTitle(fieldEntry) ?? undefined);
}

// only the newest `getGridData` request may update the grid
let latestRequest = 0;

/**
 * Request grid data
 */
async function getGridData() {
    const requestId = ++latestRequest;
    resultsLoading.value = true;
    selected.value = new Set();
    if (props.gridConfig) {
        if (hasInvalidFilters.value) {
            // there are invalid filters, so we don't want to search
            initDataLoading.value = false;
            resultsLoading.value = false;
            return;
        }
        try {
            const offset = props.limit * (currentPage.value ? currentPage.value - 1 : 0);
            const [responseData, responseTotal] = await props.gridConfig.getData(
                offset,
                props.limit,
                validatedFilterText(),
                sortBy.value,
                sortDesc.value,
                props.extraProps,
            );
            if (requestId === latestRequest) {
                gridData.value = responseData;
                totalRows.value = responseTotal;
                errorMessage.value = "";
            }
        } catch (e) {
            if (requestId === latestRequest) {
                errorMessage.value = `Failed to obtain grid data: ${e}`;
            }
        } finally {
            if (requestId === latestRequest) {
                initDataLoading.value = false;
                resultsLoading.value = false;
            }
        }
    }
}

/**
 * Execute grid operation and display message if available
 */
async function onBatchOperation(operation: BatchOperation, rowDataArray: Array<RowData>) {
    const response = await operation.handler(rowDataArray);
    if (response) {
        await getGridData();
        operationMessage.value = response.message;
        operationStatus.value = response.status || "success";
    }
}

async function onOperation(operation: Operation, rowData: RowData) {
    const response = await operation.handler(rowData);
    if (response) {
        await getGridData();
        operationMessage.value = response.message;
        operationStatus.value = response.status || "success";
    }
}

/**
 * Handle router push request emitted by grid module
 */
function onRouterPush(route: string, options = {}) {
    // reset expanded rows before navigating
    expanded.value = new Set();
    // @ts-ignore
    nextTick(() => {
        // @ts-ignore
        router.push(route, options);
    });
}

/**
 * User changes sorting
 */
function onSort(sortKey: string) {
    if (sortBy.value !== sortKey) {
        sortBy.value = sortKey;
        sortDesc.value = false;
    } else {
        sortDesc.value = !sortDesc.value;
    }
}

/**
 * Process tag inputs
 */
function onTagInput(data: RowData, tags: Array<string>, tagsHandler?: FieldHandler) {
    if (tagsHandler) {
        tagSavesFor(data)(tags, async () => {
            await tagsHandler({ ...data, tags: tags });
            return tags;
        });
    }
}

function tagSavesFor(data: RowData) {
    const id = data.id;
    let saveTags = id === undefined ? rowTagSaves.get(data) : tagSaves.get(id);
    if (!saveTags) {
        saveTags = useSerialTagSaves({
            // looked up by id: a grid load during the saves replaces the row objects
            setTags: (tags) => {
                const rows: RowData[] = id === undefined ? [] : (gridData.value ?? []);
                const row = rows.find((entry) => entry.id === id) ?? data;
                row.tags = tags;
            },
            onFailed: () => getGridData(),
        }).saveTags;
        if (id === undefined) {
            rowTagSaves.set(data, saveTags);
        } else {
            tagSaves.set(id, saveTags);
        }
    }
    return saveTags;
}

function onFilter(filter?: string) {
    if (filter) {
        applyFilter(filter, true);
    }
}

// Select multiple rows
function onSelect(rowData: RowData) {
    if (selected.value.has(rowData)) {
        selected.value.delete(rowData);
    } else {
        selected.value.add(rowData);
    }
    selected.value = new Set(selected.value);
}

function onSelectAll(current: boolean): void {
    if (current) {
        selected.value = new Set(gridData.value);
    } else {
        selected.value = new Set();
    }
}

/**
 * Show details for a row
 */
function showDetails(rowData: RowData, show: boolean) {
    if (show) {
        expanded.value.add(rowData);
    } else {
        expanded.value.delete(rowData);
    }
    expanded.value = new Set(expanded.value);
}

/**
 * Initialize grid data
 */
onMounted(() => {
    if (props.usernameSearch) {
        filterText.value = filterClass?.setFilterValue(filterText.value, "user", `'${props.usernameSearch}'`) || "";
    }
    getGridData();
    eventBus.on(onRouterPush);
    displayInitialMessage();
});

onUnmounted(() => {
    eventBus.off(onRouterPush);
});

/**
 * Load current page
 */
watch([currentPage, filterText, sortDesc, sortBy], () => getGridData());

/**
 * Operation message timeout handler
 */
watch(operationMessage, () => {
    hideMessage();
});
</script>

<template>
    <div :id="gridConfig.id" class="d-flex flex-column overflow-auto p-1">
        <GAlert v-if="!!errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>
        <GAlert v-if="!!operationMessage" :variant="operationStatus" fade show>{{ operationMessage }}</GAlert>
        <div v-if="!embedded || filterClass" class="grid-header d-flex justify-content-between pt-1 pb-2 flex-column">
            <div v-if="!embedded" class="d-flex">
                <Heading h1 separator inline size="lg" class="flex-grow-1 m-0" data-description="grid title">
                    <span v-localize>{{ gridConfig.title }}</span>
                </Heading>
                <div class="grid-header-actions d-flex justify-content-between">
                    <SearchToggle
                        v-if="filterClass && searchCollapsible"
                        class="m-1"
                        outline
                        color="blue"
                        :pressed="searchVisible"
                        :active="searchActive"
                        @toggle="toggleSearch" />
                    <GButton
                        v-for="(action, actionIndex) in gridConfig.actions"
                        :key="actionIndex"
                        class="m-1"
                        size="small"
                        color="blue"
                        outline
                        :data-description="`grid action ${action.title.toLowerCase()}`"
                        @click="action.handler()">
                        <FontAwesomeIcon v-if="action.icon" :icon="action.icon" class="mr-1" />
                        <span v-localize>{{ action.title }}</span>
                    </GButton>
                </div>
            </div>
            <FilterMenu
                v-if="filterClass"
                v-show="searchVisible"
                ref="filterMenu"
                v-model:filter-text="filterText"
                v-model:show-advanced="showAdvanced"
                :class="{ 'py-2': !embedded }"
                :name="gridConfig.plural"
                :placeholder="`search ${gridConfig.plural.toLowerCase()}`"
                :filter-class="filterClass"
                :loading="initDataLoading || resultsLoading"
                view="compact" />
            <GridColumnFilterChips :chips="activeColumnFilters" @remove="removeColumnFilterOption" />
        </div>
        <div v-if="initDataLoading" class="position-relative h-100" data-description="grid initial loading">
            <LoadingOverlay />
        </div>
        <span v-if="!initDataLoading && (!isAvailable || hasInvalidFilters)">
            <GAlert v-if="!hasInvalidFilters" variant="info" show>
                <span v-if="filterText">
                    <span v-localize>Nothing found with:</span>
                    <b>{{ filterText }}</b>
                </span>
                <span v-else v-localize>{{ noDataMessage }}</span>
            </GAlert>
            <GAlert v-else-if="invalidFilters" variant="danger" show>
                <Heading h4 inline size="sm" class="flex-grow-1 mb-2">Invalid filters in query:</Heading>
                <ul>
                    <li v-for="[invalidKey, value] in Object.entries(invalidFilters)" :key="invalidKey">
                        <b>{{ invalidKey }}</b
                        >: {{ value }}
                    </li>
                </ul>
                <a href="javascript:void(0)" class="ui-link" @click="filterText = validatedFilterText()">
                    Remove invalid filters from query
                </a>
                or
                <a
                    v-g-tooltip.hover
                    title="Note that this might produce inaccurate results"
                    href="javascript:void(0)"
                    class="ui-link"
                    @click="filterText = `'${filterText}'`">
                    Match the exact query provided
                </a>
            </GAlert>
        </span>
        <template v-if="!initDataLoading && showTable">
            <div class="position-relative">
                <LoadingOverlay v-if="resultsLoading" />
                <table class="grid-table">
                    <thead>
                        <th v-if="!!gridConfig.batch">
                            <GCheckbox
                                class="m-2"
                                :aria-label="localize('Select all for bulk actions')"
                                :model-value="selectedAll"
                                :indeterminate="selectedIndeterminate"
                                @update:model-value="onSelectAll" />
                        </th>
                        <th
                            v-for="(fieldEntry, fieldIndex) in gridConfig.fields"
                            :key="fieldIndex"
                            class="text-nowrap px-2"
                            :class="{ 'grid-header-label': !isSortable(fieldEntry) && !fieldEntry.filter }"
                            :data-description="`grid header ${fieldIndex}`">
                            <span v-if="isSortable(fieldEntry)">
                                <GButton
                                    transparent
                                    color="blue"
                                    class="text-nowrap font-weight-bold p-0"
                                    :data-description="`grid sort key ${fieldEntry.key}`"
                                    @click="onSort(fieldEntry.key)">
                                    <span>{{ fieldTitle(fieldEntry) }}</span>
                                    <span v-if="sortBy === fieldEntry.key">
                                        <FontAwesomeIcon
                                            v-if="sortDesc"
                                            :icon="faCaretDown"
                                            data-description="grid sort desc" />
                                        <FontAwesomeIcon v-else :icon="faCaretUp" data-description="grid sort asc" />
                                    </span>
                                </GButton>
                            </span>
                            <span v-else-if="fieldTitle(fieldEntry)">{{ fieldTitle(fieldEntry) }}</span>
                            <GridColumnFilter
                                v-if="fieldEntry.filter"
                                :filter="fieldEntry.filter"
                                :title="fieldTitle(fieldEntry) ?? fieldEntry.key"
                                :selected="columnFilterSelection(fieldEntry.filter)"
                                :reached-limit="reachedColumnFilterLimit"
                                @update:selected="onColumnFilter(fieldEntry.filter, $event)" />
                        </th>
                    </thead>
                    <tbody v-for="(rowData, rowIndex) in gridData" :key="rowIndex" data-description="grid item">
                        <tr :class="{ 'grid-dark-row': rowIndex % 2 }">
                            <td v-if="!!gridConfig.batch">
                                <GCheckbox
                                    :model-value="selected.has(rowData)"
                                    class="m-2 cursor-pointer"
                                    :aria-label="localize('Select for bulk actions')"
                                    data-description="grid selected"
                                    @update:model-value="onSelect(rowData)" />
                            </td>
                            <td
                                v-for="(fieldEntry, fieldIndex) in gridConfig.fields"
                                :key="fieldIndex"
                                class="px-2 py-3"
                                :class="[
                                    `grid-cell-${fieldEntry.type}`,
                                    { 'grid-cell-primary': fieldIndex === primaryFieldIndex },
                                ]"
                                :data-label="fieldIndex === primaryFieldIndex ? undefined : cellLabel(fieldEntry)"
                                :style="{ width: `${fieldEntry.width}%` }">
                                <div
                                    v-if="!fieldEntry.condition || fieldEntry.condition(rowData)"
                                    :data-description="`grid cell ${rowIndex}-${fieldIndex}`">
                                    <GridOperations
                                        v-if="fieldEntry.type == 'operations' && fieldEntry.operations"
                                        :operations="fieldEntry.operations"
                                        :row-data="rowData"
                                        :title="rowData[fieldEntry.key]"
                                        @execute="onOperation($event, rowData)" />
                                    <GridExpand
                                        v-else-if="fieldEntry.type == 'expand'"
                                        :details-showing="expanded.has(rowData)"
                                        @show-details="(s: boolean) => showDetails(rowData, s)" />
                                    <GridBoolean
                                        v-else-if="fieldEntry.type == 'boolean'"
                                        :value="rowData[fieldEntry.key]" />
                                    <GridText
                                        v-else-if="fieldEntry.type == 'text'"
                                        :text="fieldText(fieldEntry, rowData)" />
                                    <GridLink
                                        v-else-if="fieldEntry.type == 'link'"
                                        :text="fieldText(fieldEntry, rowData)"
                                        @click="fieldEntry.handler && fieldEntry.handler(rowData)" />
                                    <GButton
                                        v-else-if="fieldEntry.type == 'button'"
                                        color="blue"
                                        @click="fieldEntry.handler && fieldEntry.handler(rowData)">
                                        <FontAwesomeIcon v-if="fieldEntry.icon" :icon="fieldEntry.icon" />
                                        <span v-if="fieldText(fieldEntry, rowData)" v-localize>{{
                                            fieldText(fieldEntry, rowData)
                                        }}</span>
                                    </GButton>
                                    <template v-else-if="fieldEntry.type == 'history'">
                                        <span v-if="!rowData[fieldEntry.key]" v-localize> No history found </span>
                                        <SwitchToHistoryLink v-else :history-id="rowData[fieldEntry.key]" />
                                    </template>
                                    <HelpText
                                        v-else-if="fieldEntry.type == 'helptext' && fieldEntry.converter"
                                        :uri="fieldEntry.converter(rowData)"
                                        :text="rowData[fieldEntry.key]" />
                                    <SharingIndicators
                                        v-else-if="fieldEntry.type == 'sharing'"
                                        :object="rowData"
                                        @filter="onFilter($event)" />
                                    <UtcDate
                                        v-else-if="fieldEntry.type == 'date'"
                                        :date="rowData[fieldEntry.key]"
                                        mode="elapsed" />
                                    <StatelessTags
                                        v-else-if="fieldEntry.type == 'tags'"
                                        clickable
                                        :model-value="rowData[fieldEntry.key]"
                                        :disabled="fieldEntry.disabled"
                                        @update:model-value="onTagInput(rowData, $event, fieldEntry.handler)"
                                        @tag-click="applyFilter('tag', $event, true)" />
                                    <span v-else v-localize> Not available. </span>
                                </div>
                                <FontAwesomeIcon v-else :icon="faShieldAlt" />
                            </td>
                        </tr>
                        <tr v-if="expanded.has(rowData)" class="grid-expanded-row" data-description="grid expanded row">
                            <td :colspan="gridConfig.fields.length + 2">
                                <BCard class="p-2">
                                    <slot name="expanded" :row-data="rowData" />
                                </BCard>
                            </td>
                        </tr>
                    </tbody>
                </table>
            </div>
        </template>
        <div class="flex-grow-1 h-100" />
        <div class="grid-footer pb-1">
            <div v-if="isAvailable" class="d-flex justify-content-between pt-3">
                <div class="d-flex">
                    <div v-for="(batchOperation, batchIndex) in gridConfig.batch" :key="batchIndex">
                        <GButton
                            v-if="
                                selected.size > 0 &&
                                (!batchOperation.condition || batchOperation.condition(Array.from(selected)))
                            "
                            class="grid-batch-operation mr-2"
                            size="small"
                            color="blue"
                            :data-description="`grid batch ${batchOperation.title.toLowerCase()}`"
                            @click="onBatchOperation(batchOperation, Array.from(selected))">
                            <FontAwesomeIcon :icon="batchOperation.icon" class="mr-1" />
                            <span v-localize>{{ batchOperation.title }} ({{ selected.size }})</span>
                        </GButton>
                    </div>
                </div>
                <GPagination
                    v-model="currentPage"
                    :total-rows="totalRows"
                    :per-page="limit"
                    size="small"
                    data-description="grid pager" />
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.grid-footer {
    @extend .grid-sticky;
    bottom: -0.25rem;
}
.grid-header {
    @extend .grid-sticky;
    top: -0.25rem;
}
.grid-sticky {
    left: 0;
    z-index: 2;
    background: $white;
    opacity: 0.95;
    position: sticky;
}
.grid-dark-row {
    background: $gray-200;
}

// A phone has no room for the columns next to each other: each row becomes a card, with the
// primary field as its title and the other fields labelled by their column title below it.
@include compact-viewport {
    .grid-header-actions {
        flex-wrap: wrap;
        justify-content: flex-end !important;
        white-space: nowrap;
    }

    // A phone held on its side is too short for a header and a footer pinned around the rows: they
    // scroll with the rows, and the footer only stays in reach while it holds the operations on a
    // selection.
    @include short-viewport {
        .grid-header,
        .grid-footer:not(:has(.grid-batch-operation)) {
            position: static;
        }
    }

    .grid-table {
        display: block;

        // What is left of the header are the controls: select all, sort keys and column filters.
        thead {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.25rem 1rem;
            padding-bottom: 0.5rem;

            th {
                display: block;
                padding: 0 !important;
            }

            .grid-header-label {
                display: none;
            }
        }

        tbody {
            display: block;
            margin-bottom: 0.5rem;
            border: $border-default;
            border-radius: $border-radius-base;
            overflow: hidden;
        }

        tr {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.25rem 1rem;
            padding: 0.5rem 0.75rem;
        }

        td {
            display: flex;
            flex: 0 1 auto;
            align-items: baseline;
            gap: 0.375rem;
            width: auto !important;
            min-width: 0;
            max-width: 100%;
            padding: 0 !important;
            overflow-wrap: anywhere;

            &[data-label]::before {
                flex: none;
                content: attr(data-label) ":";
                color: $text-muted;
            }

            > div {
                min-width: 0;
            }
        }

        .grid-cell-primary {
            flex: 1 1 60%;
            font-weight: bold;

            // titles are kept on one line for the columns
            :deep(.text-nowrap) {
                white-space: normal !important;
                text-align: left;
            }
        }

        .grid-cell-history,
        .grid-cell-tags,
        .grid-expanded-row td {
            flex-basis: 100%;
        }

        .grid-cell-button {
            margin-left: auto;
        }
    }
}
</style>
