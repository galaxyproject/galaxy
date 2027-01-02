import { isWorkflowInput } from "@/components/Workflow/constants";
import type { SelectionIds } from "@/components/Workflow/Editor/Actions/workflowActions";
import { convertOpenConnections } from "@/components/Workflow/Editor/modules/convertOpenConnections";
import { removeOpenConnections } from "@/components/Workflow/Editor/modules/removeOpenConnections";
import { getTraversedSelection } from "@/components/Workflow/Editor/modules/traversedSelection";
import { useWorkflowStores } from "@/composables/workflowStores";
import type { WorkflowComment } from "@/stores/workflowEditorCommentStore";
import type { Step } from "@/stores/workflowStepStore";
import { ensureDefined } from "@/utils/assertions";
import { cloneRaw } from "@/utils/toRawDeep";

export interface PartialWorkflow {
    comments: WorkflowComment[];
    steps: {
        [key: string]: Step;
    };
    name: string;
    id: string;
    annotation: string;
}

/**
 * Builds a partial workflow from the given steps and comments. Open incoming connections become
 * input steps, and with `convertOutputs` open outgoing ones become workflow outputs.
 */
export async function buildPartialWorkflow(
    workflowId: string,
    { steps: stepIds, comments: commentIds }: SelectionIds,
    name: string,
    { convertOutputs = true }: { convertOutputs?: boolean } = {},
) {
    const { commentStore, stepStore, searchStore } = useWorkflowStores(workflowId);

    const comments = commentIds.map((id) =>
        cloneRaw(ensureDefined(commentStore.commentsRecord[id])),
    ) as WorkflowComment[];

    const { stepArray, inputReconnectionMap, outputReconnectionMap } = await convertOpenConnections(
        stepIds,
        stepStore.steps,
        searchStore,
        { convertOutputs },
    );

    const stepEntriesWithFilteredInputs = removeOpenConnections(stepArray);

    const steps = Object.fromEntries(stepEntriesWithFilteredInputs.map((step) => [step.id, step]));

    const partialWorkflow: PartialWorkflow = {
        comments,
        steps,
        name,
        id: workflowId,
        annotation: "",
    };

    return { partialWorkflow, inputReconnectionMap, outputReconnectionMap };
}

/** Builds the sub-workflow for the current selection without changing the editor */
export async function extractSubworkflow(workflowId: string, name: string) {
    const { stateStore, commentStore, stepStore } = useWorkflowStores(workflowId);

    // input steps stay in the parent workflow, keeping their connections, and feed the subworkflow instead
    const selectedStepIds = [...stateStore.multiSelectedStepIds];
    const keptInputSteps = new Set(
        selectedStepIds.filter((id) => isWorkflowInput(ensureDefined(stepStore.steps[id]).type)),
    );
    const stepIds = selectedStepIds.filter((id) => !keptInputSteps.has(id));

    if (stepIds.length === 0) {
        throw new Error("Select at least one step that is not a workflow input to move into a sub-workflow");
    }

    const commentIds = [...commentStore.multiSelectedCommentIds];

    const expandedSelection = getTraversedSelection(stepIds, stepStore.steps);
    const expandedSteps = new Set(expandedSelection.filter((id) => !stepIds.includes(id)));

    // what the move replaces: kept input steps stay in the parent, in-between steps go too
    const movedIds: SelectionIds = { steps: expandedSelection, comments: commentIds };

    const { partialWorkflow, inputReconnectionMap, outputReconnectionMap } = await buildPartialWorkflow(
        workflowId,
        movedIds,
        name,
    );

    return {
        partialWorkflow,
        inputReconnectionMap,
        outputReconnectionMap,
        expandedSteps,
        movedIds,
    };
}
