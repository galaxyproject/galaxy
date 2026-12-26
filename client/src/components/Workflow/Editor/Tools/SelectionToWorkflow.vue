<script setup lang="ts">
import { faPlus, faSitemap } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, nextTick, ref, watch } from "vue";

import type { SelectionIds } from "@/components/Workflow/Editor/Actions/workflowActions";
import type {
    InputReconnectionMap,
    OutputReconnectionMap,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import { extractSubworkflow, type PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { Toast } from "@/composables/toast";
import { useWorkflowStores } from "@/composables/workflowStores";
import { assertDefined, ensureDefined } from "@/utils/assertions";
import { withPrefix } from "@/utils/redirect";
import { errorMessageAsString } from "@/utils/simple-error";

import { useSelectionOperations } from "./useSelectionOperations";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GFormLabel from "@/components/BaseComponents/Form/GFormLabel.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import GModal from "@/components/BaseComponents/GModal.vue";
import GRadio from "@/components/BaseComponents/GRadio.vue";
import GRadioGroup from "@/components/BaseComponents/GRadioGroup.vue";
import SelectionToWorkflowReviewModal from "@/components/Workflow/Editor/Tools/SelectionToWorkflowReviewModal.vue";

const props = defineProps<{
    /** Whether the "Selection To Workflow" modal is open */
    show: boolean;
}>();

const emit = defineEmits<{
    (e: "update:show", show: boolean): void;
}>();

const { workflowId, stateStore } = useWorkflowStores();
const { copySelectionToNewWorkflow, moveSelectionToSubworkflow } = useSelectionOperations();

const workflowCreatedModal = ref<InstanceType<typeof GModal>>();

const newWorkflowURL = ref("about:blank");

async function onClickCopy() {
    const newTab = window.open("about:blank", "_blank");

    let newWF;
    try {
        newWF = await copySelectionToNewWorkflow(newWorkflowName.value);
    } catch (error) {
        newTab?.close();
        console.error(error);
        Toast.error(errorMessageAsString(error), "Failed to copy selection into a new workflow");
        return;
    }

    emit("update:show", false);

    newWorkflowURL.value = withPrefix(`/workflows/edit?id=${newWF.id}`);

    if (newTab && !newTab.closed) {
        newTab.location = newWorkflowURL.value;
        newTab.focus();
    } else {
        await nextTick();
        workflowCreatedModal.value?.showModal();
    }
}

const newWorkflowName = ref("");

function openToWorkflowModal() {
    const workflowName = stateStore.name;
    newWorkflowName.value = `Extracted from ${workflowName}`;
}

watch(
    () => props.show,
    (show) => {
        if (show) {
            openToWorkflowModal();
        }
    },
);

const reviewModal = ref<InstanceType<typeof SelectionToWorkflowReviewModal>>();

const workflowExtractionData = ref<{
    partialWorkflow: PartialWorkflow;
    inputReconnectionMap: InputReconnectionMap;
    outputReconnectionMap: OutputReconnectionMap;
    expandedSteps: Set<number>;
    movedIds: SelectionIds;
} | null>(null);

async function onClickExtract() {
    try {
        workflowExtractionData.value = await extractSubworkflow(workflowId, newWorkflowName.value);
    } catch (error) {
        console.error(error);
        Toast.error(errorMessageAsString(error), "Failed to prepare sub-workflow");
        return;
    }

    await nextTick();

    emit("update:show", false);
    workflowCreatedModal.value?.hideModal();

    reviewModal.value?.showModal();
}

function onRenameExtract(name: string) {
    assertDefined(workflowExtractionData.value);
    workflowExtractionData.value.partialWorkflow.name = name;
    newWorkflowName.value = name;
}

function onCancelExtract() {
    workflowExtractionData.value = null;
}

function onRenameInputExtract(id: number, to: string) {
    assertDefined(workflowExtractionData.value);

    const step = workflowExtractionData.value.partialWorkflow.steps[id];
    assertDefined(step);

    step.label = to;
}

function onRenameOutputExtract(id: number, name: string, to: string) {
    assertDefined(workflowExtractionData.value);

    const step = workflowExtractionData.value.partialWorkflow.steps[id];
    assertDefined(step);

    const output = step.workflow_outputs?.find((o) => o.output_name === name);
    assertDefined(output);

    output.label = to;
}

const creatingSubworkflow = ref(false);

async function onOkExtract() {
    if (creatingSubworkflow.value) {
        return;
    }
    const { partialWorkflow, inputReconnectionMap, outputReconnectionMap, movedIds } = ensureDefined(
        workflowExtractionData.value,
    );

    creatingSubworkflow.value = true;
    try {
        await moveSelectionToSubworkflow(partialWorkflow, inputReconnectionMap, outputReconnectionMap, movedIds);
        workflowExtractionData.value = null;
    } catch (error) {
        // the review stays open, so it can be retried or cancelled
        console.error(error);
        Toast.error(errorMessageAsString(error), "Failed to create sub-workflow");
    } finally {
        creatingSubworkflow.value = false;
    }
}

const workflowNameValid = computed(() => newWorkflowName.value.trim() !== "");

const toWorkflowMode = ref<"copy" | "move">("copy");

// guards the confirm button against double clicks while Copy or the sub-workflow preparation runs
const confirming = ref(false);

async function onConfirmToWorkflow() {
    if (confirming.value) {
        return;
    }
    confirming.value = true;
    try {
        if (toWorkflowMode.value === "copy") {
            await onClickCopy();
        } else {
            await onClickExtract();
        }
    } finally {
        confirming.value = false;
    }
}
</script>

<template>
    <div>
        <GModal
            id="selection-to-workflow-modal"
            :show="props.show"
            title="Selection To Workflow"
            size="small"
            footer
            @update:show="(show: boolean) => emit('update:show', show)">
            <GFormLabel
                class="mb-2"
                title="New Workflow Name"
                :state="workflowNameValid ? null : false"
                invalid-feedback="please provide a name">
                <GFormInput v-model="newWorkflowName" />
            </GFormLabel>

            <GRadioGroup
                v-model="toWorkflowMode"
                stacked
                name="selection-to-workflow-mode"
                label="What to do with the selection">
                <GRadio value="copy" data-description="selection to workflow copy">
                    <span>
                        Copy into a new workflow <FontAwesomeIcon :icon="faPlus" />
                        <small class="d-block text-muted"
                            >Creates a new workflow from the selection. Opens separately; this workflow stays
                            unchanged</small
                        >
                    </span>
                </GRadio>
                <GRadio value="move" data-description="selection to workflow move">
                    <span>
                        Move into a sub-workflow <FontAwesomeIcon :icon="faSitemap" />
                        <small class="d-block text-muted">
                            Replaces the selection here with a sub-workflow step, after a review
                        </small>
                    </span>
                </GRadio>
            </GRadioGroup>

            <template v-slot:footer>
                <GButton
                    color="blue"
                    class="float-right"
                    :disabled="!workflowNameValid || confirming"
                    data-description="selection to workflow confirm"
                    @click="onConfirmToWorkflow">
                    <FontAwesomeIcon :icon="toWorkflowMode === 'copy' ? faPlus : faSitemap" />
                    {{ toWorkflowMode === "copy" ? "Copy" : "Review Sub-Workflow..." }}
                </GButton>
            </template>
        </GModal>

        <GModal ref="workflowCreatedModal" title="New Workflow Created">
            <span> Open the new workflow <GLink :href="newWorkflowURL">here</GLink>. </span>
        </GModal>

        <SelectionToWorkflowReviewModal
            v-if="workflowExtractionData"
            ref="reviewModal"
            :workflow="workflowExtractionData.partialWorkflow"
            :workflow-name="newWorkflowName"
            :workflow-name-valid="workflowNameValid"
            :input-map="workflowExtractionData.inputReconnectionMap"
            :output-map="workflowExtractionData.outputReconnectionMap"
            :expanded-steps="workflowExtractionData.expandedSteps"
            :busy="creatingSubworkflow"
            @ok="onOkExtract"
            @rename="onRenameExtract"
            @cancel="onCancelExtract"
            @rename-input="onRenameInputExtract"
            @rename-output="onRenameOutputExtract" />
    </div>
</template>
