<!-- Dataset state progress bar for a collection. -->
<script setup lang="ts">
import type { DatasetStateSummary } from "./DatasetStateSummary";

import GProgress from "@/components/BaseComponents/GProgress.vue";
import GProgressBar from "@/components/BaseComponents/GProgressBar.vue";

interface Props {
    summary: DatasetStateSummary;
}

defineProps<Props>();
</script>

<template>
    <div class="dataset-progress">
        <GProgress
            v-if="!summary.isTerminal"
            :max="summary.datasetCount"
            :show-progress="false"
            aria-label="Dataset states">
            <GProgressBar
                v-if="summary.errorCount"
                v-g-tooltip.hover="`${summary.errorCount} Error`"
                variant="danger"
                :aria-label="`${summary.errorCount} Error`"
                :value="summary.errorCount" />
            <GProgressBar
                v-if="summary.okCount"
                v-g-tooltip.hover="`${summary.okCount} OK`"
                variant="success"
                :aria-label="`${summary.okCount} OK`"
                :value="summary.okCount" />
            <GProgressBar
                v-if="summary.runningCount"
                v-g-tooltip.hover="`${summary.runningCount} Running`"
                variant="warning"
                :aria-label="`${summary.runningCount} Running`"
                :value="summary.runningCount" />
            <GProgressBar
                v-if="summary.waitingCount"
                v-g-tooltip.hover="`${summary.waitingCount} Waiting`"
                variant="secondary"
                :aria-label="`${summary.waitingCount} Waiting`"
                :value="summary.waitingCount" />
        </GProgress>
    </div>
</template>
