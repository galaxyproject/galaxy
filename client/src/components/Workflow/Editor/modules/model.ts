import type { BasedOnWork } from "@/api/workflows";
import reportDefault from "@/components/Workflow/Editor/reportDefault";
import { useWorkflowCommentStore, type WorkflowComment } from "@/stores/workflowEditorCommentStore";
import { useWorkflowStateStore } from "@/stores/workflowEditorStateStore";
import { useWorkflowEditorToolbarStore } from "@/stores/workflowEditorToolbarStore";
import {
    type ConnectionOutputLink,
    type StepInputConnection,
    type Steps,
    useWorkflowStepStore,
} from "@/stores/workflowStepStore";

export interface Workflow {
    name: string;
    annotation: string;
    license: string;
    creator: any;
    version?: number;
    report?: any;
    steps: Steps;
    comments: WorkflowComment[];
    tags: string[];
    logo_url?: string | null;
    readme?: string | null;
    help?: string | null;
    doi?: string[];
    is_based_on?: BasedOnWork[] | null;
}

export interface LoadWorkflowOptions {
    /** if true appends data to current workflow, making sure to create new uuids */
    appendData?: boolean;
    /** if set, overwrites the append data behavior of reassigning IDs */
    reassignIds?: boolean;
    createConnections?: boolean;
    /** where to position workflow in the editor */
    defaultPosition?: { top: number; left: number };
}

/**
 * Loads a workflow into the editor
 *
 * @param id ID of workflow to load data *into*
 * @param data Workflow data to load from
 * @param options Load options
 */
export async function fromSimple(
    id: string,
    data: Pick<Workflow, "steps" | "comments" | "report">,
    options?: LoadWorkflowOptions,
) {
    const appendData = options?.appendData ?? false;
    const defaultPosition = options?.defaultPosition ?? { top: 0, left: 0 };

    const commentStore = useWorkflowCommentStore(id);
    const stateStore = useWorkflowStateStore(id);
    const stepStore = useWorkflowStepStore(id);
    const toolbarStore = useWorkflowEditorToolbarStore(id);

    // If workflow being copied into another, wipe UUID and let
    // Galaxy assign new ones.
    if (options?.reassignIds ?? appendData) {
        const stepIdOffset = stepStore.getStepIndex + 1;
        const stepArray = Object.values(data.steps);

        // Since we are resigning IDs based on index, ensure correct ordering
        stepArray.sort((a, b) => a.id - b.id);

        const stepIdMapOldToNew = new Map<number, number>();

        stepArray.forEach((step, index) => {
            const oldId = step.id;
            step.id = index + stepIdOffset;
            stepIdMapOldToNew.set(oldId, step.id);
        });

        stepArray.forEach((step) => {
            delete step.uuid;
            if (!step.position) {
                // Should only happen for manually authored editor content,
                // good enough for a first pass IMO.
                step.position = { top: step.id * 100, left: step.id * 100 };
            }
            step.position.left += defaultPosition.left;
            step.position.top += defaultPosition.top;

            const newInputConnections: StepInputConnection = {};

            Object.entries(step.input_connections).forEach(([key, link]) => {
                if (link === undefined) {
                    console.error("input connections invalid", step.input_connections);
                } else {
                    let linkArray: ConnectionOutputLink[];
                    if (!Array.isArray(link)) {
                        linkArray = [link];
                    } else {
                        linkArray = link;
                    }

                    const remappedLinkArray = linkArray.map((link) => {
                        const newId = stepIdMapOldToNew.get(link.id);

                        return {
                            ...link,
                            id: newId,
                        };
                    });

                    // id may be undefined, if the partial Workflow does not contain the step
                    // in that case, remove the link
                    const newLinkArray = remappedLinkArray.filter((link) => link.id) as ConnectionOutputLink[];

                    newInputConnections[key] = newLinkArray;
                }
            });

            step.input_connections = newInputConnections;
        });

        data.comments.forEach((comment, index) => {
            comment.id = commentStore.highestCommentId + 1 + index;
        });
    }

    const steps = Object.values(data.steps);
    // only a workflow imported without any layout is laid out; a partial layout someone arranged is kept
    const unlaid = !appendData && steps.length > 0 && steps.every((step) => !step.position);
    // anything without a position waits at the origin (for an unlaid workflow, until the graph has node sizes)
    steps.forEach((step) => {
        step.position ??= { left: 0, top: 0 };
    });
    data.comments.forEach((comment) => {
        comment.position ??= [0, 0];
        comment.size ??= [0, 0];
    });
    if (unlaid) {
        stateStore.needsInitialLayout = true;
    }

    Object.values(data.steps).map((step) => {
        stepStore.addStep(step, appendData, options?.createConnections ?? true);
    });

    commentStore.addComments(data.comments, [defaultPosition.left, defaultPosition.top], appendData);

    if (!appendData) {
        stateStore.report = data.report ?? {
            markdown: reportDefault,
        };
    }

    toolbarStore.currentTool = "pointer";
}

export function toSimple(
    id: string,
    workflow: Workflow,
    {
        resolveFrames = true,
    }: {
        /**
         * Update each frame's list of contained steps and comments from the canvas before saving.
         * Skip this when sending a workflow built from a selection, which reuses the editor's id.
         */
        resolveFrames?: boolean;
    } = {},
): Omit<Workflow, "version"> {
    const steps = workflow.steps;
    const report = workflow.report;
    const license = workflow.license;
    const creator = workflow.creator;
    const annotation = workflow.annotation;
    const name = workflow.name;
    const tags = workflow.tags;
    const logo_url = workflow.logo_url;
    const readme = workflow.readme;
    const help = workflow.help;
    const doi = workflow.doi;
    const is_based_on = workflow.is_based_on;

    if (resolveFrames) {
        const commentStore = useWorkflowCommentStore(id);
        commentStore.resolveCommentsInFrames();
        commentStore.resolveStepsInFrames();
    }

    const comments = workflow.comments.filter((comment) => !(comment.type === "text" && comment.data.text === ""));

    return {
        steps,
        report,
        license,
        creator,
        annotation,
        name,
        comments,
        tags,
        readme,
        help,
        logo_url,
        doi,
        is_based_on,
    };
}
