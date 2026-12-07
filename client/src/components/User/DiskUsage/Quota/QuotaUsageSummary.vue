<script setup lang="ts">
import { computed } from "vue";

import { sourceLabelToKey } from "@/stores/quotaUsageStore";

import { formatBytes, type QuotaFormatter, type QuotaUsage } from "./model";

import QuotaUsageBar from "./QuotaUsageBar.vue";

interface QuotaUsageSummaryProps {
    quotaUsages: QuotaUsage[];
    formatAmount?: QuotaFormatter;
    quotaLabel?: string;
    resolveSourceName?: (sourceLabel: string | null) => string;
}

const props = withDefaults(defineProps<QuotaUsageSummaryProps>(), {
    formatAmount: undefined,
    quotaLabel: "disk quota",
    resolveSourceName: undefined,
});

const totalQuotaInBytes = computed(() => {
    const totalQuota = props.quotaUsages.reduce((acc, item) => acc + (item.quotaInBytes ?? 0), 0);
    return totalQuota;
});

const niceTotalQuota = computed(() => {
    const formatter = props.formatAmount ?? formatBytes;
    return formatter(totalQuotaInBytes.value);
});

const hasSeveralSources = computed(() => props.quotaUsages.length > 1);

const allSourcesUnlimited = computed(() => {
    const allUnlimited = props.quotaUsages.every((usage) => usage.isUnlimited);
    return allUnlimited;
});

const isDiskQuota = computed(() => props.quotaLabel === "disk quota");

defineExpose({
    totalQuotaInBytes,
});
</script>

<template>
    <div class="quota-summary">
        <slot name="header" :all-sources-unlimited="allSourcesUnlimited" :nice-total-quota="niceTotalQuota">
            <div class="text-center my-5">
                <div v-if="allSourcesUnlimited">
                    <h2>You've got <b>unlimited</b> {{ props.quotaLabel }}</h2>
                    <h3 v-if="isDiskQuota" v-localize class="h-sm">
                        All your storage sources have unlimited disk space. Enjoy!
                    </h3>
                </div>
                <div v-else>
                    <h2>
                        <span v-localize>You've got</span>
                        <b>{{ niceTotalQuota }}</b>
                        <span v-localize>of total {{ props.quotaLabel }}</span>
                    </h2>
                    <h3 v-if="isDiskQuota" v-localize class="h-sm">
                        This is the maximum disk space that you can use across all your storage sources. Unlimited
                        storage sources are not taken into account
                    </h3>
                </div>
            </div>
        </slot>

        <div v-for="quotaUsage in props.quotaUsages" :key="sourceLabelToKey(quotaUsage.rawSourceLabel)">
            <QuotaUsageBar
                :quota-usage="quotaUsage"
                :show-default-source-name="hasSeveralSources"
                :quota-label="props.quotaLabel"
                :resolve-source-name="props.resolveSourceName"
                class="quota-usage-bar" />
        </div>
    </div>
</template>
