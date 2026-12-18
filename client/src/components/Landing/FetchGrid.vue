<script setup lang="ts">
import type { ColDef } from "ag-grid-community";
import { computed, ref, shallowRef, watch } from "vue";

import type { AnyFetchTarget, HdcaUploadTarget } from "@/api/tools";
import { toAgGridColumnDefinition } from "@/components/Collections/sheet/useSampleSheetGrid";
import type { ParsedFetchWorkbookColumnType } from "@/components/Collections/wizard/types";
import type { CardAction } from "@/components/Common/GCard.types";
import { useAgGrid } from "@/composables/useAgGrid";

import {
    type DerivedColumn,
    type FetchSampleSheetColumn,
    type FetchTable,
    fetchTargetToTable,
    type RowsType,
    sampleSheetColumnKey,
    tableToRequest,
} from "./fetchModels";
import { enforceColumnUniqueness, useGridHelpers } from "./gridHelpers";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GCard from "@/components/Common/GCard.vue";
import DataFetchRequestParameter from "@/components/JobParameters/DataFetchRequestParameter.vue";

interface Props {
    target: AnyFetchTarget;
}

const props = defineProps<Props>();

const { AgGridVue, onGridReady, theme } = useAgGrid();

const style = computed(() => {
    return { width: "100%" };
});

type AgRowData = Record<string, unknown>;

const gridRowData = ref<AgRowData[]>([]);
const gridColumns = ref<ColDef[]>([]);
const richSupportForTarget = ref(false);
const modified = ref(false);
type ViewModeT = "table" | "raw";
const viewMode = ref<ViewModeT>("raw");

const collectionTarget = computed(() => {
    if (props.target.destination.type == "hdca") {
        return props.target as HdcaUploadTarget;
    } else {
        throw Error("Not a collection target - logic error");
    }
});

const { makeExtensionColumn, makeDbkeyColumn } = useGridHelpers();

const title = computed(() => {
    let title;
    if (props.target.destination.type == "hdas") {
        title = "Datasets";
    } else if (props.target.destination.type == "hdca") {
        title = `Collection: ${collectionTarget.value.name}`;
    } else {
        title = "Library";
    }
    if (modified.value) {
        title += " (modified)";
    }
    return title;
});

const BOOLEAN_COLUMNS: ParsedFetchWorkbookColumnType[] = [
    "to_posix_lines",
    "space_to_tab",
    "auto_decompress",
    "deferred",
];

const IDENTIFIER_COLUMNS: ParsedFetchWorkbookColumnType[] = [
    "list_identifiers",
    "paired_identifier",
    "paired_or_unpaired_identifier",
];

function derivedColumnToAgColumnDefinition(column: DerivedColumn): ColDef {
    const colDef: ColDef = {
        headerName: column.title,
        field: column.key(),
        sortable: false,
        filter: false,
        resizable: true,
    };
    if (column.type === "file_type") {
        makeExtensionColumn(colDef);
    } else if (column.type === "dbkey") {
        makeDbkeyColumn(colDef);
    } else if (column.type == "list_identifiers" && tableRef.value?.collectionType?.indexOf(":") === -1) {
        // flat list-like structure - lets make sure element names are unique.
        enforceColumnUniqueness(colDef);
    } else if (IDENTIFIER_COLUMNS.includes(column.type)) {
        // Nested and paired identifiers aren't checked, and the rebuild would merge or drop elements
        // whose identifiers collide or aren't forward/reverse.
        colDef.editable = false;
    } else if (BOOLEAN_COLUMNS.indexOf(column.type) >= 0) {
        colDef.cellRenderer = "agCheckboxCellRenderer";
        colDef.cellEditor = "agCheckboxCellEditor";
    }
    return colDef;
}

// Read-only for now: parseSampleSheetValue (useSampleSheetGrid.ts) holds string columns to the
// identifier rules, stricter than the server's, and would refuse values portals send, such as DRS URIs.
function sampleSheetColumnToAgColumnDefinition(column: FetchSampleSheetColumn, index: number): ColDef {
    return {
        ...toAgGridColumnDefinition(column),
        field: sampleSheetColumnKey(index),
        editable: false,
        sortable: false,
        filter: false,
    };
}

function initializeColumns(columns: DerivedColumn[], sampleSheetColumns: FetchSampleSheetColumn[] = []) {
    gridColumns.value = [
        ...columns.map(derivedColumnToAgColumnDefinition),
        ...sampleSheetColumns.map(sampleSheetColumnToAgColumnDefinition),
    ];
}

// The table the grid was built from; its rows live in gridRowData while they are edited.
const tableRef = shallowRef<FetchTable | undefined>(undefined);

function initializeTabularVersionOfTarget() {
    let table;
    try {
        table = fetchTargetToTable(props.target);
    } catch {
        richSupportForTarget.value = false;
        viewMode.value = "raw";
        gridRowData.value = [];
        gridColumns.value = [];
        tableRef.value = undefined;
        return;
    }
    tableRef.value = table;
    initializeColumns(table.columns, table.sampleSheetColumns);
    // ag-grid-vue3 marks the bound array raw, so in-place changes stop reaching the grid
    gridRowData.value = table.rows.map((row) => ({ ...row }));
    richSupportForTarget.value = true;
    viewMode.value = "table";
}

function initialize() {
    initializeTabularVersionOfTarget();
    modified.value = false;
}

// Default Column Properties
const defaultColDef = ref<ColDef>({
    editable: true,
    sortable: true,
    filter: true,
    resizable: true,
    // Fitting many columns (a sample sheet adds one per sheet column) to the panel would leave them
    // too narrow to read; past this width the grid scrolls sideways instead.
    minWidth: 100,
});

function asTarget(): AnyFetchTarget {
    if (modified.value && richSupportForTarget.value && tableRef.value) {
        const newTable: FetchTable = {
            ...tableRef.value,
            rows: gridRowData.value as RowsType,
            // A collection target with no collection_type has no identifier columns to rebuild from.
            isCollection: tableRef.value.collectionType !== undefined,
        };
        // The table models only the elements; keep the target's other fields, such as collection tags.
        return { ...props.target, ...tableToRequest(newTable) } as AnyFetchTarget;
    } else {
        return Object.assign({}, props.target);
    }
}

defineExpose({
    asTarget,
});

watch(() => props.target, initialize, { immediate: true });

const viewRequestAction: CardAction = {
    id: "source",
    label: "View Request",
    title: "View raw data request JSON",
    handler: () => (viewMode.value = "raw"),
    visible: true,
};

const viewTableAction: CardAction = {
    id: "table",
    label: "View Table",
    title: "View data in table format",
    handler: () => (viewMode.value = "table"),
    visible: richSupportForTarget.value,
};

const secondaryActions = computed<CardAction[]>(() => {
    if (!richSupportForTarget.value) {
        return [];
    }

    const actions: CardAction[] = [];
    if (viewMode.value === "raw") {
        actions.push(viewTableAction);
    } else {
        actions.push(viewRequestAction);
    }
    return actions;
});

function handleDataUpdated(event: any) {
    modified.value = true;
}
</script>

<template>
    <GCard :title="title" :secondary-actions="secondaryActions">
        <template v-slot:description>
            <div v-if="viewMode === 'raw'">
                <GAlert v-if="!richSupportForTarget" show dismissible variant="warning">
                    This target is using advanced features that we don't yet support a rich tabular view for, an
                    annotated request is shown here and can still be used to import the target data. If you would like
                    this to see this kind of target supported, please
                    <a href="https://github.com/galaxyproject/galaxy/issues">create an issue on GitHub</a>
                    titled something like "Support Rich View of Data Fetch Request" and include this request as an
                    example.
                </GAlert>
                <GAlert v-if="modified" show dismissible variant="warning">
                    This shows the initial data import request, you have modified the import data and your modifications
                    will be reflected in the final data import but not in this initial request.
                </GAlert>
                <DataFetchRequestParameter :parameter-value="props.target" />
            </div>
            <div v-else-if="viewMode === 'table'" :class="[theme]" data-description="fetch grid">
                <GAlert v-if="modified" show dismissible variant="info">
                    You have modified the import data from the initial request, these modifications will be reflected in
                    the final data import.
                </GAlert>
                <AgGridVue
                    :row-data="gridRowData"
                    :column-defs="gridColumns"
                    :default-col-def="defaultColDef"
                    :style="style"
                    dom-layout="autoHeight"
                    @cellValueChanged="handleDataUpdated"
                    @gridReady="onGridReady" />
            </div>
        </template>
    </GCard>
</template>
