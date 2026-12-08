<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import {
    fetchCurrentUserDailyInferenceUsage,
    fetchCurrentUserInferenceUsage,
    type InferenceSourceUsage,
    type InferenceUsageRecord,
} from "@/api/inferenceUsage";
import type { TableField } from "@/components/Common/GTable.types";
import { sourceLabelToKey } from "@/stores/quotaUsageStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import { formatTokens, type QuotaUsage, toTokenUsage } from "./Quota/model";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GTable from "@/components/Common/GTable.vue";
import Heading from "@/components/Common/Heading.vue";
import QuotaUsageBar from "@/components/User/DiskUsage/Quota/QuotaUsageBar.vue";

const todayUsages = ref<InferenceSourceUsage[]>([]);
const dailyUsages = ref<InferenceUsageRecord[]>([]);
const errorMessage = ref<string>();

const hasTodayUsage = computed(() => todayUsages.value.some((usage) => usage.total_tokens > 0 || usage.requests > 0));
const hasAnyBudget = computed(() => todayUsages.value.some((usage) => usage.daily_token_budget != null));
const showTodaySummary = computed(() => hasTodayUsage.value || hasAnyBudget.value);
const showSection = computed(
    () => Boolean(errorMessage.value) || showTodaySummary.value || dailyUsages.value.length > 0,
);

const globalBudget = computed(
    () => todayUsages.value.find((usage) => usage.source === null)?.daily_token_budget ?? null,
);

const quotaUsages = computed<QuotaUsage[]>(() => todayUsages.value.map(toTokenUsage));

function resolveSourceName(sourceLabel: string | null): string {
    return sourceLabel === null ? localize("All sources") : sourceLabel;
}

function formatCount(value: number): string {
    return value.toLocaleString();
}

const dailyRows = computed(() =>
    dailyUsages.value.map((record) => ({
        ...record,
        total_tokens: record.input_tokens + record.output_tokens,
    })),
);

const dailyFields: TableField[] = [
    { key: "day", label: localize("Day") },
    { key: "scope", label: localize("Plugin or agent") },
    { key: "model", label: localize("Model") },
    { key: "source", label: localize("Source") },
    { key: "requests", label: localize("Requests"), align: "right", formatter: formatCount },
    { key: "input_tokens", label: localize("Input tokens"), align: "right", formatter: formatCount },
    { key: "output_tokens", label: localize("Output tokens"), align: "right", formatter: formatCount },
    { key: "total_tokens", label: localize("Total tokens"), align: "right", formatter: formatCount },
];

onMounted(async () => {
    try {
        const [today, daily] = await Promise.all([
            fetchCurrentUserInferenceUsage(),
            fetchCurrentUserDailyInferenceUsage(),
        ]);
        todayUsages.value = today;
        dailyUsages.value = daily;
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
    }
});
</script>

<template>
    <section v-if="showSection" aria-labelledby="ai-usage-heading">
        <Heading id="ai-usage-heading" h2 size="md" separator>{{ localize("AI Usage") }}</Heading>

        <GAlert v-if="errorMessage" variant="danger" show>
            <h3 v-localize class="alert-heading h-sm">Failed to load AI usage.</h3>
            {{ errorMessage }}
        </GAlert>

        <div v-if="showTodaySummary" class="quota-summary">
            <div class="text-center my-4">
                <template v-if="globalBudget !== null">
                    <h3>
                        <span v-localize>Daily token budget:</span> <b>{{ formatTokens(globalBudget) }}</b>
                    </h3>
                    <p v-if="globalBudget === 0" v-localize class="text-muted mb-0">
                        AI is not available for your account.
                    </p>
                    <p v-else v-localize class="text-muted mb-0">Usage resets daily at 00:00 UTC.</p>
                </template>
                <template v-else-if="hasAnyBudget">
                    <h3 v-localize>AI usage today (UTC)</h3>
                    <p v-localize class="text-muted mb-0">Per-source daily token budgets reset at 00:00 UTC.</p>
                </template>
                <template v-else>
                    <h3 v-localize>AI usage today (UTC)</h3>
                    <p v-localize class="text-muted mb-0">No daily token budget is set.</p>
                </template>
            </div>

            <!-- No bars when AI is blocked: "0 of 0 tokens, 100%" reads like an overrun -->
            <div
                v-for="quotaUsage in globalBudget === 0 ? [] : quotaUsages"
                :key="sourceLabelToKey(quotaUsage.rawSourceLabel)">
                <QuotaUsageBar
                    :quota-usage="quotaUsage"
                    :show-default-source-name="quotaUsages.length > 1"
                    :heading-level="3"
                    :percent-used-text="localize('% of daily budget used')"
                    :progress-bar-label="localize('daily budget used')"
                    :resolve-source-name="resolveSourceName" />
            </div>
        </div>

        <div v-if="dailyRows.length > 0" class="mt-4">
            <Heading h3 size="sm">{{ localize("Daily usage (last 30 days)") }}</Heading>
            <GTable
                compact
                striped
                hover
                sort-by=""
                :local-sorting="false"
                :fields="dailyFields"
                :items="dailyRows"
                data-test-id="inference-daily-table" />
        </div>
    </section>
</template>
