<script setup lang="ts">
import { faTimesCircle } from "@fortawesome/free-regular-svg-icons";
import { faInfoCircle, faWrench } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import axios from "axios";
import { computed, nextTick, onBeforeUnmount, onUnmounted, ref, watch, watchEffect } from "vue";

import type { WorkflowInvocationElementView } from "@/api/invocations";
import type { WorkflowStepTyped } from "@/api/workflows";
import { useDatatypesMapper } from "@/composables/datatypesMapper";
import { type StepTab, useInvocationSelection } from "@/composables/invocationSelection";
import { type GraphStep, LOOP_ENDED_INVOCATION_STATES } from "@/composables/useInvocationGraph";
import { getAppRoot } from "@/onload/loadConfig";
import { useInvocationStore } from "@/stores/invocationStore";

import Heading from "../Common/Heading.vue";
import JobStep from "./JobStep.vue";
import ParameterStep from "./ParameterStep.vue";
import SubworkflowAlert from "./SubworkflowAlert.vue";
import WorkflowInvocationStepHeader from "./WorkflowInvocationStepHeader.vue";
import WorkflowLoopIterations from "./WorkflowLoopIterations.vue";
import WorkflowStepTitle from "./WorkflowStepTitle.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GTab from "@/components/BaseComponents/GTab.vue";
import GTabs from "@/components/BaseComponents/GTabs.vue";
import GenericHistoryItem from "@/components/History/Content/GenericItem.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import FormDefault from "@/components/Workflow/Editor/Forms/FormDefault.vue";
import FormTool from "@/components/Workflow/Editor/Forms/FormTool.vue";

const TERMINAL_JOB_STATES = ["ok", "error", "deleted", "paused"];

const props = defineProps<{
    /** The invocation the step belongs to */
    invocation: WorkflowInvocationElementView;
    /** The workflow step being displayed */
    workflowStep: WorkflowStepTyped;
    /** The invocation graph step being displayed (if any) */
    graphStep?: GraphStep;
    /** Whether the step details are expanded (if undefined, component manages expansion state) */
    expanded?: boolean;
    /** Whether the step is being displayed in the graph view (affects styling) */
    inGraphView?: boolean;
}>();

const emit = defineEmits<{
    (e: "update:expanded", value: boolean): void;
    (e: "select"): void;
}>();

const invocationStore = useInvocationStore();
const { datatypes } = useDatatypesMapper();

const selection = useInvocationSelection();
const localTab = ref<StepTab>();
const localExpanded = ref(Boolean(props.expanded));
const stepConfigData = ref<Record<string, any> | null>(null);
const loadingStepConfig = ref(false);
const stepFetchInterval = ref<any>(undefined);

const computedExpanded = computed({
    get() {
        return props.expanded === undefined ? localExpanded.value : props.expanded;
    },
    set(value) {
        if (props.expanded === undefined) {
            localExpanded.value = value;
        } else {
            emit("update:expanded", value);
        }
    },
});

const workflowStepType = computed(() => props.workflowStep.type);

const invocationInput = computed(() => props.invocation.inputs[props.workflowStep.id]);

const invocationStep = computed(() =>
    props.invocation.steps.find((step) => step.order_index === props.workflowStep.id),
);

const invocationStepId = computed(() => invocationStep.value?.id);

const stepDetails = computed(() =>
    invocationStepId.value ? invocationStore.getInvocationStepById(invocationStepId.value) : null,
);

const hasOutputDatasets = computed(() => stepDetails.value && Object.values(stepDetails.value.outputs).length > 0);
const hasOutputCollections = computed(
    () => stepDetails.value && Object.values(stepDetails.value.output_collections).length > 0,
);

const isReady = computed(() => props.invocation.steps.length > 0);

const loading = computed(() => {
    if (!isReady.value || !invocationStepId.value) {
        return true;
    }
    if (!stepDetails.value && invocationStep.value) {
        return invocationStore.isLoadingInvocationStep(invocationStepId.value);
    }
    return false;
});

const paramInput = computed(() => {
    if (stepDetails.value) {
        return Object.values(props.invocation.input_step_parameters).find(
            (param) => param.workflow_step_id === stepDetails.value?.workflow_step_id,
        );
    }
    return undefined;
});

/** The iterations of a loop step, as of the invocation's own state, which tells whether the loop can still go on */
const iterations = computed(() => invocationStep.value?.iterations ?? []);

/** Whether the server is done with the invocation; while it is cancelling, a pass under way may still end the loop */
const invocationEnded = computed(
    () => LOOP_ENDED_INVOCATION_STATES.includes(props.invocation.state) && props.invocation.state !== "cancelling",
);

/** The invocation step whose details were last fetched after the invocation ended, so they no longer change */
const finalDetailsStepId = ref<string>();

/** Whether the step has a terminal state or jobs.
 *
 * If null, step state is unknown (e.g. step details not loaded yet) and we
 * do not poll. If false, we poll until it becomes terminal (true).
 */
const stepIsTerminal = computed<boolean | null>(() => {
    if (!stepDetails.value || !stepDetails.value.state) {
        return null;
    }
    const isTerminal =
        ["scheduled", "cancelled", "failed", "completed"].includes(stepDetails.value.state) &&
        stepDetails.value.jobs.every((job) => TERMINAL_JOB_STATES.includes(job.state));
    // A loop step that fails stays new, but does not change once the invocation has ended. The invocation is
    // polled separately, so a step that looks new may only be from before that.
    const isEndedLoop = iterations.value.length > 0 && invocationEnded.value;
    return isTerminal || (isEndedLoop && finalDetailsStepId.value === invocationStepId.value);
});

watch(
    () => stepIsTerminal.value,
    (newVal) => {
        if (newVal === false) {
            pollStepUntilTerminal();
        }
    },
    { immediate: true },
);

async function pollStepUntilTerminal() {
    const stepId = invocationStepId.value;
    if (!stepIsTerminal.value && stepId) {
        const endedBeforeFetch = invocationEnded.value;
        const details = await invocationStore.fetchInvocationStepById({ id: stepId });
        finalDetailsStepId.value = details && endedBeforeFetch ? stepId : undefined;
        stepFetchInterval.value = setTimeout(pollStepUntilTerminal, 3000);
    }
}

const availableTabs = computed<StepTab[]>(() => [
    ...(workflowStepType.value === "tool" ? ["jobs" as const] : []),
    ...(hasOutputDatasets.value || hasOutputCollections.value ? ["outputs" as const] : []),
    "config",
]);
let rebuildingTabs = false;
let disposing = false;
onBeforeUnmount(() => {
    disposing = true;
});
watch(
    availableTabs,
    async (tabs, previous) => {
        if (tabs.join(",") !== previous.join(",")) {
            rebuildingTabs = true;
            await nextTick();
            rebuildingTabs = false;
        }
    },
    { flush: "pre" },
);

const selectedTab = computed({
    get: () => {
        const requested =
            selection?.stepIndex.value === props.workflowStep.id ? selection.stepTab.value : localTab.value;
        const index = requested ? availableTabs.value.indexOf(requested) : -1;
        return index >= 0 ? index : 0;
    },
    set: (index: number) => {
        // GTabs emits index adjustments while its children unregister.
        if (disposing || rebuildingTabs || !computedExpanded.value) {
            return;
        }
        const tab = availableTabs.value[index];
        localTab.value = tab;
        if (selection) {
            emit("select");
            selection.stepIndex.value = props.workflowStep.id;
            selection.stepTab.value = tab;
            if (tab !== "jobs") {
                selection.job.value = undefined;
            }
            if (tab !== "outputs") {
                selection.output.value = undefined;
            }
        }
    },
});
watch(
    [selectedTab, computedExpanded, stepDetails],
    () => {
        if (computedExpanded.value && stepDetails.value && availableTabs.value[selectedTab.value] === "config") {
            void fetchStepConfig();
        }
    },
    { immediate: true },
);
// A terminal step won't gain jobs or outputs, so drop link targets it can't show.
watchEffect(() => {
    const details = stepDetails.value;
    if (!selection || selection.stepIndex.value !== props.workflowStep.id || !details || !stepIsTerminal.value) {
        return;
    }
    if (selection.stepTab.value && !availableTabs.value.includes(selection.stepTab.value)) {
        selection.stepTab.value = undefined;
    }
    if (selection.job.value && !details.jobs.some((job) => job.id === selection.job.value)) {
        selection.job.value = undefined;
    }
    const output = selection.output.value;
    if (output && !(output in details.outputs) && !(output in details.output_collections)) {
        selection.output.value = undefined;
    }
});

const jobsTabIcon = computed(() =>
    hasOutputDatasets.value || hasOutputCollections.value ? faInfoCircle : faTimesCircle,
);

const jobsTabTitle = computed(() => {
    if (hasOutputDatasets.value || hasOutputCollections.value) {
        if (stepDetails.value?.jobs && stepDetails.value.jobs.length > 1) {
            return "Jobs (Click on any job to view its details)";
        } else if (stepDetails.value?.jobs?.length === 1) {
            return "Job";
        }
    }
    return "No jobs";
});

const activeStepWithConfig = computed(() => {
    // graphStep is the full editor-format step (already has config_form with correct values)
    if (props.graphStep?.config_form) {
        return props.graphStep as any;
    }
    // If the graphStep doesn't have config_form, we may be able to get it from stepConfigData (fetched when user clicks on Step Config tab)
    if (!stepConfigData.value) {
        return null;
    }
    const step = props.graphStep ?? (props.workflowStep as any);
    return {
        ...step,
        config_form: stepConfigData.value.config_form,
        inputs: stepConfigData.value.inputs ?? step.inputs,
        outputs: stepConfigData.value.outputs ?? step.outputs,
    } as any;
});

async function fetchStepConfig() {
    // graphStep already has config_form — no fetch needed
    if (props.graphStep?.config_form || stepConfigData.value || loadingStepConfig.value) {
        return;
    }
    loadingStepConfig.value = true;
    try {
        const step = props.graphStep ?? props.workflowStep;
        const { data } = await axios.post(`${getAppRoot()}api/workflows/build_module`, {
            type: step.type,
            content_id: "content_id" in step ? step.content_id : step.tool_id,
            tool_state: "tool_state" in step ? step.tool_state : {},
        });
        stepConfigData.value = data;
    } finally {
        loadingStepConfig.value = false;
    }
}

function selectOutput(name: string, expanded: boolean) {
    if (
        selection &&
        (expanded || (selection.stepIndex.value === props.workflowStep.id && selection.output.value === name))
    ) {
        emit("select");
        selection.stepIndex.value = props.workflowStep.id;
        selection.stepTab.value = "outputs";
        selection.job.value = undefined;
        selection.output.value = expanded ? name : undefined;
    }
}

function toggleStep() {
    computedExpanded.value = !computedExpanded.value;
}

onUnmounted(() => {
    if (stepFetchInterval.value) {
        clearTimeout(stepFetchInterval.value);
    }
});
</script>

<template>
    <div class="d-flex" :data-step="props.workflowStep.id">
        <div :class="{ 'ui-portlet-section': !inGraphView }" style="width: 100%">
            <div
                v-if="!inGraphView"
                class="portlet-header portlet-operations cursor-pointer"
                :class="graphStep?.headerClass"
                role="button"
                tabindex="0"
                @keyup.enter="toggleStep"
                @click="toggleStep">
                <WorkflowInvocationStepHeader
                    :workflow-step="props.workflowStep"
                    :graph-step="graphStep"
                    :invocation-step="invocationStep"
                    can-expand
                    :expanded="computedExpanded" />
            </div>

            <div v-if="computedExpanded" class="portlet-content">
                <div
                    v-if="props.workflowStep.annotation"
                    class="mb-2 bg-light rounded p-2"
                    :class="{ 'mt-2': !props.inGraphView }">
                    {{ props.workflowStep.annotation }}
                </div>

                <div v-if="isReady && invocationStepId !== undefined">
                    <div style="min-width: 1">
                        <GAlert v-if="loading" variant="info" show>
                            <LoadingSpan message="Loading invocation step details" />
                        </GAlert>

                        <GAlert v-else-if="!stepDetails" variant="info" show> Unable to load step details. </GAlert>

                        <div v-else>
                            <ParameterStep
                                v-if="workflowStepType === 'parameter_input'"
                                :parameters="paramInput ? [paramInput] : []" />

                            <template
                                v-else-if="
                                    workflowStepType === 'data_input' || workflowStepType === 'data_collection_input'
                                ">
                                <GenericHistoryItem
                                    v-if="invocationInput && invocationInput.id"
                                    :item-id="invocationInput.id"
                                    :item-src="invocationInput.src" />
                            </template>

                            <div v-else>
                                <div v-if="workflowStepType === 'subworkflow'">
                                    <div v-if="!stepDetails.subworkflow_invocation_id">
                                        Workflow invocation for this step is not yet scheduled.
                                        <template v-if="props.workflowStep">
                                            <div class="mt-1">This step consumes outputs from these steps:</div>
                                            <ul>
                                                <li
                                                    v-for="stepInput in Object.values(props.workflowStep.input_steps)"
                                                    :key="stepInput.source_step">
                                                    <WorkflowStepTitle
                                                        :invocation-step="
                                                            props.invocation.steps.find(
                                                                (step) => step.order_index === stepInput.source_step,
                                                            )
                                                        "
                                                        :workflow-step="props.workflowStep" />
                                                </li>
                                            </ul>
                                        </template>
                                    </div>

                                    <WorkflowLoopIterations
                                        v-else-if="iterations.length"
                                        :iterations="iterations"
                                        :invocation-state="props.invocation.state" />

                                    <SubworkflowAlert v-else :invocation-id="stepDetails.subworkflow_invocation_id" />
                                </div>

                                <GTabs :key="availableTabs.join(',')" v-model="selectedTab" justified>
                                    <GTab v-if="workflowStepType === 'tool'" class="portlet-body" style="width: 100%">
                                        <template v-slot:title>
                                            <FontAwesomeIcon :icon="jobsTabIcon" />
                                            <span v-localize>{{ jobsTabTitle }}</span>
                                        </template>

                                        <div class="invocation-step-job-details">
                                            <JobStep
                                                v-if="stepDetails.jobs?.length"
                                                class="mt-1"
                                                :jobs="stepDetails.jobs"
                                                :step-index="props.workflowStep.id"
                                                :invocation-id="props.invocation.id"
                                                @select="emit('select')" />
                                            <GAlert v-else v-localize variant="info" show>This step has no jobs</GAlert>
                                        </div>
                                    </GTab>

                                    <GTab
                                        v-if="hasOutputDatasets || hasOutputCollections"
                                        title="Outputs"
                                        title-item-class="invocation-step-outputs-tab">
                                        <div v-if="hasOutputDatasets" class="invocation-step-output-details">
                                            <Heading v-if="hasOutputCollections" size="md" separator>
                                                Output Datasets
                                            </Heading>
                                            <div v-for="(value, name) in stepDetails.outputs" :key="value.id">
                                                <b>{{ name }}</b>
                                                <GenericHistoryItem
                                                    :item-id="value.id"
                                                    :item-src="value.src"
                                                    :expanded="
                                                        selection?.stepIndex.value === props.workflowStep.id &&
                                                        selection.output.value === name
                                                            ? true
                                                            : undefined
                                                    "
                                                    scroll-on-expand
                                                    @update:expanded="selectOutput(String(name), $event)" />
                                            </div>
                                        </div>

                                        <div
                                            v-if="hasOutputCollections"
                                            class="invocation-step-output-collection-details">
                                            <Heading v-if="hasOutputDatasets" size="md" separator>
                                                Output Dataset Collections
                                            </Heading>
                                            <div
                                                v-for="(value, name) in stepDetails.output_collections"
                                                :key="value.id">
                                                <b>{{ name }}</b>
                                                <GenericHistoryItem
                                                    :item-id="value.id"
                                                    :item-src="value.src"
                                                    :expanded="
                                                        selection?.stepIndex.value === props.workflowStep.id &&
                                                        selection.output.value === name
                                                            ? true
                                                            : undefined
                                                    "
                                                    scroll-on-expand
                                                    @update:expanded="selectOutput(String(name), $event)" />
                                            </div>
                                        </div>
                                    </GTab>

                                    <GTab
                                        :class="{ 'invocation-view-step-config': props.inGraphView }"
                                        title-item-class="invocation-step-config-tab"
                                        lazy>
                                        <template v-slot:title>
                                            <FontAwesomeIcon :icon="faWrench" />
                                            <span v-localize>Step Config</span>
                                        </template>
                                        <GAlert v-if="loadingStepConfig" show>
                                            <LoadingSpan message="Loading step configuration" />
                                        </GAlert>
                                        <fieldset v-else-if="activeStepWithConfig" disabled>
                                            <FormTool
                                                v-if="workflowStepType === 'tool'"
                                                :class="{ 'overflow-x-hidden': props.inGraphView }"
                                                :step="activeStepWithConfig"
                                                :datatypes="datatypes" />
                                            <FormDefault v-else :step="activeStepWithConfig" :datatypes="datatypes" />
                                        </fieldset>
                                    </GTab>
                                </GTabs>
                            </div>
                        </div>
                    </div>
                </div>

                <LoadingSpan
                    v-else
                    :message="`This invocation has not been scheduled yet, step information is unavailable`">
                    <!-- Probably a subworkflow invocation, could walk back to parent and show
                         why step is not scheduled, but that's not necessary for a first pass, I think
                    -->
                </LoadingSpan>
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
.portlet-header {
    &:hover {
        opacity: 0.8;
    }
}

.invocation-view-step-config {
    :deep(.tool-header) {
        position: unset;
    }
    :deep(.ui-form-header-underlay) {
        display: none;
    }
}
</style>
