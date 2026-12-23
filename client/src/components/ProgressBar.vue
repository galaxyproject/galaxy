<script setup lang="ts">
// Not really a very generic ProgressBar - consider renaming to StateProgressBar.

import { computed } from "vue";

import GProgress from "@/components/BaseComponents/GProgress.vue";
import GProgressBar from "@/components/BaseComponents/GProgressBar.vue";

interface Props {
    total?: number;
    note?: string;
    /**
     * What the bars measure, is used in the aria-label for each bar
     * @default undefined (aria-label on each bar uses `props.note` instead)
     */
    label?: string;
    loading?: boolean;
    okCount?: number;
    runningCount?: number;
    newCount?: number;
    errorCount?: number;
}

const props = withDefaults(defineProps<Props>(), {
    total: 1,
    note: undefined,
    label: undefined,
    loading: false,
    okCount: 0,
    runningCount: 0,
    newCount: 0,
    errorCount: 0,
});

const labelPrefix = computed(() => {
    const label = props.label ?? props.note;
    return label ? `${label} ` : "";
});
</script>

<template>
    <div class="my-1 progress-container">
        <small v-if="props.note" v-g-tooltip.onoverflow class="progress-note" :title="props.note">
            {{ props.note }}<span v-if="props.loading">.<span class="blinking">..</span></span>
        </small>
        <GProgress :max="props.total" :show-progress="false" subtle>
            <GProgressBar variant="success" :value="props.okCount" :aria-label="`${labelPrefix}Completed`" />
            <GProgressBar variant="danger" :value="props.errorCount" :aria-label="`${labelPrefix}Failed`" />
            <GProgressBar variant="warning" :value="props.runningCount" :aria-label="`${labelPrefix}Running`" />
            <GProgressBar variant="warning" :value="props.newCount" :aria-label="`${labelPrefix}Waiting`" />
        </GProgress>
    </div>
</template>

<style scoped>
.progress-note {
    position: absolute;
    text-align: center;
    width: 100%;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    padding-left: 0.25rem;
    padding-right: 0.25rem;
}
.progress-container {
    position: relative;
}
</style>
