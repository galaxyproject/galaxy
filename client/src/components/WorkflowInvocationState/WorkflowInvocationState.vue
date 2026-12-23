<script setup lang="ts">
import { faExclamation, faSpinner, faSquare, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { useElementSize } from "@vueuse/core";
import { BBadge, BNav, BNavItem } from "bootstrap-vue";
import { computed, onUnmounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import { type InvocationStep, isWorkflowInvocationElementView } from "@/api/invocations";
import { provideInvocationSelection } from "@/composables/invocationSelection";
import { usePersistentToggle } from "@/composables/persistentToggle";
import { useResourceWatcher } from "@/composables/resourceWatcher";
import { useInvocationStore } from "@/stores/invocationStore";
import { useWorkflowStore } from "@/stores/workflowStore";
import { errorMessageAsString } from "@/utils/simple-error";

import {
    errorCount as jobStatesSummaryErrorCount,
    isTerminal,
    jobCount as jobStatesSummaryJobCount,
    numTerminal,
    okCount as jobStatesSummaryOkCount,
    runningCount as jobStatesSummaryRunningCount,
} from "./util";

import GButton from "../BaseComponents/GButton.vue";
import HistoryPageView from "../PageEditor/HistoryPageView.vue";
import ProgressBar from "../ProgressBar.vue";
import WorkflowInvocationSteps from "../Workflow/Invocation/Graph/WorkflowInvocationSteps.vue";
import InvocationReport from "../Workflow/InvocationReport.vue";
import WorkflowAnnotation from "../Workflow/WorkflowAnnotation.vue";
import WorkflowNavigationTitle from "../Workflow/WorkflowNavigationTitle.vue";
import TabsDisabledAlert from "./TabsDisabledAlert.vue";
import WorkflowInvocationExportOptions from "./WorkflowInvocationExportOptions.vue";
import WorkflowInvocationFeedback from "./WorkflowInvocationFeedback.vue";
import WorkflowInvocationInputOutputTabs from "./WorkflowInvocationInputOutputTabs.vue";
import WorkflowInvocationMetrics from "./WorkflowInvocationMetrics.vue";
import WorkflowInvocationOverview from "./WorkflowInvocationOverview.vue";
import WorkflowInvocationSearch from "./WorkflowInvocationSearch.vue";
import WorkflowInvocationShare from "./WorkflowInvocationShare.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import CitationsList from "@/components/Citation/CitationsList.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

/** How many times to fetch a scheduled invocation after its jobs finish, waiting for the server to mark it `completed` */
const COMPLETION_CHECKS = 4;
/** Below this tab height, the overview scrolls instead of fitting the graph and step details to the tab */
const OVERVIEW_FIT_MIN_HEIGHT = 600;

type InvocationViewTab =
    | "steps"
    | "inputs"
    | "outputs"
    | "report"
    | "reports"
    | "export"
    | "references"
    | "metrics"
    | "debug";

interface Props {
    invocationId: string;
    tab?: InvocationViewTab;
    isSubworkflow?: boolean;
    isFullPage?: boolean;
    success?: boolean;
    syncSelection?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    tab: undefined,
    isSubworkflow: false,
});

const emit = defineEmits<{
    (e: "invocation-cancelled"): void;
}>();

const route = useRoute();

const invocationStore = useInvocationStore();

const stepStatesInterval = ref<any>(undefined);
const jobStatesInterval = ref<any>(undefined);
const invocationLoaded = ref(false);
const errorMessage = ref<string | null>(null);
const cancellingInvocation = ref(false);
const isPolling = ref(false);
// Selection sync drops `success` from the URL without remounting; keep the banner for this visit.
const justInvoked = props.success;
/**
 * Whether this view saw the invocation still running (non-terminal).
 *
 * Used to determine if a final polling should continue after the invocation's jobs have finished,
 * to mark the invocation as `completed` once the server updates its state as such.
 */
let sawRunning = false;
/** Completion checks left before giving up on the server marking the invocation `completed` */
let completionChecksLeft = 0;
const completionWatcher = useResourceWatcher(checkCompleted);
/** Bumped when the shown invocation changes or the view unmounts, so polls started before then stop */
let pollGeneration = 0;

const tabContent = ref<HTMLElement | null>(null);
const { height: tabContentHeight } = useElementSize(tabContent);
const fitOverviewToTab = computed(() => props.isFullPage && tabContentHeight.value >= OVERVIEW_FIT_MIN_HEIGHT);

const { toggled: headerCollapsed, toggle: toggleHeaderCollapse } = usePersistentToggle("invocation-header-collapsed");

/** Returns the ID of the currently viewed Galaxy notebook report, if any */
const currentViewedReportId = computed<string | undefined>(() =>
    props.tab === "reports" && typeof route.query.id === "string" ? route.query.id : undefined,
);

const uniqueMessages = computed(() => {
    const messages = invocation.value?.messages || [];
    const uniqueMessagesSet = new Set(messages.map((message) => JSON.stringify(message)));
    return Array.from(uniqueMessagesSet).map((message) => JSON.parse(message)) as typeof messages;
});

const workflowStore = useWorkflowStore();
const tabsDisabled = computed(
    () =>
        !invocationStateSuccess.value ||
        !invocation.value ||
        !workflowStore.getStoredWorkflowByInstanceId(invocation.value.workflow_id),
);

/** Tooltip message for the a tab when it is disabled */
const disabledTabTooltip = computed(() => {
    const state = invocationState.value;
    if (state != "scheduled") {
        return `This workflow is not currently scheduled. The current state is ${state}. Disabled tabs are available if the workflow is fully scheduled and all jobs have completed.`;
    } else if (stateCounts.value && stateCounts.value.runningCount != 0) {
        return `The workflow invocation still contains ${stateCounts.value.runningCount} running job(s). Once these jobs have completed any disabled tabs will become available.`;
    } else {
        return "Steps for this workflow are still running. Any disabled tabs will be available once complete.";
    }
});

/** We are on the default "Overview" tab if the tab prop is not set or is not one of the expected tab values */
const onOverviewTab = computed(() => {
    return (
        !props.tab ||
        !["steps", "inputs", "outputs", "report", "reports", "export", "references", "metrics", "debug"].includes(
            props.tab,
        )
    );
});

const invocation = computed(() => {
    const storedInvocation = invocationStore.getInvocationById(props.invocationId);
    if (invocationLoaded.value && isWorkflowInvocationElementView(storedInvocation)) {
        return storedInvocation;
    } else {
        return null;
    }
});
provideInvocationSelection(invocation, Boolean(props.syncSelection));

const invocationState = computed(() => invocation.value?.state || "new");
const invocationAndJobTerminal = computed(() => invocationSchedulingTerminal.value && jobStatesTerminal.value);
const invocationSchedulingTerminal = computed(() => {
    return (
        invocationState.value == "scheduled" ||
        invocationState.value == "cancelled" ||
        invocationState.value == "failed" ||
        invocationState.value == "completed"
    );
});
const jobStatesTerminal = computed(() => {
    // If the job states summary is null, we haven't fetched it yet
    // If the `populated_state` for the summary is `new`, we haven't finished scheduling all jobs
    if (jobStatesSummary.value === null || jobStatesSummary.value.populated_state === "new") {
        return false;
    }

    if (invocationSchedulingTerminal.value && jobCount.value === 0) {
        // no jobs for this invocation (think it has just subworkflows/inputs)
        return true;
    }
    return isTerminal(jobStatesSummary.value);
});
const jobStatesSummary = computed(() => invocationStore.getInvocationJobsSummaryById(props.invocationId));
/** Whether the invocation was seen scheduling, so its last jobs may come after the references were fetched */
const seenScheduling = ref(false);
watch(
    () => [props.invocationId, invocation.value?.state] as const,
    ([invocationId, state], previous) => {
        if (previous && previous[0] !== invocationId) {
            seenScheduling.value = false;
        }
        if (state && !invocationSchedulingTerminal.value) {
            seenScheduling.value = true;
        }
    },
    { immediate: true },
);
/** Whether more references may be added. Without the job states, a finished invocation would look like it is
 * running and fetch them twice, so only one seen scheduling counts, until the job states show it done. */
const referencesUpdating = computed(() =>
    jobStatesSummary.value ? !invocationAndJobTerminal.value : seenScheduling.value,
);

/** The job summary for each step in the invocation */
const stepsJobsSummary = computed(() => {
    return invocationStore.getInvocationStepJobsSummaryById(props.invocationId);
});

const invocationStateSuccess = computed(() => {
    return (
        (invocationState.value == "scheduled" || invocationState.value == "completed") &&
        stateCounts.value?.runningCount === 0 &&
        invocationAndJobTerminal.value
    );
});

const canSubmitFeedback = computed(
    () =>
        invocationAndJobTerminal.value &&
        (invocationState.value === "failed" || Boolean(stateCounts.value?.errorCount)),
);

type StepStateType = { [state: string]: number };

const stepStates = computed<StepStateType>(() => {
    const stepStates: StepStateType = {};
    const steps: InvocationStep[] = invocation.value?.steps || [];
    for (const step of steps) {
        if (!step) {
            continue;
        }
        // the API defined state here allowing null and undefined is odd...
        const stepState: string = step.state || "unknown";
        if (!stepStates[stepState]) {
            stepStates[stepState] = 1;
        } else {
            stepStates[stepState] += 1;
        }
    }
    return stepStates;
});

const stepCount = computed<number>(() => {
    return invocation.value?.steps.length || 0;
});

const stepStatesStr = computed<string>(() => {
    return `${stepStates.value?.scheduled || 0} of ${stepCount.value} steps successfully scheduled.`;
});

const stateCounts = computed<{
    okCount: number;
    errorCount: number;
    runningCount: number;
    newCount: number;
} | null>(() => {
    if (jobStatesSummary.value === null) {
        return null;
    }
    const okCount = jobStatesSummaryOkCount(jobStatesSummary.value);
    const errorCount = jobStatesSummaryErrorCount(jobStatesSummary.value);
    const runningCount = jobStatesSummaryRunningCount(jobStatesSummary.value);
    const newCount = jobCount.value - okCount - runningCount - errorCount;
    return { okCount, errorCount, runningCount, newCount };
});

const jobCount = computed<number>(() => {
    return jobStatesSummaryJobCount(jobStatesSummary.value);
});

const jobStatesStr = computed(() => {
    if (jobStatesSummary.value === null) {
        return "No jobs summary available yet.";
    }

    let jobStr = `${numTerminal(jobStatesSummary.value) || 0} of ${jobCount.value} jobs complete`;
    if (!invocationSchedulingTerminal.value) {
        jobStr += " (total number of jobs will change until all steps fully scheduled)";
    }
    return `${jobStr}.`;
});

watch(
    () => props.invocationId,
    async (id) => {
        // Drop the previous invocation's polling, so it isn't run against this one too
        const generation = ++pollGeneration;
        clearTimeout(stepStatesInterval.value);
        clearTimeout(jobStatesInterval.value);
        completionWatcher.stopWatchingResource();
        sawRunning = false;
        completionChecksLeft = 0;
        errorMessage.value = null;

        // Prevent the page from reloading when you switch tabs. We set the boolean as soon as we know that
        // the invocation exists in the store, and with this, when we change tabs there isn't a refresh every time.
        const storedInvocation = invocationStore.getInvocationById(id);
        if (storedInvocation && isWorkflowInvocationElementView(storedInvocation)) {
            invocationLoaded.value = true;
        } else {
            invocationLoaded.value = false;
        }

        try {
            await invocationStore.fetchInvocationById({ id });
            if (generation !== pollGeneration) {
                return;
            }
            invocationLoaded.value = true;
            // Only start polling if there is a valid invocation
            if (invocation.value) {
                await pollStepStatesUntilTerminal(generation);
                await pollJobStatesUntilTerminal(generation);
            }
        } catch (e) {
            if (generation === pollGeneration) {
                errorMessage.value = errorMessageAsString(e);
            }
        }
    },
    { immediate: true },
);

// Whichever poll sees it last, start the completion checks once the invocation is scheduled and its jobs are done
watch(
    () => invocationState.value === "scheduled" && jobStatesTerminal.value,
    (awaitingCompletion) => {
        if (awaitingCompletion) {
            startCompletionChecks();
        }
    },
);

watch([() => props.invocationId, invocationSchedulingTerminal], async ([id, isTerminal], [oldId, wasTerminal]) => {
    // If the invocation was terminal and now is not, start polling again; a switch to
    // another invocation is left to the `invocationId` watcher, which starts its own polling
    if (id === oldId && wasTerminal && !isTerminal) {
        await pollStepStatesUntilTerminal();
    }
});

// If a workflow is run just now (success prop), we want to have the header expanded
watch(
    () => props.success,
    (success) => {
        if (success && headerCollapsed.value) {
            setTimeout(() => {
                headerCollapsed.value = false;
            }, 1500);
        }
    },
    { immediate: true },
);

onUnmounted(() => {
    pollGeneration++;
    clearTimeout(stepStatesInterval.value);
    clearTimeout(jobStatesInterval.value);
    completionWatcher.dispose();
});

async function pollStepStatesUntilTerminal(generation = pollGeneration) {
    if (generation === pollGeneration && !invocationSchedulingTerminal.value) {
        sawRunning = true;
        await invocationStore.fetchInvocationById({ id: props.invocationId });
        if (generation !== pollGeneration) {
            return;
        }
        stepStatesInterval.value = setTimeout(() => pollStepStatesUntilTerminal(generation), 3000);
    }
}
/** Polls jobs until they and scheduling are done, since scheduling can still add jobs */
async function pollJobStatesUntilTerminal(generation = pollGeneration) {
    if (generation !== pollGeneration) {
        return;
    }
    if (!invocationAndJobTerminal.value && invocation.value) {
        isPolling.value = true;
        await invocationStore.fetchInvocationJobsSummaryForId({ id: props.invocationId });
        if (generation !== pollGeneration) {
            return;
        }
        await invocationStore.fetchInvocationStepJobsSummaryForId({ id: props.invocationId });
        if (generation !== pollGeneration) {
            return;
        }
        if (!jobStatesTerminal.value) {
            sawRunning = true;
        }
        jobStatesInterval.value = setTimeout(() => pollJobStatesUntilTerminal(generation), 3000);
    } else {
        isPolling.value = false;
    }
}
/** The server marks a scheduled invocation `completed` a few seconds after its jobs finish, so check a few times. */
function startCompletionChecks() {
    // Only check if we've seen the invocation running since this view was mounted
    if (sawRunning && invocationState.value === "scheduled") {
        completionChecksLeft = COMPLETION_CHECKS;
        completionWatcher.startWatchingResource();
    }
}
async function checkCompleted() {
    if (invocationState.value !== "scheduled" || completionChecksLeft <= 0) {
        completionWatcher.stopWatchingResource();
        return;
    }
    completionChecksLeft--;
    await invocationStore.fetchInvocationById({ id: props.invocationId });
}
function onError(e: any) {
    console.error(e);
}
async function onCancel() {
    try {
        cancellingInvocation.value = true;
        await invocationStore.cancelWorkflowScheduling(props.invocationId);
    } catch (e) {
        onError(e);
    } finally {
        emit("invocation-cancelled");
        cancellingInvocation.value = false;
    }
}
</script>

<template>
    <div
        v-if="invocation"
        class="d-flex flex-column w-100 overflow-x-hidden"
        :class="{ 'full-page': props.isFullPage }"
        data-description="workflow invocation state">
        <WorkflowNavigationTitle
            v-if="props.isFullPage"
            :invocation="invocation"
            :workflow-id="invocation.workflow_id"
            :success="justInvoked"
            collapsible
            :collapsed="headerCollapsed"
            @toggle="toggleHeaderCollapse">
            <template v-slot:workflow-title-actions>
                <GButton
                    v-if="!invocationAndJobTerminal"
                    title="Cancel scheduling of workflow invocation"
                    tooltip
                    data-description="header cancel invocation button"
                    size="small"
                    transparent
                    color="blue"
                    :disabled="cancellingInvocation || invocationState == 'cancelling'"
                    @click="onCancel">
                    <FontAwesomeIcon :icon="faSquare" fixed-width />
                    Cancel
                </GButton>
                <WorkflowInvocationShare
                    :invocation-id="invocation.id"
                    :workflow-id="invocation.workflow_id"
                    :history-id="invocation.history_id" />
            </template>
            <template v-slot:collapsible>
                <WorkflowAnnotation
                    :workflow-id="invocation.workflow_id"
                    :invocation-create-time="invocation.create_time"
                    :history-id="invocation.history_id">
                    <template v-slot:middle-content>
                        <div class="progress-bars mx-1">
                            <ProgressBar
                                v-if="!stepCount"
                                note="Loading step state summary..."
                                :loading="true"
                                class="steps-progress" />
                            <ProgressBar
                                v-else-if="invocationState == 'cancelled'"
                                note="Invocation scheduling cancelled - expected jobs and outputs may not be generated."
                                :error-count="1"
                                class="steps-progress" />
                            <ProgressBar
                                v-else-if="invocationState == 'failed'"
                                note="Invocation scheduling failed - Galaxy administrator may have additional details in logs."
                                :error-count="1"
                                class="steps-progress" />
                            <ProgressBar
                                v-else
                                :note="stepStatesStr"
                                :total="stepCount"
                                :ok-count="stepStates.scheduled"
                                :loading="!invocationSchedulingTerminal"
                                class="steps-progress" />
                            <ProgressBar
                                v-if="stateCounts"
                                :note="jobStatesStr"
                                :total="jobCount"
                                :ok-count="stateCounts.okCount"
                                :running-count="stateCounts.runningCount"
                                :new-count="stateCounts.newCount"
                                :error-count="stateCounts.errorCount"
                                :loading="!invocationAndJobTerminal"
                                class="jobs-progress" />
                        </div>
                    </template>
                </WorkflowAnnotation>
            </template>
        </WorkflowNavigationTitle>

        <BNav v-if="props.isFullPage" pills class="mb-2 mt-2 p-2 bg-light border-bottom">
            <BNavItem title="Overview" :active="onOverviewTab" :to="`/workflows/invocations/${props.invocationId}`">
                Overview
            </BNavItem>
            <BNavItem
                title="Steps"
                :active="props.tab === 'steps'"
                :to="`/workflows/invocations/${props.invocationId}/steps`">
                Steps
            </BNavItem>
            <BNavItem
                title="Inputs"
                :active="props.tab === 'inputs'"
                :to="`/workflows/invocations/${props.invocationId}/inputs`">
                Inputs
            </BNavItem>
            <BNavItem
                title="Outputs"
                :active="props.tab === 'outputs'"
                :to="`/workflows/invocations/${props.invocationId}/outputs`">
                Outputs
            </BNavItem>
            <BNavItem
                :title="!tabsDisabled ? 'Report' : disabledTabTooltip"
                class="invocation-report-tab"
                :active="!tabsDisabled && (props.tab === 'report' || props.tab === 'reports')"
                :to="`/workflows/invocations/${props.invocationId}/report`"
                :disabled="tabsDisabled">
                Report
            </BNavItem>
            <BNavItem
                :title="!tabsDisabled ? 'Export' : disabledTabTooltip"
                class="invocation-export-tab"
                :active="!tabsDisabled && props.tab === 'export'"
                :to="`/workflows/invocations/${props.invocationId}/export`"
                :disabled="tabsDisabled">
                Export
            </BNavItem>
            <BNavItem
                title="References"
                :active="props.tab === 'references'"
                :to="`/workflows/invocations/${props.invocationId}/references`">
                References
            </BNavItem>
            <BNavItem
                title="Metrics"
                :active="props.tab === 'metrics'"
                :to="`/workflows/invocations/${props.invocationId}/metrics`">
                Metrics
            </BNavItem>
            <BNavItem
                v-if="canSubmitFeedback && stepsJobsSummary"
                title="Debug"
                class="invocation-debug-tab"
                :active="props.tab === 'debug'"
                :to="`/workflows/invocations/${props.invocationId}/debug`">
                Debug
            </BNavItem>

            <li class="ml-auto d-flex align-items-center flex-gapx-1">
                <WorkflowInvocationSearch
                    v-if="!props.tab"
                    :invocation-id="props.invocationId"
                    :workflow-id="invocation.workflow_id" />
                <BBadge v-if="tabsDisabled" v-g-tooltip.hover :title="disabledTabTooltip" variant="primary">
                    <FontAwesomeIcon :icon="faExclamation" />
                </BBadge>
                <BBadge
                    v-if="isPolling"
                    v-g-tooltip.hover
                    title="Polling for updates"
                    variant="link"
                    data-description="invocation polling indicator">
                    <FontAwesomeIcon :icon="faSpinner" spin />
                </BBadge>
                <GButton
                    v-if="!invocationAndJobTerminal"
                    tooltip
                    class="my-1"
                    title="Cancel scheduling of workflow invocation"
                    data-description="cancel invocation button"
                    size="small"
                    @click="onCancel">
                    <FontAwesomeIcon :icon="faTimes" fixed-width />
                    Cancel Workflow
                </GButton>
            </li>
        </BNav>

        <div ref="tabContent" class="mt-1 d-flex flex-column overflow-auto tab-content-container">
            <div v-if="onOverviewTab" :class="{ 'overview-tab-content': fitOverviewToTab }">
                <WorkflowInvocationOverview
                    class="invocation-overview"
                    :invocation="invocation"
                    :steps-jobs-summary="stepsJobsSummary || undefined"
                    :is-full-page="props.isFullPage"
                    :fit-to-page="fitOverviewToTab"
                    :is-subworkflow="isSubworkflow"
                    :invocation-messages="uniqueMessages" />
            </div>
            <div v-if="props.tab === 'steps'" class="steps-tab-content">
                <GAlert v-if="isSubworkflow" variant="info" show>
                    <span v-localize>Subworkflow steps are not available.</span>
                </GAlert>
                <WorkflowInvocationSteps
                    v-else-if="invocation && stepsJobsSummary"
                    :invocation="invocation"
                    :steps-jobs-summary="stepsJobsSummary"
                    :is-full-page="props.isFullPage" />
            </div>
            <WorkflowInvocationInputOutputTabs
                v-if="props.tab === 'inputs' || props.tab === 'outputs'"
                :invocation="invocation"
                :terminal="invocationAndJobTerminal"
                :tab="props.tab" />
            <div v-if="props.tab === 'report' || props.tab === 'reports'" class="steps-tab-content">
                <GAlert v-if="isSubworkflow" variant="info" show>
                    <span v-localize>Report is not available for subworkflow.</span>
                </GAlert>
                <TabsDisabledAlert
                    v-else-if="tabsDisabled"
                    :invocation-id="props.invocationId"
                    :tooltip="disabledTabTooltip" />
                <InvocationReport
                    v-else-if="props.tab === 'report'"
                    :invocation-id="invocation.id"
                    :history-id="invocation.history_id"
                    from-runtime-report />
                <HistoryPageView
                    v-else
                    :invocation-id="props.invocationId"
                    :history-id="invocation.history_id"
                    :page-id="currentViewedReportId"
                    display-only />
            </div>
            <div v-if="props.tab === 'export'">
                <TabsDisabledAlert
                    v-if="tabsDisabled"
                    :invocation-id="props.invocationId"
                    :tooltip="disabledTabTooltip" />
                <div v-else>
                    <WorkflowInvocationExportOptions :invocation-id="invocation.id" />
                </div>
            </div>
            <div v-if="props.tab === 'references'">
                <GAlert v-if="referencesUpdating" variant="warning" show>
                    <LoadingSpan message="More references may be added as the workflow progresses" />
                </GAlert>
                <CitationsList
                    :id="invocation.id"
                    :key="invocation.id"
                    source="invocations"
                    :updating="referencesUpdating" />
            </div>
            <div v-if="props.tab === 'metrics'">
                <WorkflowInvocationMetrics :invocation-id="invocation.id" :not-terminal="!invocationAndJobTerminal" />
            </div>
            <div v-if="props.tab === 'debug'">
                <GAlert v-if="!canSubmitFeedback || !stepsJobsSummary" variant="info" show>
                    <span v-localize>Debug information is not available.</span>
                </GAlert>
                <WorkflowInvocationFeedback
                    v-else
                    :invocation-id="invocation.id"
                    :steps-jobs-summary="stepsJobsSummary"
                    :invocation="invocation"
                    :invocation-messages="uniqueMessages" />
            </div>
        </div>
    </div>
    <GAlert v-else-if="errorMessage" variant="danger" show>
        {{ errorMessage }}
    </GAlert>
    <GAlert
        v-else-if="!invocationLoaded || invocationStore.isLoadingInvocation(props.invocationId)"
        variant="info"
        show>
        <LoadingSpan message="Loading invocation" />
    </GAlert>
    <GAlert v-else-if="invocationStore.getInvocationLoadError(props.invocationId)" variant="danger" show>
        {{ invocationStore.getInvocationLoadError(props.invocationId) }}
    </GAlert>
    <GAlert v-else variant="info" show>
        <span v-localize>Invocation not found.</span>
    </GAlert>
</template>

<style lang="scss">
.alert {
    height: unset !important;
}

// To show the tooltip on the disabled report tab badge
.invocation-report-tab,
.invocation-export-tab {
    .nav-link.disabled {
        background-color: #e9edf0;
    }
}
</style>

<style scoped lang="scss">
@import "@/style/scss/mixins";

.full-page {
    min-height: 400px;
}

.tab-content-container {
    flex: 1;
    min-height: 0;
}

// Overview fills the tab area; the graph and step details size themselves within it.
.overview-tab-content {
    @include fill-column;
}

.steps-tab-content {
    display: flex;
    flex-direction: column;
    height: 100%;
}

.progress-bars {
    // progress bar shrinks to fit divs on either side
    flex-grow: 1;
    flex-shrink: 1;

    .steps-progress,
    .jobs-progress {
        // truncate text in progress bars
        white-space: nowrap;
        overflow: hidden;
    }
}
</style>
