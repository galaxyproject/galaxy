import { computed, inject, type Ref, unref } from "vue";

import type {
    InputReconnectionMap,
    OutputReconnectionMap,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import { buildPartialWorkflow, type PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { getModule } from "@/components/Workflow/Editor/modules/services";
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
        // the partial workflow shares the editor's id, so frames are not resolved against its comment store
        const newWf = await services.createWorkflow(partialWorkflow, { resolveFrames: false });

        return newWf;
    }

    async function moveSelectionToSubworkflow(
        partialWorkflow: PartialWorkflow,
        inputReconnectionMap: InputReconnectionMap,
        outputReconnectionMap: OutputReconnectionMap,
        movedIds: SelectionIds,
    ) {
        // the server work comes first, so a failure leaves the editor untouched
        const workflow = await services.createWorkflow(partialWorkflow, { resolveFrames: false });

        let module;
        try {
            module = await getModule(
                { name: workflow.name, type: "subworkflow", content_id: workflow.latest_workflow_id },
                undefined,
                () => {},
            );
        } catch (error) {
            // best effort; the workflow is useless without its step in the parent
            services.deleteWorkflow(workflow.id).catch(() => {});
            throw error;
        }

        undoRedoStore.applyAction(
            new ExtractSubworkflowAction(partialWorkflow, inputReconnectionMap, outputReconnectionMap, movedIds, {
                workflow,
                module,
            }),
        );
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
