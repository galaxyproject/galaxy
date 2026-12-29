<script setup lang="ts">
import { faCheck, faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import {
    extractWorkflowByIds,
    extractWorkflowFromHistory,
    type OutputLabelHint,
    type StepLabelHint,
    type WorkflowExtractionByIdsPayload,
    type WorkflowExtractionSummary,
} from "@/api/histories";
import { fetchWorkflowExtractionSummary } from "@/api/pages";
import { useToast } from "@/composables/toast";
import { useHistoryStore } from "@/stores/historyStore";
import { errorMessageAsString } from "@/utils/simple-error";

import {
    type ExtractionRow,
    type InputStep,
    isInputStep,
    isMappedTool,
    toExtractionRow,
    type ToolStep,
} from "./WorkflowExtraction/types";

import GFormInput from "../BaseComponents/Form/GFormInput.vue";
import GButton from "../BaseComponents/GButton.vue";
import GModal from "../BaseComponents/GModal.vue";
import BreadcrumbHeading from "../Common/BreadcrumbHeading.vue";
import RenameModal from "../Common/RenameModal.vue";
import JobDetails from "../JobInformation/JobDetails.vue";
import LoadingSpan from "../LoadingSpan.vue";
import WorkflowExtractionCard from "./WorkflowExtraction/WorkflowExtractionCard.vue";
import WorkflowExtractionMessages from "./WorkflowExtraction/WorkflowExtractionMessages.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";

const props = defineProps<{
    historyId: string;
}>();

const router = useRouter();
const route = useRoute();

/** When the form is opened from a notebook, the producing subgraph of the page's
 *  referenced outputs is pre-checked instead of the default non-deleted heuristic. */
const fromPageId = computed(() => {
    const value = route.query.from_page;
    return typeof value === "string" && value ? value : null;
});

const Toast = useToast();

const historyStore = useHistoryStore();
const historyName = computed(() => historyStore.getHistoryNameById(props.historyId));

const breadcrumbItems = computed(() => [
    { title: "Histories", to: "/histories/list" },
    {
        title: historyName.value,
        to: `/histories/view?id=${props.historyId}`,
        superText: historyStore.currentHistoryId === props.historyId ? "current" : undefined,
    },
    { title: "Extract Workflow" },
]);

const loading = ref(true);
const submitting = ref(false);
const errorMessage = ref<string | null>(null);
const jobsList = ref<ExtractionRow[]>([]);
const workflowName = ref("");
const renameIndex = ref<number | null>(null);
const stepLabelIndex = ref<number | null>(null);
const outputRenameTarget = ref<{ jobIndex: number; outputIndex: number } | null>(null);
const warnings = ref<string[]>([]);
const showJobModal = ref(false);
const viewedJobId = ref<string | null>(null);

/** The job (input step) to rename based on the current `renameIndex`. */
const toRenameInput = computed(() => {
    if (renameIndex.value === null || !jobsList.value?.length) {
        return null;
    }
    const job = jobsList.value[renameIndex.value];
    if (job && isInputStep(job)) {
        return job;
    }
    return null;
});

/** The tool step to label based on the current `stepLabelIndex`. */
const toLabelStep = computed<ToolStep | null>(() => {
    if (stepLabelIndex.value === null || !jobsList.value?.length) {
        return null;
    }
    const job = jobsList.value[stepLabelIndex.value];
    if (job && job.step_type === "tool") {
        return job;
    }
    return null;
});

const toRenameOutput = computed(() => {
    const target = outputRenameTarget.value;
    if (!target || !jobsList.value?.length) {
        return null;
    }
    const job = jobsList.value[target.jobIndex];
    if (!job || job.step_type !== "tool") {
        return null;
    }
    return job.outputs[target.outputIndex] || null;
});

const submissionDisabled = computed(
    () =>
        submitting.value ||
        hasUnnamedSelectedInputs.value ||
        hasUnnamedSelectedOutputs.value ||
        hasDuplicateOutputLabels.value ||
        hasDuplicateStepLabels.value ||
        !workflowName.value.trim() ||
        hasNoSelectedSteps.value,
);

const submissionDisabledMsg = computed(() => {
    if (!workflowName.value.trim()) {
        return "Workflow name is required";
    }
    if (hasUnnamedSelectedInputs.value) {
        return "All selected inputs must have a name";
    }
    if (hasUnnamedSelectedOutputs.value) {
        return "All exposed outputs must have a label";
    }
    if (hasDuplicateOutputLabels.value) {
        return "Exposed output labels must be unique";
    }
    if (hasDuplicateStepLabels.value) {
        return "Step labels must be unique and distinct from input names";
    }
    if (hasNoSelectedSteps.value) {
        return "At least one workflow step must be selected";
    }
    return "";
});

/** Selected tool jobs partitioned by ICJ membership. Mapped jobs collapse to
 *  their implicit_collection_jobs_id (deduped); non-mapped jobs stay as job_ids. */
const selectedJobBuckets = computed<{ job_ids: string[]; implicit_collection_jobs_ids: string[] }>(() => {
    if (!jobsList.value?.length) {
        return { job_ids: [], implicit_collection_jobs_ids: [] };
    }
    const job_ids: string[] = [];
    const icj_ids: string[] = [];
    const seen_icj = new Set<string>();
    for (const job of jobsList.value) {
        if (!job.checked || job.step_type !== "tool" || !job.id) {
            continue;
        }
        if (isMappedTool(job)) {
            if (!seen_icj.has(job.implicit_collection_jobs_id)) {
                seen_icj.add(job.implicit_collection_jobs_id);
                icj_ids.push(job.implicit_collection_jobs_id);
            }
        } else {
            job_ids.push(job.id);
        }
    }
    return { job_ids, implicit_collection_jobs_ids: icj_ids };
});

/**
 * A parallel mapping for `checked` input step type encoded ids and their `newNames`.
 */
const selectedInputs = computed<
    {
        id: string;
        newName: string;
        history_content_type: "dataset" | "dataset_collection";
    }[]
>(() => {
    if (!jobsList.value?.length) {
        return [];
    }
    return jobsList.value
        .filter((job): job is InputStep => job.checked && isInputStep(job) && job.outputs.length > 0)
        .flatMap((job) =>
            job.outputs.map((output) => ({
                id: output.id,
                newName: job.newName,
                history_content_type: output.history_content_type,
            })),
        );
});

const selectedOutputLabels = computed<OutputLabelHint[]>(() => {
    if (!jobsList.value?.length) {
        return [];
    }
    const outputLabels: OutputLabelHint[] = [];
    for (const job of jobsList.value) {
        if (!job.checked || job.step_type !== "tool") {
            continue;
        }
        for (const output of job.outputs) {
            if (!output.exposed || !output.output_name) {
                continue;
            }
            const label = output.label.trim();
            if (!label) {
                continue;
            }
            outputLabels.push({
                id: output.id,
                src: output.history_content_type === "dataset" ? "hda" : "hdca",
                label,
            });
        }
    }
    return outputLabels;
});

/** Step labels for checked tool steps that carry one. Mapped steps are keyed by
 *  their ICJ id; plain tool steps by job id. Steps without a label are omitted —
 *  labeling is off by default. */
const selectedStepLabels = computed<StepLabelHint[]>(() => {
    const hints: StepLabelHint[] = [];
    for (const job of jobsList.value ?? []) {
        if (!job.checked || job.step_type !== "tool") {
            continue;
        }
        const label = job.stepLabel.trim();
        if (!label) {
            continue;
        }
        if (isMappedTool(job)) {
            hints.push({ src: "implicit_collection_jobs", id: job.implicit_collection_jobs_id, label });
        } else if (job.id) {
            hints.push({ src: "job", id: job.id, label });
        }
    }
    return hints;
});

/** No workflow steps are selected: the workflow would have no steps */
const hasNoSelectedSteps = computed(() => !jobsList.value?.some((job) => job.checked));

/** Opened from a notebook whose markdown referenced nothing that maps to an
 *  extractable step — every row loaded unchecked. Distinct from an empty history
 *  (`!jobsList.length`), which keeps its own message; here the full history is
 *  shown and the user can still check steps by hand. */
const nothingSeeded = computed(
    () => !!fromPageId.value && jobsList.value.length > 0 && !jobsList.value.some((job) => job.seeded),
);

/** For any inputs selected for inclusion as workflow steps, check if any are missing a name/label */
const hasUnnamedSelectedInputs = computed(() => {
    return selectedInputs.value.some((input) => !input.newName);
});

const hasUnnamedSelectedOutputs = computed(() => {
    return jobsList.value.some((job) => {
        if (!job.checked || job.step_type !== "tool") {
            return false;
        }
        return job.outputs.some((output) => output.exposed && Boolean(output.output_name) && !output.label.trim());
    });
});

function hasDuplicates(values: string[]): boolean {
    return new Set(values).size !== values.length;
}

/** Duplicate exposed-output labels. Normalized the same way the backend's
 *  `_sanitize_output_label` does (trim + collapse internal whitespace) so the
 *  disabled-button prediction matches the backend's 400 exactly. */
const hasDuplicateOutputLabels = computed(() => {
    const labels = selectedOutputLabels.value.map((output) => output.label.trim().replace(/\s+/g, " ").slice(0, 255));
    return hasDuplicates(labels);
});

/** Step labels share one namespace with input names on the backend. Compared
 *  RAW (no `_sanitize_output_label`-style whitespace collapse) so the prediction
 *  matches the backend's raw reject-not-sanitize rule for step labels and input
 *  names exactly. */
const hasDuplicateStepLabels = computed(() => {
    const stepLabels = selectedStepLabels.value.map((hint) => hint.label);
    const inputNames = selectedInputs.value.map((input) => input.newName);
    return hasDuplicates([...stepLabels, ...inputNames]);
});

extractWorkflow();

function getSelectedInputs(type: "dataset" | "dataset_collection"): { ids: string[]; names: string[] } {
    const inputs = selectedInputs.value.filter(
        (input) => input.history_content_type === type && Boolean(input.newName),
    );
    return {
        ids: inputs.map((input) => input.id),
        names: inputs.map((input) => input.newName),
    };
}

/** Append a numeric suffix until `desired` is unique within `taken`, then record it.
 *  Input step labels share one namespace, so the workflow's input names stay unique
 *  in the UI exactly as they will be created — the backend rejects duplicates. */
function uniqueInputLabel(desired: string, taken: Set<string>): string {
    let label = desired;
    let suffix = 2;
    while (taken.has(label)) {
        label = `${desired} (${suffix})`;
        suffix++;
    }
    taken.add(label);
    return label;
}

async function extractWorkflow() {
    try {
        const result: WorkflowExtractionSummary = fromPageId.value
            ? await fetchWorkflowExtractionSummary(fromPageId.value)
            : await extractWorkflowFromHistory(props.historyId);
        if (result.jobs) {
            const rows = result.jobs.map(toExtractionRow);
            const taken = new Set<string>();
            for (const row of rows) {
                if (isInputStep(row)) {
                    row.newName = uniqueInputLabel(row.newName, taken);
                }
            }
            jobsList.value = rows;
            if (fromPageId.value) {
                // Pre-check the producing subgraph rather than the default non-deleted heuristic.
                jobsList.value.forEach((job) => {
                    job.checked = job.seeded;
                });
            }
        }

        warnings.value = result.warnings || [];
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
    } finally {
        loading.value = false;
    }
}

function onJobRename(index: number) {
    if (!jobsList.value?.length) {
        return;
    }

    renameIndex.value = index;
}

function onJobSelect(index: number) {
    if (!jobsList.value?.length) {
        return;
    }
    const job = jobsList.value[index];
    if (job) {
        job.checked = !job.checked;
        if (!job.checked && job.step_type === "tool") {
            job.outputs.forEach((output) => {
                output.exposed = false;
            });
        }
    }
}

function onOutputToggle(jobIndex: number, outputIndex: number) {
    const job = jobsList.value[jobIndex];
    if (!job || job.step_type !== "tool" || !job.checked || job.invalid) {
        return;
    }
    const output = job.outputs[outputIndex];
    if (!output || output.deleted || !output.output_name) {
        return;
    }
    output.exposed = !output.exposed;
    if (output.exposed && !output.label.trim()) {
        output.label = output.suggested_name || output.name || output.output_name || "";
    }
}

function onOutputRename(jobIndex: number, outputIndex: number) {
    outputRenameTarget.value = { jobIndex, outputIndex };
}

function onStepLabel(index: number) {
    const job = jobsList.value[index];
    if (job && job.step_type === "tool" && job.checked && !job.invalid) {
        stepLabelIndex.value = index;
    }
}

function onStepLabelClear(index: number) {
    const job = jobsList.value[index];
    if (job && job.step_type === "tool") {
        job.stepLabel = "";
    }
}

function onViewJob(jobId: string) {
    viewedJobId.value = jobId;
    showJobModal.value = true;
}

async function renameInput(newName: string) {
    if (!jobsList.value?.length) {
        throw new Error("No jobs available to rename");
    }
    if (renameIndex.value === null) {
        throw new Error("Invalid job index");
    }

    if (!toRenameInput.value) {
        throw new Error("Job not found or is not an input");
    }

    // Instead of using the computed `toRenameInput`, we directly update the `newName` in the `jobsList`
    // to ensure reactivity and that the change is reflected in the UI immediately. Re-uniquify so
    // renaming into a collision suffixes the input just renamed rather than silently colliding.
    const taken = new Set<string>();
    jobsList.value.forEach((job, index) => {
        if (isInputStep(job) && index !== renameIndex.value) {
            taken.add(job.newName);
        }
    });
    (jobsList.value[renameIndex.value] as InputStep).newName = uniqueInputLabel(newName, taken);
}

async function renameStep(newName: string) {
    if (stepLabelIndex.value === null) {
        throw new Error("Invalid step index");
    }
    const job = jobsList.value[stepLabelIndex.value];
    if (!job || job.step_type !== "tool") {
        throw new Error("Step not found or is not a tool");
    }
    job.stepLabel = newName;
}

async function renameOutput(newName: string) {
    const target = outputRenameTarget.value;
    if (!target) {
        throw new Error("Invalid output rename target");
    }
    const job = jobsList.value[target.jobIndex];
    if (!job || job.step_type !== "tool") {
        throw new Error("Job not found or is not a tool");
    }
    const output = job.outputs[target.outputIndex];
    if (!output) {
        throw new Error("Output not found");
    }
    output.label = newName;
}

async function submitWorkflow() {
    try {
        if (submissionDisabled.value) {
            Toast.error(submissionDisabledMsg.value || "Cannot submit workflow extraction", "Submission Disabled");
            return;
        }
        errorMessage.value = null;
        submitting.value = true;

        const selectedDatasets = getSelectedInputs("dataset");
        const selectedDatasetCollections = getSelectedInputs("dataset_collection");

        const payload: WorkflowExtractionByIdsPayload = {
            workflow_name: workflowName.value.trim(),
            job_ids: selectedJobBuckets.value.job_ids,
            implicit_collection_jobs_ids: selectedJobBuckets.value.implicit_collection_jobs_ids,
            hda_ids: selectedDatasets.ids,
            hdca_ids: selectedDatasetCollections.ids,
            dataset_names: selectedDatasets.names,
            dataset_collection_names: selectedDatasetCollections.names,
        };
        if (selectedOutputLabels.value.length) {
            payload.output_labels = selectedOutputLabels.value;
        }
        if (selectedStepLabels.value.length) {
            payload.step_labels = selectedStepLabels.value;
        }
        if (fromPageId.value) {
            // Carry the notebook's markdown into the workflow as its report.
            payload.from_page_id = fromPageId.value;
        }

        const data = await extractWorkflowByIds(payload);

        Toast.success("Workflow created successfully", "Success");
        if (data.report_warnings?.length) {
            Toast.warning(data.report_warnings.join("\n"), "Some report directives were dropped");
        }

        // Open the new workflow in the editor (as the pre-26.0 extraction did): it is private, so the
        // published view only says "not published", while the editor shows the extracted steps, the
        // report carried over from a notebook and the best-practices panel to finish it off.
        router.push(`/workflows/edit?id=${data.id}`);
    } catch (error) {
        errorMessage.value = errorMessageAsString(error);
    } finally {
        submitting.value = false;
    }
}

function stepKind(job: ExtractionRow): string {
    if (isMappedTool(job)) {
        return "mapped-tool";
    }
    return job.step_type.replace("_", "-");
}
</script>

<template>
    <div class="workflow-extraction-form" data-description="workflow-extraction-form">
        <div class="workflow-extraction-header">
            <BreadcrumbHeading :items="breadcrumbItems" />

            <GAlert v-if="errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>
            <GAlert v-if="loading" variant="info" show>
                <LoadingSpan message="Extracting workflow from history" />
            </GAlert>
            <GAlert v-if="!loading && nothingSeeded" data-description="no-seed-message" variant="info" show>
                This notebook doesn't reference any outputs that map to extractable workflow steps yet. Display a
                dataset or collection in the notebook, or check steps below to build the workflow manually.
            </GAlert>
            <div v-if="!loading && jobsList.length" class="d-flex flex-column flex-gapy-1">
                <div class="workflow-extraction-actions">
                    <GFormInput
                        v-model="workflowName"
                        data-description="workflow-name-input"
                        placeholder="Please provide a name for the workflow"
                        :disabled="submitting"
                        @keydown.enter.prevent="submitWorkflow" />

                    <GButton
                        color="blue"
                        tooltip
                        data-description="create-workflow-button"
                        title="Create the extracted workflow"
                        :disabled="submissionDisabled"
                        :disabled-title="submissionDisabledMsg"
                        @click="submitWorkflow">
                        <FontAwesomeIcon :icon="submitting ? faSpinner : faCheck" :spin="submitting" fixed-width />
                        {{ submitting ? "Creating..." : "Create Workflow" }}
                    </GButton>
                </div>
                <WorkflowExtractionMessages :warnings="warnings" />
            </div>
            <GAlert
                v-if="!loading && !errorMessage && !jobsList.length"
                data-description="no-workflow-message"
                variant="info"
                show>
                No workflow could be extracted from this history.
            </GAlert>
        </div>

        <div v-if="jobsList.length" class="workflow-extraction-list">
            <WorkflowExtractionCard
                v-for="(job, index) in jobsList"
                :id="`workflow-extraction-job-${index}`"
                :key="index"
                :job="job"
                :data-step-type="job.step_type"
                :data-job-id="job.id || undefined"
                :data-icj-id="isMappedTool(job) ? job.implicit_collection_jobs_id : undefined"
                :data-input-hid="isInputStep(job) ? job.outputs[0]?.hid : undefined"
                :data-step-kind="stepKind(job)"
                @rename="onJobRename(index)"
                @toggle-output="(outputIndex: number) => onOutputToggle(index, outputIndex)"
                @rename-output="(outputIndex: number) => onOutputRename(index, outputIndex)"
                @label-step="onStepLabel(index)"
                @clear-step-label="onStepLabelClear(index)"
                @select="onJobSelect(index)"
                @view-job="onViewJob" />
        </div>

        <RenameModal
            v-if="toRenameInput"
            item-type="input"
            :name="toRenameInput.newName"
            :rename-action="renameInput"
            @close="renameIndex = null" />

        <RenameModal
            v-if="toLabelStep"
            item-type="step"
            :name="toLabelStep.stepLabel"
            :rename-action="renameStep"
            @close="stepLabelIndex = null" />

        <RenameModal
            v-if="toRenameOutput"
            item-type="output"
            :name="toRenameOutput.label"
            :rename-action="renameOutput"
            @close="outputRenameTarget = null" />

        <GModal v-model:show="showJobModal" title="View Job" fixed-height size="medium" @close="viewedJobId = null">
            <JobDetails v-if="viewedJobId" :job-id="viewedJobId" />
        </GModal>
    </div>
</template>

<style scoped lang="scss">
.workflow-extraction-form {
    display: flex;
    flex-direction: column;
    height: 100%;

    .workflow-extraction-header {
        display: flex;
        flex-direction: column;

        .workflow-extraction-actions {
            display: flex;
            align-items: center;
            gap: 0.5rem;

            input {
                width: 100%;
            }
            button {
                white-space: nowrap;
            }
        }
    }

    .workflow-extraction-list {
        flex-grow: 1;
        overflow: auto;
    }
}
</style>
