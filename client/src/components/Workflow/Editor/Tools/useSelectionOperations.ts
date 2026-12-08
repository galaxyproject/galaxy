import { until } from "@vueuse/core";
import { computed, inject, type Ref, unref } from "vue";

import type {
    InputReconnectionMap,
    OutputReconnectionMap,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import { buildPartialWorkflow, type PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { Services } from "@/components/Workflow/services";
import { useWorkflowStores } from "@/composables/workflowStores";

import {
    DeleteSelectionAction,
    DuplicateSelectionAction,
    ExtractSubworkflowAction,
    type SelectionIds,
} from "../Actions/workflowActions";
import { useMultiSelect } from "../composables/multiSelect";

export function useSelectionOperations() {
    const { undoRedoStore, stateStore, commentStore } = useWorkflowStores();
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
        const selection = {
            steps: [...stateStore.multiSelectedStepIds],
            comments: [...commentStore.multiSelectedCommentIds],
        };

        // incoming connections become input steps; the copy is standalone, so outgoing ones are just dropped
        const { partialWorkflow } = await buildPartialWorkflow(id, selection, name, { convertOutputs: false });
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
