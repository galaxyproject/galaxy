<script setup lang="ts">
import { BCard } from "bootstrap-vue";
import { storeToRefs } from "pinia";
import { computed, onMounted, ref } from "vue";

import { GalaxyApi, type HDADetailed } from "@/api";
import { fetchDatasetDetails } from "@/api/datasets";
import type { JobDetails, JobInputSummary } from "@/api/jobs";
import { useConfig } from "@/composables/config";
import { useUserStore } from "@/stores/userStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import EmailReportForm from "../Common/EmailReportForm.vue";
import LoadingSpan from "../LoadingSpan.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import DatasetErrorDetails from "@/components/DatasetInformation/DatasetErrorDetails.vue";
import GalaxyWizard from "@/components/GalaxyWizard.vue";

interface Props {
    datasetId: string;
}

const props = defineProps<Props>();

const userStore = useUserStore();
const { isAnonymous } = storeToRefs(userStore);

const { config, isConfigLoaded } = useConfig();

const jobLoading = ref(true);
const errorMessage = ref("");
const datasetLoading = ref(false);
const jobDetails = ref<JobDetails>();
const jobProblems = ref<JobInputSummary>();
const dataset = ref<HDADetailed>();
const historyName = ref<string>();

const showWizard = computed(() => isConfigLoaded.value && config.value?.llm_api_configured && !isAnonymous.value);

async function getDatasetDetails() {
    datasetLoading.value = true;
    try {
        const data = await fetchDatasetDetails({ id: props.datasetId });
        dataset.value = data;
    } catch (e) {
        errorMessage.value = errorMessageAsString(e) || "Unable to fetch available dataset details.";
    } finally {
        datasetLoading.value = false;
    }
}

async function getHistoryName(historyId: string) {
    const { data } = await GalaxyApi().GET("/api/histories/{history_id}", {
        params: { path: { history_id: historyId } },
    });
    historyName.value = data?.name;
}

async function getJobDetails(jobId: string) {
    jobLoading.value = true;
    try {
        const { data, error } = await GalaxyApi().GET("/api/jobs/{job_id}", {
            params: {
                path: { job_id: jobId },
                query: { full: true },
            },
        });

        if (error) {
            errorMessage.value = errorMessageAsString(error) || "Unable to fetch job details.";
            return;
        }

        jobDetails.value = data;
    } finally {
        jobLoading.value = false;
    }
}

async function getJobProblems(jobId: string) {
    const { data, error } = await GalaxyApi().GET("/api/jobs/{job_id}/common_problems", {
        params: {
            path: { job_id: jobId },
        },
    });
    if (error) {
        errorMessage.value = errorMessageAsString(error) || "Unable to fetch job problems.";
        return;
    }
    jobProblems.value = data;
}

async function submit(message: string): Promise<string[][] | undefined> {
    if (!dataset.value) {
        errorMessage.value = "No dataset found.";
        return;
    }

    const { data, error } = await GalaxyApi().POST("/api/jobs/{job_id}/error", {
        params: {
            path: { job_id: dataset.value.creating_job },
        },
        body: {
            dataset_id: dataset.value.id,
            message: message,
            email: jobDetails.value?.user_email,
        },
    });

    if (error) {
        errorMessage.value = errorMessageAsString(error);
        return;
    }

    return data.messages;
}

function onMissingJobId() {
    errorMessage.value = "No job ID found for this dataset.";
}

onMounted(async () => {
    await getDatasetDetails();

    const creatingJobId = dataset.value?.creating_job;
    if (!creatingJobId) {
        onMissingJobId();
        return;
    }
    if (dataset.value?.history_id) {
        getHistoryName(dataset.value.history_id).catch(() => {
            // The history may be inaccessible even when its dataset is accessible.
        });
    }

    await getJobDetails(creatingJobId);
    await getJobProblems(creatingJobId);
});
</script>

<template>
    <div>
        <GAlert v-if="errorMessage" variant="danger" show>
            <h2 class="alert-heading h-sm">Failed to access Dataset details.</h2>
            {{ errorMessage }}
        </GAlert>

        <GAlert v-if="datasetLoading || jobLoading" variant="info" show>
            <LoadingSpan :message="localize('Loading dataset error details')" />
        </GAlert>

        <div v-else-if="!datasetLoading && !jobLoading && dataset && jobDetails">
            <div class="page-container edit-attr">
                <div class="response-message"></div>
            </div>

            <h3 class="h-lg">Dataset Error Report</h3>

            <p>
                An error occurred while running the tool
                <b id="dataset-error-tool-id" class="text-break">{{ jobDetails.tool_id }}</b
                >.
            </p>
            <p v-if="dataset.name" id="dataset-error-context">
                Output dataset <b class="text-break">{{ dataset.name }}</b>
                <template v-if="dataset.history_id">
                    in history <b class="text-break">{{ historyName ?? dataset.history_id }}</b
                    >.
                </template>
            </p>
            <template v-if="showWizard">
                <h4 class="mb-3 h-md">Possible Causes</h4>
                <p>
                    <span>
                        We can use AI to analyze the issue and suggest possible fixes. Please note that the diagnosis
                        may not always be accurate.
                    </span>
                </p>
                <BCard v-if="'tool_stderr' in jobDetails" class="mb-2" data-description="galaxy wizard card">
                    <GalaxyWizard
                        view="error"
                        :query="jobDetails.tool_stderr ?? ''"
                        context="tool_error"
                        :job-id="jobDetails.id" />
                </BCard>
            </template>

            <span v-if="'tool_stderr' in jobDetails">
                <DatasetErrorDetails
                    :tool-stderr="jobDetails.tool_stderr ?? undefined"
                    :job-stderr="jobDetails.job_stderr ?? undefined"
                    :job-messages="jobDetails.job_messages" />
            </span>

            <div v-if="jobProblems && (jobProblems.has_duplicate_inputs || jobProblems.has_empty_inputs)">
                <h4 class="common_problems mt-3 h-md">Detected Common Potential Problems</h4>

                <p v-if="jobProblems.has_empty_inputs" id="dataset-error-has-empty-inputs">
                    The tool was started with one or more empty input datasets. This frequently results in tool errors
                    due to problematic input choices.
                </p>

                <p v-if="jobProblems.has_duplicate_inputs" id="dataset-error-has-duplicate-inputs">
                    The tool was started with one or more duplicate input datasets. This frequently results in tool
                    errors due to problematic input choices.
                </p>
            </div>

            <h4 class="mt-3 h-md">Troubleshooting</h4>

            <p>
                There are a number of helpful resources to self diagnose and correct problems.
                <br />
                Start here:
                <b>
                    <a
                        href="https://training.galaxyproject.org/training-material/faqs/galaxy/analysis_troubleshooting.html"
                        target="_blank">
                        My job ended with an error. What can I do?
                    </a>
                </b>
            </p>

            <EmailReportForm :submit="submit" />
        </div>
    </div>
</template>
