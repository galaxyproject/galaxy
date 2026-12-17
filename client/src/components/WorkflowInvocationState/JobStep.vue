<script setup lang="ts">
import { computed, ref, watch } from "vue";

import type { JobBaseModel, JobState } from "@/api/jobs";
import { useInvocationSelection } from "@/composables/invocationSelection";
import { statePlaceholders } from "@/composables/useInvocationGraph";

import GButton from "../BaseComponents/GButton.vue";
import GPagination from "../BaseComponents/GPagination.vue";
import JobDetailsDisplayed from "../JobInformation/JobDetails.vue";
import InvocationStepStateDisplay from "./InvocationStepStateDisplay.vue";
import JobStepJobs from "./JobStepJobs.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";

const PER_PAGE = 10;

const props = defineProps<{
    jobs: JobBaseModel[];
    invocationId: string;
    stepIndex?: number;
}>();

const emit = defineEmits<{ (e: "select"): void }>();

const selection = useInvocationSelection();
const selectedJob = computed(() =>
    selection && selection.stepIndex.value === props.stepIndex ? selection.job.value : undefined,
);
function selectJob(id: string | undefined) {
    if (
        selection &&
        props.stepIndex !== undefined &&
        (id !== undefined || selection.stepIndex.value === props.stepIndex)
    ) {
        emit("select");
        // Switching cards clears the old card's subordinate selection first.
        selection.stepIndex.value = props.stepIndex;
        selection.stepTab.value = "jobs";
        selection.output.value = undefined;
        selection.job.value = id;
    }
}

function filterState(state: JobState) {
    currentState.value = state;
    if (selection && selection.stepIndex.value === props.stepIndex) {
        selection.job.value = undefined;
    }
}

const firstJob = computed(() => props.jobs[0]);
const jobCount = computed(() => props.jobs.length);

/** Jobs grouped by their state */
const jobsByState = computed(() => {
    const jobsMap: { [key: string]: JobBaseModel[] } = {};
    props.jobs.forEach((job) => {
        if (!jobsMap[job.state]) {
            jobsMap[job.state] = [];
        }
        jobsMap[job.state]?.push(job);
    });
    return jobsMap as Record<JobState, JobBaseModel[]>;
});

/** Jobs in the currently selected state */
const currentStateJobs = computed(() => {
    if (!currentState.value || !jobsByState.value[currentState.value]) {
        return [];
    }
    return jobsByState.value[currentState.value].slice().sort((a, b) => {
        const compare = new Date(a.update_time).getTime() - new Date(b.update_time).getTime();

        return sortDesc.value ? -compare : compare;
    });
});

/** Currently selected/filtered job state */
const currentState = ref<JobState | null>(firstJob.value?.state || null);

const currentPage = ref(1);
const sortDesc = ref(true);

watch(
    () => currentState.value,
    () => {
        currentPage.value = 1;
    },
    { flush: "sync" },
);

watch(
    [selectedJob, () => props.jobs],
    () => {
        const job = props.jobs.find((job) => job.id === selectedJob.value);
        if (job) {
            currentState.value = job.state;
        }
    },
    { immediate: true },
);

// For a running workflow, if the available states change, ensure the current state is still valid
watch(
    () => Object.keys(jobsByState.value),
    (newStates) => {
        if (currentState.value && !newStates.includes(currentState.value)) {
            currentState.value = (newStates[0] as JobState) || null;
        }
    },
);
</script>

<template>
    <GAlert v-if="!jobCount" variant="info" show> No jobs found for this step. </GAlert>
    <div v-else-if="jobCount === 1 && firstJob">
        <JobDetailsDisplayed :job-id="firstJob.id" :invocation-id="props.invocationId" />
    </div>
    <div v-else>
        <div class="mb-2 p-2 d-flex justify-content-between align-items-center flex-wrap">
            <nav class="d-flex flex-gapx-1">
                <GButton
                    v-for="(stateJobs, state) in jobsByState"
                    :key="state"
                    outline
                    data-description="invocation job state filter"
                    :data-state="state"
                    color="blue"
                    :title="`Click to view ${statePlaceholders[state] || state} jobs`"
                    :pressed="currentState === state"
                    @click="filterState(state)">
                    <InvocationStepStateDisplay :state="state" :job-count="stateJobs.length" />
                </GButton>
            </nav>

            <div>
                <GPagination
                    v-if="currentState && jobsByState[currentState].length > PER_PAGE"
                    v-model="currentPage"
                    align="center"
                    class="m-0"
                    size="small"
                    :per-page="PER_PAGE"
                    :total-rows="jobsByState[currentState].length" />
            </div>
        </div>

        <GAlert v-if="!currentState" variant="info" show> Please select a job state to view jobs. </GAlert>
        <JobStepJobs
            v-else
            v-model:current-page="currentPage"
            v-model:sort-desc="sortDesc"
            :jobs="currentStateJobs"
            :invocation-id="props.invocationId"
            :per-page="PER_PAGE"
            :selected-job="selectedJob"
            :selection-enabled="Boolean(selection)"
            @select-job="selectJob" />
    </div>
</template>
