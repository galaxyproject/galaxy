<script setup lang="ts">
import { faFile, faFolder } from "@fortawesome/free-regular-svg-icons";
import { faPencilAlt } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, onMounted, ref } from "vue";

import { isWorkflowInput } from "@/components/Workflow/constants";
import type {
    InputReconnectionMap,
    OutputReconnectionMap,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import type { PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { getWorkflowInputs } from "@/components/Workflow/Editor/modules/inputs";
import { onAllInputs } from "@/components/Workflow/Editor/modules/onAllInputs";
import WorkflowIcons from "@/components/Workflow/icons";
import { useUid } from "@/composables/utils/uid";
import type { Step } from "@/stores/workflowStepStore";
import { assertDefined } from "@/utils/assertions";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GFormLabel from "@/components/BaseComponents/Form/GFormLabel.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GModal from "@/components/BaseComponents/GModal.vue";
import GTooltip from "@/components/BaseComponents/GTooltip.vue";
import Heading from "@/components/Common/Heading.vue";

const props = defineProps<{
    workflow: PartialWorkflow;
    workflowName: string;
    workflowNameValid: boolean;
    inputMap: InputReconnectionMap;
    outputMap: OutputReconnectionMap;
    expandedSteps: Set<number>;
    /** The sub-workflow is being created; the modal stays open and locked, which keeps the canvas uneditable */
    busy?: boolean;
}>();

const emit = defineEmits<{
    (e: "rename", name: string): void;
    (e: "renameInput", id: number, to: string): void;
    (e: "renameOutput", id: number, name: string, to: string): void;
    (e: "ok"): void;
    (e: "cancel"): void;
}>();

const connections = computed(() => {
    const connectionArray: Array<{
        from: number;
        to: number;
        inputName: string;
    }> = [];
    Object.values(props.workflow.steps).forEach((step) =>
        onAllInputs(step, (connection, name) =>
            connectionArray.push({ from: connection.id, to: step.id, inputName: name }),
        ),
    );

    return connectionArray;
});

const inputs = computed(() => {
    const steps = Object.values(props.workflow.steps);
    const inputSteps = steps.filter((step) => isWorkflowInput(step.type));

    const generatedInputs = new Set(props.inputMap.map((input) => input.stepId));

    const inputStepSummaries = inputSteps.map((step) => {
        return {
            step,
            label: step.label ?? step.name,
            kind: getInputTypePretty(step),
            connectedTo: connections.value.filter((connection) => connection.from === step.id),
            generated: generatedInputs.has(step.id),
        };
    });

    return inputStepSummaries;
});

const allInputLabels = computed(() => inputs.value.map((input) => input.label));

// step labels must be unique across the whole sub-workflow, so inputs can't reuse a tool step's label either
const toolStepLabels = computed(
    () =>
        new Set(
            Object.values(props.workflow.steps).flatMap((step) =>
                !isWorkflowInput(step.type) && step.label ? [step.label] : [],
            ),
        ),
);

function inputLabelValid(label: string) {
    return (
        label.trim() !== "" &&
        allInputLabels.value.indexOf(label) === allInputLabels.value.lastIndexOf(label) &&
        !toolStepLabels.value.has(label)
    );
}

const outputs = computed(() => {
    const steps = Object.values(props.workflow.steps);

    // Only outputs this conversion labelled; an output the user labelled keeps no badge
    const generatedOutputs = new Set(
        props.outputMap
            .filter((output) => output.generated)
            .map((output) => `${output.stepId}:${output.internalOutputName}`),
    );

    const outputSummaries = steps.flatMap((step) => {
        if (!step.workflow_outputs || step.workflow_outputs.length === 0) {
            return [];
        }

        const outputs = step.workflow_outputs.map((output) => {
            return {
                step,
                label: output.label ?? output.output_name,
                name: output.output_name,
                kind: getOutputTypePretty(step, output.output_name),
                generated: generatedOutputs.has(`${step.id}:${output.output_name}`),
            };
        });

        return outputs;
    });

    return outputSummaries;
});

const allOutputLabels = computed(() => outputs.value.map((output) => output.label));

function outputLabelValid(label: string) {
    return label.trim() !== "" && allOutputLabels.value.indexOf(label) === allOutputLabels.value.lastIndexOf(label);
}

/** The output's name and icon, worded like the Inputs panel's entries */
function getOutputTypePretty(step: Step, name: string) {
    const output = step.outputs.find((output) => output.name === name);

    assertDefined(output);

    if ("collection" in output && output.collection) {
        return { title: "Output Dataset Collection", icon: faFolder };
    }

    if ("type" in output && output.type && output.type !== "data") {
        const typeName = output.type.charAt(0).toUpperCase() + output.type.slice(1);
        return { title: `${typeName} Output`, icon: faPencilAlt };
    }

    return { title: "Output Dataset", icon: faFile };
}

const workflowInputTypes = getWorkflowInputs();

/** The input's name and icon as the editor's Inputs panel shows them; parameter inputs are told apart by type */
function getInputTypePretty(step: Step) {
    const outputType = step.outputs[0] && "type" in step.outputs[0] ? step.outputs[0].type : undefined;
    const matches = workflowInputTypes.filter((input) => input.moduleId === step.type);
    const match = matches.find((input) => input.stateOverwrites?.parameter_type === outputType) ?? matches[0];
    return { title: match?.title ?? step.name, icon: match?.icon ?? faFile };
}

function isStepGenerated(step: Step) {
    const input = inputs.value.find((input) => input.step.id === step.id);

    if (input && input.generated) {
        return true;
    }
}

function isStepExpanded(step: Step) {
    return props.expandedSteps.has(step.id);
}

// mounted on demand, so open via `show`; GModal's initial `show=false` would close a dialog opened directly
const visible = ref(false);

// the badges' tooltips render inline, inside the dialog, and find their badge by id once it is rendered
const badgeUid = useUid("selection-review-badge-");
const rendered = ref(false);
onMounted(() => (rendered.value = true));

function badgeId(key: string) {
    return `${badgeUid.value}-${key}`;
}

function badgeElement(key: string) {
    return rendered.value ? document.getElementById(badgeId(key)) : null;
}

const canCreate = computed(
    () =>
        props.workflowNameValid &&
        allInputLabels.value.every(inputLabelValid) &&
        allOutputLabels.value.every(outputLabelValid),
);

function showModal() {
    visible.value = true;
}

defineExpose({
    showModal,
});
</script>

<template>
    <GModal
        id="selection-to-workflow-review-modal"
        v-model:show="visible"
        :ok-disabled="!canCreate || props.busy"
        :ok-disabled-title="
            props.busy ? 'Creating the sub-workflow…' : 'Fix the workflow name and input/output labels first'
        "
        :cancel-disabled="props.busy"
        :close-on-ok="false"
        title="Review extracted Sub-Workflow"
        confirm
        ok-text="Create Subworkflow"
        fixed-height
        size="medium"
        @ok="emit('ok')"
        @cancel="emit('cancel')">
        <p>
            A new sub-workflow will be created from the selection. Review the new workflow below and make any changes as
            required.
        </p>

        <GFormLabel
            class="mb-2"
            title="New Workflow Name"
            :state="props.workflowNameValid ? null : false"
            invalid-feedback="please provide a name">
            <GFormInput
                :model-value="props.workflowName"
                @update:model-value="(v: string | null) => emit('rename', v ?? '')" />
        </GFormLabel>

        <div class="workflow-info-grid">
            <div class="inputs list">
                <Heading h3 size="sm" class="mb-0"> Inputs </Heading>

                <div v-for="(input, index) in inputs" :key="index" class="box">
                    <div class="box-heading">
                        <span class="box-title">
                            <FontAwesomeIcon :icon="input.kind.icon" fixed-width />
                            {{ input.kind.title }}
                        </span>
                        <GBadge
                            v-if="input.generated"
                            :id="badgeId(`input-${index}`)"
                            variant="success"
                            class="generated-notice">
                            generated
                            <GTooltip
                                :reference="badgeElement(`input-${index}`)"
                                text="converted from input connections to selection" />
                        </GBadge>
                    </div>

                    <GFormLabel
                        title="Label"
                        :state="inputLabelValid(input.label) ? null : false"
                        invalid-feedback="provide a label no other step uses">
                        <GFormInput
                            :model-value="input.label"
                            @update:model-value="
                                (value: string | null) => emit('renameInput', input.step.id, value ?? '')
                            " />
                    </GFormLabel>

                    <div>
                        Connected To:
                        <ul class="connection-list">
                            <li
                                v-for="connection in input.connectedTo"
                                :key="`${connection.to}-${connection.inputName}`">
                                {{ connection.to + 1 }}:
                                {{
                                    props.workflow.steps[connection.to]?.label ??
                                    props.workflow.steps[connection.to]?.name
                                }}
                            </li>
                        </ul>
                    </div>
                </div>
            </div>

            <div class="outputs list">
                <Heading h3 size="sm" class="mb-0"> Outputs </Heading>

                <div v-for="(output, index) in outputs" :key="index" class="box">
                    <div class="box-heading">
                        <span class="box-title">
                            <FontAwesomeIcon :icon="output.kind.icon" fixed-width />
                            {{ output.kind.title }}
                        </span>
                        <GBadge
                            v-if="output.generated"
                            :id="badgeId(`output-${index}`)"
                            variant="success"
                            class="generated-notice">
                            generated
                            <GTooltip
                                :reference="badgeElement(`output-${index}`)"
                                text="converted from output connections from selection" />
                        </GBadge>
                    </div>

                    <GFormLabel
                        title="Label"
                        :state="outputLabelValid(output.label) ? null : false"
                        invalid-feedback="provide a unique output label">
                        <GFormInput
                            :model-value="output.label"
                            @update:model-value="
                                (value: string | null) => emit('renameOutput', output.step.id, output.name, value ?? '')
                            " />
                    </GFormLabel>
                </div>
            </div>

            <div class="steps">
                <Heading h3 size="sm" class="mb-0"> Steps </Heading>

                <div class="step-grid">
                    <div v-for="(step, key) in props.workflow.steps" :key="key" class="box step">
                        <span>
                            <i :class="`fa fa-fw ${WorkflowIcons[step.type]}`" />
                            <template v-if="!isStepGenerated(step)">{{ step.id + 1 }}: </template>
                            {{ step.label ?? step.name }}
                        </span>

                        <GBadge
                            v-if="isStepGenerated(step)"
                            :id="badgeId(`step-generated-${key}`)"
                            variant="success"
                            class="generated-notice">
                            generated
                            <GTooltip
                                :reference="badgeElement(`step-generated-${key}`)"
                                text="converted from input connections from selection" />
                        </GBadge>

                        <GBadge
                            v-if="isStepExpanded(step)"
                            :id="badgeId(`step-expanded-${key}`)"
                            variant="warning"
                            class="expanded-notice">
                            automatically included
                            <GTooltip
                                :reference="badgeElement(`step-expanded-${key}`)"
                                text="needs to be included for sub-workflow to function, despite not being part of the initial selection" />
                        </GBadge>
                    </div>
                </div>
            </div>
        </div>
    </GModal>
</template>

<style lang="scss" scoped>
.workflow-info-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    grid-template-areas:
        "i o"
        "s s";
    gap: var(--spacing-2);

    .inputs {
        grid-area: i;
    }

    .outputs {
        grid-area: o;
    }

    .steps {
        grid-area: s;
    }
}

.list {
    display: flex;
    flex-direction: column;
    gap: var(--spacing-2);
}

.step-grid {
    display: grid;
    grid-template-columns: 1fr 1fr 1fr;
    gap: var(--spacing-2);
}

.box {
    border: 1px solid var(--color-grey-400);
    border-radius: var(--spacing-2);
    padding: var(--spacing-2);
    display: flex;
    flex-direction: column;
    gap: var(--spacing-1);

    &.step {
        flex-direction: row;
        justify-content: space-between;
        align-items: flex-start;
        gap: var(--spacing-2);
    }

    &:has(.generated-notice) {
        border: 1px solid var(--color-green-500);
    }

    &:has(.expanded-notice) {
        border: 1px solid var(--color-orange-500);
    }

    .box-title {
        font-weight: bold;
    }

    .box-heading {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: var(--spacing-2);
    }

    .connection-list {
        margin-bottom: 0;
        padding-left: var(--spacing-4);
    }
}
</style>
