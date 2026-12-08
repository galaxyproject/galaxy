<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import { fetchAdminInferenceUsage, type InferenceUserUsage } from "@/api/inferenceUsage";
import type { TableField } from "@/components/Common/GTable.types";
import { errorMessageAsString } from "@/utils/simple-error";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GTable from "@/components/Common/GTable.vue";
import Heading from "@/components/Common/Heading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface InferenceUserUsageRow extends InferenceUserUsage {
    total_tokens: number;
}

const props = withDefaults(
    defineProps<{
        pageSize?: number;
    }>(),
    {
        pageSize: 50,
    },
);

function formatUtcDate(date: Date): string {
    return date.toISOString().slice(0, 10);
}

function defaultDateRange(today: Date = new Date()): { startDate: string; endDate: string } {
    const end = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate()));
    const start = new Date(end);
    start.setUTCDate(start.getUTCDate() - 29);
    return {
        startDate: formatUtcDate(start),
        endDate: formatUtcDate(end),
    };
}

function formatCount(value: number): string {
    return value.toLocaleString();
}

const defaults = defaultDateRange();
const startDate = ref(defaults.startDate);
const endDate = ref(defaults.endDate);
const appliedStartDate = ref(defaults.startDate);
const appliedEndDate = ref(defaults.endDate);
const offset = ref(0);
const hasNextPage = ref(false);
const rows = ref<InferenceUserUsageRow[]>([]);
const loading = ref(false);
const errorMessage = ref<string>();

let latestRequestId = 0;

const fields: TableField[] = [
    { key: "user_email", label: "User" },
    { key: "model", label: "Model" },
    { key: "source", label: "Source" },
    { key: "requests", label: "Requests", align: "right", formatter: formatCount },
    { key: "input_tokens", label: "Input tokens", align: "right", formatter: formatCount },
    { key: "output_tokens", label: "Output tokens", align: "right", formatter: formatCount },
    { key: "total_tokens", label: "Total tokens", align: "right", formatter: formatCount },
    { key: "estimated", label: "Estimated", align: "right", formatter: formatCount },
];

const rangeText = computed(() => {
    if (rows.value.length === 0) {
        return "No rows on this page";
    }
    return `Showing ${offset.value + 1} to ${offset.value + rows.value.length}`;
});

async function loadUsage(): Promise<void> {
    const requestId = ++latestRequestId;
    loading.value = true;
    errorMessage.value = undefined;

    try {
        const data = await fetchAdminInferenceUsage({
            start_date: appliedStartDate.value || undefined,
            end_date: appliedEndDate.value || undefined,
            limit: props.pageSize + 1,
            offset: offset.value,
        });
        if (requestId !== latestRequestId) {
            return;
        }
        hasNextPage.value = data.length > props.pageSize;
        rows.value = data.slice(0, props.pageSize).map((item) => ({
            ...item,
            total_tokens: item.input_tokens + item.output_tokens,
        }));
    } catch (error) {
        if (requestId !== latestRequestId) {
            return;
        }
        errorMessage.value = errorMessageAsString(error);
        rows.value = [];
        hasNextPage.value = false;
    } finally {
        if (requestId === latestRequestId) {
            loading.value = false;
        }
    }
}

function applyDateRange(): void {
    appliedStartDate.value = startDate.value;
    appliedEndDate.value = endDate.value;
    offset.value = 0;
    void loadUsage();
}

function previousPage(): void {
    offset.value = Math.max(0, offset.value - props.pageSize);
    void loadUsage();
}

function nextPage(): void {
    offset.value += props.pageSize;
    void loadUsage();
}

onMounted(() => {
    void loadUsage();
});
</script>

<template>
    <div aria-labelledby="admin-inference-usage-heading">
        <Heading id="admin-inference-usage-heading" h1 separator>AI Usage</Heading>
        <p>Token and request counts per user, model, and source, ordered by total tokens.</p>

        <form class="d-flex flex-wrap align-items-center flex-gapx-1 flex-gapy-1 mb-3" @submit.prevent="applyDateRange">
            <div class="d-flex align-items-center flex-gapx-1 mr-2">
                <label for="inference-start-date" class="mb-0">From</label>
                <GFormInput
                    id="inference-start-date"
                    :model-value="startDate"
                    type="date"
                    size="small"
                    class="w-auto"
                    @update:model-value="startDate = $event ?? ''" />
            </div>
            <div class="d-flex align-items-center flex-gapx-1 mr-2">
                <label for="inference-end-date" class="mb-0">To</label>
                <GFormInput
                    id="inference-end-date"
                    :model-value="endDate"
                    type="date"
                    size="small"
                    class="w-auto"
                    @update:model-value="endDate = $event ?? ''" />
            </div>
            <GButton type="submit" color="blue" size="small" :disabled="loading">Apply</GButton>
        </form>

        <GAlert v-if="errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>

        <GTable
            compact
            striped
            hover
            :show-empty="!errorMessage"
            sort-by=""
            :local-sorting="false"
            :loading="loading"
            :overlay-loading="loading && rows.length > 0"
            :fields="fields"
            :items="rows"
            data-test-id="admin-inference-usage-table">
            <template v-slot:empty>
                <LoadingSpan v-if="loading" message="Loading AI usage" />
                <GAlert v-else-if="!errorMessage" variant="info" show class="w-100 m-0">
                    No AI usage recorded for this date range.
                </GAlert>
            </template>
        </GTable>

        <div v-if="rows.length > 0 || offset > 0" class="d-flex justify-content-between align-items-center mt-3">
            <span class="text-muted" data-test-id="paging-range">{{ rangeText }}</span>
            <div>
                <GButton
                    size="small"
                    class="mr-2"
                    :disabled="loading || offset === 0"
                    data-test-id="previous-page"
                    @click="previousPage">
                    Previous
                </GButton>
                <GButton size="small" :disabled="loading || !hasNextPage" data-test-id="next-page" @click="nextPage">
                    Next
                </GButton>
            </div>
        </div>
    </div>
</template>
