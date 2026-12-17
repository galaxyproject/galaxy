<!-- Job state progress bar for a collection. There's another similar component
at components/JobStates/CollectionJobStates but it relies on the backbone data
model, so probably has to go eventually.-->
<script setup lang="ts">
import type { JobStateSummary } from "./JobStateSummary";

import GProgress from "@/components/BaseComponents/GProgress.vue";
import GProgressBar from "@/components/BaseComponents/GProgressBar.vue";

interface Props {
    summary: JobStateSummary;
}

defineProps<Props>();
</script>

<template>
    <div class="collection-progress">
        <GProgress v-if="!summary.isTerminal" :max="summary.jobCount" :show-progress="false" aria-label="Job states">
            <GProgressBar
                v-if="summary.errorCount"
                v-g-tooltip.hover="summary.errorCountText"
                variant="danger"
                :aria-label="summary.errorCountText"
                :value="summary.errorCount" />
            <GProgressBar
                v-if="summary.okCount"
                v-g-tooltip.hover="summary.okCountText"
                variant="success"
                :aria-label="summary.okCountText"
                :value="summary.okCount" />
            <GProgressBar
                v-if="summary.runningCount"
                v-g-tooltip.hover="summary.runningCountText"
                variant="warning"
                :aria-label="summary.runningCountText"
                :value="summary.runningCount" />
            <GProgressBar
                v-if="summary.waitingCount"
                v-g-tooltip.hover="summary.waitingCountText"
                variant="secondary"
                :aria-label="summary.waitingCountText"
                :value="summary.waitingCount" />
        </GProgress>
    </div>
</template>
