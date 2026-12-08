import { until } from "@vueuse/core";
import { computed, inject, type Ref, unref } from "vue";

import {
    convertOpenConnections,
    type InputReconnectionMap,
    type OutputReconnectionMap,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import type { PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { removeOpenConnections } from "@/components/Workflow/Editor/modules/removeOpenConnections";
import { Services } from "@/components/Workflow/services";
import { useWorkflowStores } from "@/composables/workflowStores";
import type { WorkflowComment } from "@/stores/workflowEditorCommentStore";
import { ensureDefined } from "@/utils/assertions";
import { cloneRaw } from "@/utils/toRawDeep";

import {
    DeleteSelectionAction,
    DuplicateSelectionAction,
    ExtractSubworkflowAction,
    type SelectionIds,
} from "../Actions/workflowActions";
import { useMultiSelect } from "../composables/multiSelect";

export function useSelectionOperations() {
    const { undoRedoStore, stateStore, commentStore, stepStore, searchStore } = useWorkflowStores();
    const { anySelected, selectedCommentsCount, selectedStepsCount, deselectAll } = useMultiSelect();

    const selectedCountText = computed(() => {
        const stepWord = selectedStepsCount.value > 1 ? "steps" : "step";
        const commentWord = selectedCommentsCount.value > 1 ? "comments" : "comment";
        let text = "selected ";

        if (selectedStepsCount.value > 0) {
            text += `${selectedStepsCount.value} ${stepWord}`;

            if (selectedCommentsCount.value > 0) {
                text += " and ";
            }
        }

        if (selectedCommentsCount.value > 0) {
            text += `${selectedCommentsCount.value} ${commentWord}`;
        }

        return text;
    });

    function deleteSelection() {
        undoRedoStore.applyAction(new DeleteSelectionAction(id));
    }

    const workflowId = inject("workflowId") as Ref<string> | string;
    const id = unref(workflowId);

    function duplicateSelection() {
        undoRedoStore.applyAction(new DuplicateSelectionAction(id));
    }

    const services = new Services();

    async function copySelectionToNewWorkflow(name: string) {
        const commentIds = [...commentStore.multiSelectedCommentIds];
        const stepIds = [...stateStore.multiSelectedStepIds];

        const comments = commentIds.map((id) =>
            cloneRaw(ensureDefined(commentStore.commentsRecord[id])),
        ) as WorkflowComment[];

        // incoming connections become input steps; the copy is standalone, so outgoing ones are just dropped
        const { stepArray } = await convertOpenConnections(stepIds, stepStore.steps, searchStore, {
            convertOutputs: false,
        });
        const stepEntriesWithFilteredInputs = removeOpenConnections(stepArray);

        const steps = Object.fromEntries(stepEntriesWithFilteredInputs.map((step) => [step.id, step]));

        const partialWorkflow = { comments, steps, name, id, annotation: "" };
        const newWf = await services.createWorkflow(partialWorkflow);

        return newWf;
    }

    async function moveSelectionToSubworkflow(
        partialWorkflow: PartialWorkflow,
        inputReconnectionMap: InputReconnectionMap,
        outputReconnectionMap: OutputReconnectionMap,
        movedIds: SelectionIds,
    ) {
        const action = new ExtractSubworkflowAction(
            partialWorkflow,
            inputReconnectionMap,
            outputReconnectionMap,
            movedIds,
        );
        undoRedoStore.applyAction(action);

        await until(() => action.asyncOperationDone.value).toBe(true);

        if (action.asyncOperationError) {
            throw action.asyncOperationError;
        }
    }

    return {
        anySelected,
        deselectAll,
        selectedCountText,
        deleteSelection,
        duplicateSelection,
        copySelectionToNewWorkflow,
        moveSelectionToSubworkflow,
    };
}
