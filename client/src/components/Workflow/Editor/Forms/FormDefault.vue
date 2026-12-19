<template>
    <FormCard :title="stepTitle" :icon="nodeIcon">
        <template v-slot:operations>
            <GButton
                v-if="isSubworkflow"
                v-g-tooltip.hover
                title="Edit this Subworkflow. You will need to upgrade this Workflow Step afterwards."
                transparent
                size="small"
                class="float-right py-0 px-1"
                @click="onEditSubworkflow">
                <span class="fa fa-pencil-alt" />
            </GButton>
            <GButton
                v-if="isSubworkflow"
                v-g-tooltip.hover
                title="Upgrade this Workflow Step to latest Subworkflow version."
                transparent
                size="small"
                class="float-right py-0 px-1"
                @click="onUpgradeSubworkflow">
                <span class="fa fa-sync" />
            </GButton>
        </template>
        <template v-slot:body>
            <FormElement
                id="__label"
                :model-value="label"
                title="Label"
                help="Add a step label."
                :error="uniqueErrorLabel ?? undefined"
                @update:model-value="onLabel" />
            <FormElement
                id="__annotation"
                :model-value="annotation"
                title="Step Annotation"
                :area="true"
                help="Add an annotation or notes to this step. Annotations are available when a workflow is viewed."
                @update:model-value="onAnnotation" />
            <FormElement
                v-if="type === 'data_input'"
                id="__default_location"
                :model-value="defaultLocation"
                title="Default file location"
                help="Optional URL or Galaxy file source URI to use when no dataset is selected at run time."
                @update:model-value="onDefaultLocation" />
            <FormSubworkflowVersion
                v-if="isSubworkflow && contentId"
                :content-id="contentId"
                :step-id="stepId"
                @onAttemptRefactor="(actions: unknown) => emit('onAttemptRefactor', actions)" />
            <FormSubworkflowReplace
                v-if="isSubworkflow"
                :step-id="stepId"
                :workflow-id="workflowId"
                @onAttemptRefactor="(actions: unknown) => emit('onAttemptRefactor', actions)" />
            <FormConditional
                v-if="isSubworkflow && !(loopsEnabled && step.loop)"
                :step="step"
                @onUpdateStep="(id: number, step: Partial<Step>) => emit('onUpdateStep', id, step)" />
            <FormLoop
                v-if="isSubworkflow && loopsEnabled"
                :step="step"
                @onUpdateStep="(id: number, step: Partial<Step>) => emit('onUpdateStep', id, step)"
                @onSetLoopSetting="
                    (id: number, key: 'when' | 'loop', value: unknown) => emit('onSetLoopSetting', id, key, value)
                " />
            <FormPickValue
                v-if="type == 'pick_value'"
                :step="step"
                :datatypes="datatypes"
                :node-inputs="stepInputs"
                :post-job-actions="postJobActions"
                @onChange="onChange"
                @onChangePostJobActions="onChangePostJobActions" />
            <FormInputCollection
                v-else-if="type == 'data_collection_input'"
                :key="formKey"
                :step="step"
                :datatypes="datatypes"
                :inputs="configForm?.inputs"
                @onChange="onChange">
            </FormInputCollection>
            <FormDisplay
                v-else-if="configForm?.inputs"
                :id="formDisplayId"
                :key="formKey"
                :inputs="configForm.inputs"
                @onChange="onChange" />
            <div v-if="isSubworkflow">
                <FormOutputLabel
                    v-for="(output, index) in step.outputs"
                    :key="index"
                    :name="output.name"
                    :step="step"
                    :show-details="true" />
            </div>
        </template>
    </FormCard>
</template>

<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed, ref, toRef, watch } from "vue";

import type { DatatypesMapperModel } from "@/components/Datatypes/model";
import WorkflowIcons from "@/components/Workflow/icons";
import { useConfig } from "@/composables/config";
import { useWorkflowStores } from "@/composables/workflowStores";
import { useRefreshFromStore } from "@/stores/refreshFromStore";
import type { Step } from "@/stores/workflowStepStore";

import { useStepActions } from "../Actions/stepActions";
import { useStepProps } from "../composables/useStepProps";
import { useUniqueLabelError } from "../composables/useUniqueLabelError";
import { defaultFileLocation, withDefaultFileLocation } from "../modules/defaultFile";

import FormConditional from "./FormConditional.vue";
import FormLoop from "./FormLoop.vue";
import FormSubworkflowReplace from "./FormSubworkflowReplace.vue";
import FormSubworkflowVersion from "./FormSubworkflowVersion.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import FormCard from "@/components/Form/FormCard.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";
import FormElement from "@/components/Form/FormElement.vue";
import FormInputCollection from "@/components/Workflow/Editor/Forms/FormInputCollection.vue";
import FormOutputLabel from "@/components/Workflow/Editor/Forms/FormOutputLabel.vue";
import FormPickValue from "@/components/Workflow/Editor/Forms/FormPickValue.vue";

const props = defineProps<{
    step: Step;
    datatypes: DatatypesMapperModel["datatypes"];
}>();
const emit = defineEmits([
    "onAnnotation",
    "onLabel",
    "onAttemptRefactor",
    "onEditSubworkflow",
    "onSetData",
    "onUpdateStep",
    "onSetLoopSetting",
    "onChangePostJobActions",
]);
const stepRef = toRef(props, "step");
const { stepId, contentId, annotation, label, name, type, configForm, stepInputs, postJobActions } =
    useStepProps(stepRef);
const { stepStore, undoRedoStore, stateStore, connectionStore, workflowId } = useWorkflowStores();
const { setInputDefaults } = useStepActions(stepStore, undoRedoStore, stateStore, connectionStore);
const uniqueErrorLabel = useUniqueLabelError(stepStore, stepId, label);
const stepTitle = computed(() => {
    if (isSubworkflow.value) {
        return name.value;
    } else {
        return contentId?.value || name.value;
    }
});
const nodeIcon = computed(() => WorkflowIcons[type.value]);
const formDisplayId = computed(() => stepId.value.toString());
const isSubworkflow = computed(() => type.value === "subworkflow");
const defaultLocation = computed(() => defaultFileLocation(props.step.in));

function onDefaultLocation(value: unknown) {
    // Lazy action: consecutive keystrokes merge into one undo entry.
    setInputDefaults(props.step, withDefaultFileLocation(props.step.in, String(value ?? "")));
}

const { config } = useConfig();
const loopsEnabled = computed(() => Boolean(config.value?.enable_beta_workflow_loop));

function onAnnotation(newAnnotation: string) {
    emit("onAnnotation", stepId.value, newAnnotation);
}
function onLabel(newLabel: string) {
    emit("onLabel", stepId.value, newLabel);
}
function onEditSubworkflow() {
    emit("onEditSubworkflow", contentId!.value);
}
function onUpgradeSubworkflow() {
    emit("onAttemptRefactor", [{ action_type: "upgrade_subworkflow", step: { order_index: stepId.value } }]);
}
function onChangePostJobActions(postJobActions: unknown) {
    emit("onChangePostJobActions", stepId.value, postJobActions);
}

// keeps the component from emitting the onCreate change event
const initialChange = ref(true);

function onChange(values: any) {
    if (!initialChange.value) {
        emit("onSetData", stepId.value, {
            id: stepId.value,
            type: type.value,
            content_id: contentId!.value,
            inputs: values,
        });
    }

    initialChange.value = false;
}

const { formKey } = storeToRefs(useRefreshFromStore());
watch(
    () => formKey.value,
    () => (initialChange.value = true),
);
</script>
