<script setup lang="ts">
import { computed, onMounted, ref } from "vue";

import {
    fetchCurrentUserDailyInferenceUsage,
    fetchCurrentUserInferenceUsage,
    type InferenceSourceUsage,
    type InferenceUsageRecord,
} from "@/api/inferenceUsage";
import type { TableField } from "@/components/Common/GTable.types";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import { formatTokens, type QuotaUsage, toTokenUsage } from "./Quota/model";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GTable from "@/components/Common/GTable.vue";
import Heading from "@/components/Common/Heading.vue";
import QuotaUsageSummary from "@/components/User/DiskUsage/Quota/QuotaUsageSummary.vue";

const todayUsages = ref<InferenceSourceUsage[]>([]);
const dailyUsages = ref<InferenceUsageRecord[]>([]);
const errorMessage = ref<string>();

const hasTodayUsage = computed(() => todayUsages.value.some((usage) => usage.total_tokens > 0 || usage.requests > 0));
const hasAnyBudget = computed(() =>
    todayUsages.value.some((usage) => usage.daily_token_budget != null && usage.daily_token_budget > 0),
);
const showTodaySummary = computed(() => hasTodayUsage.value || hasAnyBudget.value);
const showSection = computed(
    () => Boolean(errorMessage.value) || showTodaySummary.value || dailyUsages.value.length > 0,
);

const globalBudget = computed(
    () => todayUsages.value.find((usage) => usage.source === null)?.daily_token_budget ?? null,
);

const quotaUsages = computed<QuotaUsage[]>(() =>
    todayUsages.value.map((entry) =>
        toTokenUsage({
            quota_source_label: entry.source,
            quota_bytes: entry.daily_token_budget,
            total_disk_usage: entry.total_tokens,
            quota_percent: entry.budget_percent,
        }),
    ),
);

function resolveSourceName(sourceLabel: string | null): string {
    return sourceLabel === null ? localize("All sources") : sourceLabel;
}

const dailyRows = computed(() =>
    dailyUsages.value.map((record) => ({
        ...record,
        tokens: record.input_tokens + record.output_tokens,
    })),
);

const dailyFields: TableField[] = [
    { key: "day", label: localize("Day") },
    { key: "scope", label: localize("Plugin or agent") },
    { key: "model", label: localize("Model") },
    { key: "source", label: localize("Source") },
    {
        key: "requests",
        label: localize("Requests"),
        align: "right",
        formatter: (value: number) => value.toLocaleString(),
    },
    { key: "tokens", label: localize("Tokens"), align: "right" },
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

        <QuotaUsageSummary
            v-if="showTodaySummary"
            :quota-usages="quotaUsages"
            :format-amount="formatTokens"
            :quota-label="localize('daily budget')"
            :resolve-source-name="resolveSourceName">
            <template v-slot:header>
                <div class="text-center my-4">
                    <template v-if="globalBudget">
                        <h3>
                            Daily token budget: <b>{{ formatTokens(globalBudget) }}</b>
                        </h3>
                        <p class="text-muted mb-0">Usage resets daily at 00:00 UTC.</p>
                    </template>
                    <template v-else-if="hasAnyBudget">
                        <h3>AI usage today (UTC)</h3>
                        <p class="text-muted mb-0">Per-source daily token budgets reset at 00:00 UTC.</p>
                    </template>
                    <template v-else>
                        <h3>AI usage today (UTC)</h3>
                        <p class="text-muted mb-0">No daily token budget is set.</p>
                    </template>
                </div>
            </template>
        </QuotaUsageSummary>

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
                data-test-id="inference-daily-table">
                <template v-slot:cell(tokens)="data">
                    <span
                        :title="`Input: ${data.item.input_tokens.toLocaleString()}, Output: ${data.item.output_tokens.toLocaleString()}`">
                        {{ data.item.tokens.toLocaleString() }}
                    </span>
                </template>
            </GTable>
        </div>
    </section>
</template>
