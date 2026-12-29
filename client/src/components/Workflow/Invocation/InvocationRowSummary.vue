<script setup lang="ts">
import { computed } from "vue";

import { isWorkflowInvocationElementView, type WorkflowInvocation } from "@/api/invocations";
import { useInvocationProgress } from "@/components/WorkflowInvocationState/useInvocationProgress";
import { useInvocationStore } from "@/stores/invocationStore";

import GLink from "@/components/BaseComponents/GLink.vue";
import CopyToClipboard from "@/components/CopyToClipboard.vue";
import ProgressBar from "@/components/ProgressBar.vue";

const props = defineProps<{
    /** The invocation in the expanded row */
    invocation: WorkflowInvocation;
}>();

const invocationStore = useInvocationStore();

/** The invocation's full view, which the expanded row's `WorkflowInvocationState` loads and polls */
const invocationDetails = computed(() => {
    const stored = invocationStore.getInvocationById(props.invocation.id);
    return isWorkflowInvocationElementView(stored) ? stored : null;
});

const { invocationState, jobCount, stateCounts, stepStates, stepCount } = useInvocationProgress(
    () => props.invocation.id,
    invocationDetails,
);

/** Scheduling stopped early, shown as a failed steps bar */
const schedulingStopped = computed(() => ["cancelled", "failed"].includes(invocationState.value));

const stepsText = computed(() =>
    schedulingStopped.value
        ? `Scheduling ${invocationState.value}`
        : `${stepStates.value.scheduled || 0} of ${stepCount.value} scheduled`,
);

/** Input and output counts, linking to the invocation's Inputs / Outputs tabs */
const dataLinks = computed(() => {
    const details = invocationDetails.value;
    if (!details) {
        return [];
    }
    const inputs = Object.keys(details.inputs).length + Object.keys(details.input_step_parameters).length;
    const outputs = Object.keys(details.outputs).length + Object.keys(details.output_collections).length;
    return [
        { tab: "inputs", count: inputs, noun: inputs === 1 ? "input" : "inputs" },
        {
            tab: "outputs",
            count: outputs,
            noun: outputs === 1 ? "output" : "outputs",
            title: outputs ? undefined : "Only step outputs checked as workflow outputs in the editor appear here",
        },
    ];
});

/** The job counts worth showing, in the order the full page's jobs bar uses */
const jobCounts = computed(() => {
    const counts = stateCounts.value;
    if (!counts) {
        return [];
    }
    return [
        { label: "ok", count: counts.okCount, failed: false },
        { label: "running", count: counts.runningCount, failed: false },
        { label: "failed", count: counts.errorCount, failed: true },
        { label: "waiting", count: counts.newCount, failed: false },
    ].filter(({ count }) => count > 0);
});
</script>

<template>
    <div class="invocation-row-summary" :data-invocation-id="props.invocation.id">
        <dl class="invocation-row-summary-facts">
            <div v-if="stepCount" class="invocation-row-summary-progress">
                <dt>Steps</dt>
                <dd>{{ stepsText }}</dd>
                <ProgressBar v-if="schedulingStopped" label="Steps" :error-count="1" />
                <ProgressBar v-else label="Steps" :total="stepCount" :ok-count="stepStates.scheduled" />
            </div>
            <div v-if="stateCounts" class="invocation-row-summary-progress">
                <dt>Jobs</dt>
                <dd v-if="jobCounts.length">
                    <template v-for="({ label, count, failed }, index) in jobCounts" :key="label">
                        <span v-if="index"> · </span>
                        <span :class="{ 'text-danger': failed }">{{ count }} {{ label }}</span>
                    </template>
                </dd>
                <dd v-else>none</dd>
                <ProgressBar
                    label="Jobs"
                    :total="jobCount"
                    :ok-count="stateCounts.okCount"
                    :running-count="stateCounts.runningCount"
                    :new-count="stateCounts.newCount"
                    :error-count="stateCounts.errorCount" />
            </div>
            <div v-if="dataLinks.length">
                <dt>Data</dt>
                <dd>
                    <template v-for="({ tab, count, noun, title }, index) in dataLinks" :key="tab">
                        <span v-if="index"> · </span>
                        <GLink :to="`/workflows/invocations/${props.invocation.id}/${tab}`" :title="title" tooltip>
                            {{ count }} {{ noun }}
                        </GLink>
                    </template>
                </dd>
            </div>
            <div>
                <dt>ID</dt>
                <dd>
                    <code>{{ props.invocation.id }}</code>
                    <CopyToClipboard
                        :text="props.invocation.id"
                        message="Invocation ID copied to clipboard"
                        title="Copy invocation ID"
                        size="small" />
                </dd>
            </div>
        </dl>

        <div class="invocation-row-summary-actions">
            <slot name="actions" />
        </div>
    </div>
</template>

<style scoped lang="scss">
// one line of facts above the graph, wrapping when the row is narrow
.invocation-row-summary {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem 1.25rem;
}

.invocation-row-summary-facts {
    display: flex;
    flex-wrap: wrap;
    gap: 0.5rem 1.25rem;
    margin: 0;
    font-size: 0.85rem;

    > div {
        display: grid;
        grid-template-columns: auto 1fr;
        column-gap: 0.4rem;
        align-content: start;
    }

    dt {
        color: var(--color-grey-600);
    }

    dd {
        margin: 0;
        white-space: nowrap;
    }
}

.invocation-row-summary-progress {
    min-width: 9rem;

    // the bar sits under its label and count
    :deep(.progress-container) {
        grid-column: 1 / -1;
        margin: 0.15rem 0 0 !important;
    }

    :deep(.g-progress) {
        height: 0.4rem;
    }
}

.invocation-row-summary-actions {
    display: flex;
    gap: 0.25rem;
    margin-left: auto;
}
</style>
