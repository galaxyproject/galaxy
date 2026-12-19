<script setup lang="ts">
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import type { InvocationState, InvocationStepIteration } from "@/api/invocations";
import { iconClasses, LOOP_ENDED_INVOCATION_STATES, loopIterationState } from "@/composables/useInvocationGraph";
import localize from "@/utils/localization";
import { withPrefix } from "@/utils/redirect";

import ExternalLink from "../ExternalLink.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

/** How many of the newest iterations are listed while the list is collapsed. */
const COLLAPSED_COUNT = 5;

const props = defineProps<{
    /** The iterations of the loop step, in order */
    iterations: InvocationStepIteration[];
    /** The state of the invocation the loop step belongs to */
    invocationState: InvocationState;
}>();

const showAll = ref(false);

const invocationEnded = computed(() => LOOP_ENDED_INVOCATION_STATES.includes(props.invocationState));

/** The iterations of each sample of a loop that is mapped over a collection. Any other loop has one sample. */
const samples = computed(() => {
    const byElement = new Map<number, InvocationStepIteration[]>();
    for (const iteration of props.iterations) {
        const sample = byElement.get(iteration.element_index);
        if (sample) {
            sample.push(iteration);
        } else {
            byElement.set(iteration.element_index, [iteration]);
        }
    }
    return [...byElement.values()];
});

const isMapped = computed(() => Boolean(props.iterations[0]?.element_identifiers));

/** One row per sample of a mapped-over loop, its newest iteration, and one per iteration of any other loop. */
const rows = computed(() =>
    isMapped.value ? samples.value.map((sample) => sample[sample.length - 1]!) : props.iterations,
);

/** The invocation that all iterations are part of */
const loopInvocationId = computed(() => props.iterations[0]?.subworkflow_invocation_id);

const isCollapsible = computed(() => rows.value.length > COLLAPSED_COUNT);

const shownRows = computed(() =>
    isCollapsible.value && !showAll.value ? rows.value.slice(-COLLAPSED_COUNT) : rows.value,
);

/** Localize a message, then put a number in place of its `{n}`. */
function localizeWithNumber(message: string, n: number): string {
    return localize(message).replace("{n}", String(n));
}

const summary = computed(() => {
    if (!isMapped.value) {
        return loopSummary(props.iterations);
    }
    const endedCount = rows.value.filter((newest) => newest.loop_outcome && newest.loop_outcome !== "continue").length;
    return localize("{n} of {total} loops ended, one per collection element")
        .replace("{n}", String(endedCount))
        .replace("{total}", String(rows.value.length));
});

/** The outcome of one sample's loop, from that of its newest iteration */
function loopSummary(iterations: InvocationStepIteration[]) {
    const newest = iterations[iterations.length - 1];
    // Only iterations that ran to an outcome count, not a running or skipped one.
    const ranCount = iterations.filter((each) => each.loop_outcome && each.loop_outcome !== "skipped").length;
    switch (newest?.loop_outcome) {
        case "stop":
            return ranCount === 1
                ? localize("Loop stopped after 1 iteration")
                : localizeWithNumber("Loop stopped after {n} iterations", ranCount);
        case "skipped":
            return localize("Loop did not run: its condition was false");
        case "failed":
            return localizeWithNumber("Loop failed in iteration {n}", newest.iteration);
        case "limit":
            return ranCount === 1
                ? localize("Loop stopped at the iteration limit after 1 iteration")
                : localizeWithNumber("Loop stopped at the iteration limit after {n} iterations", ranCount);
        default:
            if (invocationEnded.value) {
                return localize("Loop did not finish");
            }
            if (!newest || (newest.iteration === 0 && !newest.loop_outcome)) {
                return localize("Loop not finished yet");
            }
            // The next iteration starts in the pass that records "continue".
            return localizeWithNumber(
                "Loop running: iteration {n}",
                newest.loop_outcome ? newest.iteration + 1 : newest.iteration,
            );
    }
}

function rowLabel(row: InvocationStepIteration): string {
    return row.element_identifiers
        ? row.element_identifiers.join(":")
        : localizeWithNumber("Iteration {n}", row.iteration);
}

function rowText(row: InvocationStepIteration): string {
    return isMapped.value
        ? loopSummary(props.iterations.filter((each) => each.element_index === row.element_index))
        : outcomeText(row);
}

function outcomeText(iteration: InvocationStepIteration): string {
    switch (iteration.loop_outcome) {
        case "continue":
            return localize("completed, loop continued");
        case "stop":
            return localize("completed, loop stopped");
        case "skipped":
            return localize("skipped: condition was false");
        case "failed":
            return localize("failed");
        case "limit":
            return localize("completed; loop failed: iteration limit reached");
        default:
            if (invocationEnded.value) {
                return localize("did not finish");
            }
            return iteration.iteration === 0 ? localize("not finished yet") : localize("running");
    }
}

function iterationIcon(iteration: InvocationStepIteration) {
    return iconClasses[loopIterationState(iteration, props.invocationState)];
}
</script>

<template>
    <GAlert variant="secondary" show class="workflow-loop-iterations">
        <div class="d-flex align-items-center justify-content-between flex-wrap">
            <span>
                <span data-description="loop iterations summary">{{ summary }}</span>
                <ExternalLink
                    v-if="loopInvocationId"
                    :href="withPrefix(`/workflows/invocations/${loopInvocationId}`)"
                    :aria-label="localize('View the invocation of the loop')">
                    {{ localize("View") }}
                </ExternalLink>
            </span>
            <GButton
                v-if="isCollapsible"
                size="small"
                transparent
                :aria-expanded="showAll ? 'true' : 'false'"
                data-description="toggle loop iterations"
                @click="showAll = !showAll">
                <template v-if="showAll">{{
                    localizeWithNumber("Show only the newest {n}", COLLAPSED_COUNT)
                }}</template>
                <template v-else>{{ localizeWithNumber("Show all {n}", rows.length) }}</template>
            </GButton>
        </div>
        <ul class="list-unstyled mb-0 mt-1">
            <li
                v-for="row in shownRows"
                :key="`${row.element_index}-${row.iteration}`"
                class="d-flex align-items-center flex-gapx-1"
                data-description="loop iteration"
                :data-iteration="row.iteration"
                :data-element-index="row.element_index"
                :data-outcome="row.loop_outcome ?? ''">
                <FontAwesomeIcon
                    :icon="iterationIcon(row).icon"
                    :class="iterationIcon(row).class"
                    :spin="iterationIcon(row).spin"
                    fixed-width />
                <span data-description="loop iteration label">
                    <b>{{ rowLabel(row) }}</b
                    >:
                    {{ rowText(row) }}
                </span>
            </li>
        </ul>
    </GAlert>
</template>
