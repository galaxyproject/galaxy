<script setup lang="ts">
import { computed, shallowRef, watch } from "vue";

import type { HDCADetailed, SampleSheetColumnDefinition } from "@/api";
import { useDetailedCollection } from "@/composables/datasetCollections";

import { MAX_SUMMARY_VALUES, summarizeSampleSheetColumns } from "./sampleSheetSummary";

const props = withDefaults(
    defineProps<{
        collectionId: string;
        maxValues?: number;
    }>(),
    {
        maxValues: MAX_SUMMARY_VALUES,
    },
);

const { collection: detailedCollection } = useDetailedCollection(props);

// A history update replaces the cached detail with a summary until the detail is fetched again;
// keep showing the last detail meanwhile.
const lastDetailedCollection = shallowRef<HDCADetailed | null>(null);
watch(
    detailedCollection,
    (value) => {
        if (value) {
            lastDetailedCollection.value = value;
        }
    },
    { immediate: true },
);
const collection = computed(() =>
    lastDetailedCollection.value?.id === props.collectionId ? lastDetailedCollection.value : null,
);

const columnDefinitions = computed<SampleSheetColumnDefinition[]>(() => {
    const value = collection.value;
    if (!value?.collection_type.startsWith("sample_sheet")) {
        return [];
    }
    return (value.column_definitions ?? []) as SampleSheetColumnDefinition[];
});

const isPopulating = computed(() => collection.value?.populated_state === "new");

const columnSummaries = computed(() => {
    if (!collection.value || collection.value.populated_state !== "ok") {
        return [];
    }
    const rows = collection.value.elements.map((element) => element.columns);
    return summarizeSampleSheetColumns(columnDefinitions.value, rows, props.maxValues);
});
</script>

<template>
    <div
        v-if="columnDefinitions.length && (isPopulating || columnSummaries.length)"
        class="form-data-sample-sheet-summary small text-muted mt-1"
        data-description="sample sheet column summary">
        <template v-if="isPopulating">
            <span class="font-weight-bold mr-1">Columns:</span>
            {{ columnDefinitions.map((column) => column.name).join(", ") }}
            <span data-description="sample sheet populating">(values appear once the sample sheet is populated)</span>
        </template>
        <template v-else>
            <span class="font-weight-bold mr-1">Columns:</span>
            <span
                v-for="(column, index) in columnSummaries"
                :key="column.name"
                data-description="sample sheet column"
                :title="column.description || undefined">
                <span v-if="index > 0" aria-hidden="true"> · </span>
                <span class="text-body">{{ column.name }}</span
                >: {{ column.values.join(", ")
                }}<template v-if="column.hiddenCount">, +{{ column.hiddenCount }} more</template>
            </span>
        </template>
    </div>
</template>
