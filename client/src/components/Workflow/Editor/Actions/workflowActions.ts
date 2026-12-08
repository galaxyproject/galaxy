import { nextTick, reactive } from "vue";

import { InsertStepAction } from "@/components/Workflow/Editor/Actions/stepActions";
import {
    type InputReconnectionMap,
    type OutputReconnectionMap,
    subworkflowOutputLabel,
} from "@/components/Workflow/Editor/modules/convertOpenConnections";
import type { PartialWorkflow } from "@/components/Workflow/Editor/modules/extractSubworkflow";
import { getModule } from "@/components/Workflow/Editor/modules/services";
import { Services } from "@/components/Workflow/services";
import { LazyUndoRedoAction, UndoRedoAction, type UndoRedoStore, useUndoRedoStore } from "@/stores/undoRedoStore";
import { useConnectionStore } from "@/stores/workflowConnectionStore";
import {
    useWorkflowCommentStore,
    type WorkflowComment,
    type WorkflowCommentStore,
} from "@/stores/workflowEditorCommentStore";
import { useWorkflowStateStore, type WorkflowStateStore } from "@/stores/workflowEditorStateStore";
import { type Step, useWorkflowStepStore, type WorkflowStepStore } from "@/stores/workflowStepStore";
import type { Connection, InputTerminal, OutputTerminal } from "@/stores/workflowStoreTypes";
import { assertDefined, ensureDefined } from "@/utils/assertions";
import { AxisAlignedBoundingBox, type Rectangle } from "@/utils/geometry";
import { cloneRaw } from "@/utils/toRawDeep";

import type { defaultPosition } from "../composables/useDefaultStepPosition";
import { fromSimple, type Workflow } from "../modules/model";
import { cloneStepWithUniqueLabel, getLabelSet } from "./cloneStep";

/** Moves the editor between the workflow states on either side of a refactor, which the server has already applied. */
export class RefactorWorkflowAction extends UndoRedoAction {
    private before: Workflow;
    private after: Workflow;
    private restore: (data: Workflow) => void;

    constructor(before: Workflow, after: Workflow, restore: (data: Workflow) => void) {
        super();
        this.before = before;
        this.after = after;
        this.restore = restore;
        this.name = "rework workflow";
    }

    undo() {
        this.restore(this.before);
    }

    redo() {
        this.restore(this.after);
    }
}

export class LazySetValueAction<T> extends LazyUndoRedoAction {
    setValueHandler;
    showAttributesCallback;
    fromValue;
    toValue;
    what: string | null;

    constructor(
        fromValue: T,
        toValue: T,
        setValueHandler: (value: T) => void,
        showCanvasCallback: () => void,
        what: string | null = null,
    ) {
        super();
        this.fromValue = cloneRaw(fromValue);
        this.toValue = cloneRaw(toValue);
        this.setValueHandler = setValueHandler;
        this.showAttributesCallback = showCanvasCallback;
        this.what = what;
    }

    queued() {
        this.setValueHandler(this.toValue);
    }

    changeValue(value: T) {
        this.toValue = cloneRaw(value);
        this.setValueHandler(this.toValue);
    }

    undo() {
        this.showAttributesCallback();
        this.setValueHandler(this.fromValue);
    }

    redo() {
        this.showAttributesCallback();
        this.setValueHandler(this.toValue);
    }

    get dataAttributes(): Record<string, string> {
        if (this.what) {
            return {
                type: `set-${this.what}`,
            };
        } else {
            return {};
        }
    }

    get name() {
        return this.internalName ?? "modify workflow";
    }

    set name(name: string | undefined) {
        this.internalName = name;
    }
}

export class SetValueActionHandler<T> {
    undoRedoStore;
    setValueHandler;
    showAttributesCallback;
    lazyAction: LazySetValueAction<T> | null = null;
    name?: string;
    what: string | null;

    constructor(
        undoRedoStore: UndoRedoStore,
        setValueHandler: (value: T) => void,
        showCanvasCallback: () => void,
        name?: string,
        what: string | null = null,
    ) {
        this.undoRedoStore = undoRedoStore;
        this.setValueHandler = setValueHandler;
        this.showAttributesCallback = showCanvasCallback;
        this.name = name;
        this.what = what;
    }

    set(from: T, to: T) {
        if (this.lazyAction && this.undoRedoStore.isQueued(this.lazyAction)) {
            this.lazyAction.changeValue(to);
        } else {
            this.lazyAction = new LazySetValueAction<T>(
                from,
                to,
                this.setValueHandler,
                this.showAttributesCallback,
                this.what,
            );
            this.lazyAction.name = this.name;
            this.undoRedoStore.applyLazyAction(this.lazyAction);
        }
    }
}

export class CopyIntoWorkflowAction extends UndoRedoAction {
    workflowId;
    data;
    newCommentIds: number[] = [];
    newStepIds: number[] = [];
    position;
    stepStore;
    commentStore;
    subAction;
    loadWorkflowOptions: Parameters<typeof fromSimple>[2];

    constructor(
        workflowId: string,
        data: Pick<Workflow, "steps" | "comments" | "name">,
        position: ReturnType<typeof defaultPosition>,
    ) {
        super();

        this.workflowId = workflowId;
        this.data = cloneRaw(data);
        this.position = cloneRaw(position);

        this.stepStore = useWorkflowStepStore(this.workflowId);
        this.commentStore = useWorkflowCommentStore(this.workflowId);
        const stateStore = useWorkflowStateStore(this.workflowId);

        this.subAction = new ClearSelectionAction(this.commentStore, stateStore);

        this.loadWorkflowOptions = {
            defaultPosition: this.position,
            appendData: true,
        };
    }

    get name() {
        return `Copy ${this.data.name} into workflow`;
    }

    run() {
        this.subAction.run();

        const commentIdsBefore = new Set(this.commentStore.comments.map((comment) => comment.id));
        const stepIdsBefore = new Set(Object.values(this.stepStore.steps).map((step) => step.id));

        fromSimple(this.workflowId, cloneRaw(this.data), cloneRaw(this.loadWorkflowOptions));

        const commentIdsAfter = this.commentStore.comments.map((comment) => comment.id);
        const stepIdsAfter = Object.values(this.stepStore.steps).map((step) => step.id);

        this.newCommentIds = commentIdsAfter.filter((id) => !commentIdsBefore.has(id));
        this.newStepIds = stepIdsAfter.filter((id) => !stepIdsBefore.has(id));
    }

    redo() {
        this.subAction.redo();

        fromSimple(this.workflowId, cloneRaw(this.data), cloneRaw(this.loadWorkflowOptions));
    }

    undo() {
        this.newCommentIds.forEach((id) => this.commentStore.deleteComment(id));
        this.newStepIds.forEach((id) => this.stepStore.removeStep(id));

        this.subAction.undo();
    }
}

type StepWithPosition = Step & { position: NonNullable<Step["position"]> };

export class LazyMoveMultipleAction extends LazyUndoRedoAction {
    private commentStore;
    private stepStore;
    private comments;
    private steps;

    private stepStartOffsets = new Map<number, [number, number]>();
    private commentStartOffsets = new Map<number, [number, number]>();

    private positionFrom;
    private positionTo;

    get name() {
        return "move multiple nodes";
    }

    constructor(
        commentStore: WorkflowCommentStore,
        stepStore: WorkflowStepStore,
        comments: WorkflowComment[],
        steps: StepWithPosition[],
        position: { x: number; y: number },
        positionTo?: { x: number; y: number },
    ) {
        super();
        this.commentStore = commentStore;
        this.stepStore = stepStore;
        this.comments = [...comments];
        this.steps = [...steps.map((step) => ensureDefined(stepStore.getStep(step.id)))] as StepWithPosition[];

        this.steps.forEach((step) => {
            this.stepStartOffsets.set(step.id, [step.position.left - position.x, step.position.top - position.y]);
        });

        this.comments.forEach((comment) => {
            this.commentStartOffsets.set(comment.id, [
                comment.position[0] - position.x,
                comment.position[1] - position.y,
            ]);
        });

        this.positionFrom = { ...position };
        this.positionTo = positionTo ? { ...positionTo } : { ...position };
    }

    changePosition(position: { x: number; y: number }) {
        this.setPosition(position);
        this.positionTo = { ...position };
    }

    private setPosition(position: { x: number; y: number }) {
        this.steps.forEach((step) => {
            const stepPosition = { left: 0, top: 0 };
            const offset = this.stepStartOffsets.get(step.id) ?? [0, 0];
            stepPosition.left = position.x + offset[0];
            stepPosition.top = position.y + offset[1];
            this.stepStore.updateStep({ ...step, position: stepPosition });
        });

        this.comments.forEach((comment) => {
            const offset = this.commentStartOffsets.get(comment.id) ?? [0, 0];
            const commentPosition = [position.x + offset[0], position.y + offset[1]] as [number, number];
            this.commentStore.changePosition(comment.id, commentPosition);
        });
    }

    queued() {
        this.setPosition(this.positionTo);
    }

    undo() {
        this.setPosition(this.positionFrom);
    }

    redo() {
        this.setPosition(this.positionTo);
    }
}

type SelectionState = {
    comments: number[];
    steps: number[];
};

function getCountName(count: number, type: "comment" | "step") {
    if (count === 0) {
        return null;
    } else {
        return `${count} ${count === 1 ? type : `${type}s`}`;
    }
}

function getCombinedCountName(stepCount: number, commentCount: number) {
    const stepName = getCountName(stepCount, "step");
    const commentName = getCountName(commentCount, "comment");

    if (stepName && commentName) {
        return `${stepName} and ${commentName}`;
    } else {
        return (stepName ?? commentName) as string;
    }
}

export class ClearSelectionAction extends UndoRedoAction {
    commentStore;
    stateStore;
    selectionState: SelectionState;

    constructor(commentStore: WorkflowCommentStore, stateStore: WorkflowStateStore) {
        super();

        this.commentStore = commentStore;
        this.stateStore = stateStore;

        this.selectionState = {
            comments: [...this.commentStore.multiSelectedCommentIds],
            steps: [...this.stateStore.multiSelectedStepIds],
        };
    }

    get name() {
        return "clear selection";
    }

    run() {
        this.commentStore.clearMultiSelectedComments();
        this.stateStore.clearStepMultiSelection();
    }

    undo() {
        this.selectionState.comments.forEach((id) => this.commentStore.setCommentMultiSelected(id, true));
        this.selectionState.steps.forEach((id) => this.stateStore.setStepMultiSelected(id, true));
    }
}

abstract class ModifySelectionAction extends UndoRedoAction {
    commentStore;
    stateStore;
    selection;
    abstract addToSelection: boolean;

    constructor(commentStore: WorkflowCommentStore, stateStore: WorkflowStateStore, selection: SelectionState) {
        super();

        this.commentStore = commentStore;
        this.stateStore = stateStore;
        this.selection = selection;
    }

    run() {
        this.selection.comments.forEach((id) => this.commentStore.setCommentMultiSelected(id, this.addToSelection));
        this.selection.steps.forEach((id) => this.stateStore.setStepMultiSelected(id, this.addToSelection));
    }

    undo() {
        this.selection.comments.forEach((id) => this.commentStore.setCommentMultiSelected(id, !this.addToSelection));
        this.selection.steps.forEach((id) => this.stateStore.setStepMultiSelected(id, !this.addToSelection));
    }
}

export class AddToSelectionAction extends ModifySelectionAction {
    addToSelection = true;

    get name() {
        const combinedCountName = getCombinedCountName(this.selection.steps.length, this.selection.comments.length);
        return `add ${combinedCountName} to selection`;
    }
}

export class RemoveFromSelectionAction extends ModifySelectionAction {
    addToSelection = false;

    get name() {
        const combinedCountName = getCombinedCountName(this.selection.steps.length, this.selection.comments.length);
        return `remove ${combinedCountName} from selection`;
    }
}

/** Steps and comments an action works on, when not the current selection */
export interface SelectionIds {
    steps: number[];
    comments: number[];
}

export class DuplicateSelectionAction extends CopyIntoWorkflowAction {
    /** `uniqueLabels: false` keeps the original labels, for restoring the same steps rather than copying them */
    constructor(
        workflowId: string,
        { uniqueLabels = true, selection }: { uniqueLabels?: boolean; selection?: SelectionIds } = {},
    ) {
        const stateStore = useWorkflowStateStore(workflowId);
        const commentStore = useWorkflowCommentStore(workflowId);
        const stepStore = useWorkflowStepStore(workflowId);

        const commentIds = selection?.comments ?? [...commentStore.multiSelectedCommentIds];
        const stepIds = selection?.steps ?? [...stateStore.multiSelectedStepIds];

        const comments = commentIds.map((id) =>
            cloneRaw(ensureDefined(commentStore.commentsRecord[id])),
        ) as WorkflowComment[];

        const labelSet = getLabelSet(stepStore);
        const cloneStep = (step: Step) => (uniqueLabels ? cloneStepWithUniqueLabel(step, labelSet) : cloneRaw(step));
        const steps = Object.fromEntries(stepIds.map((id) => [id, cloneStep(ensureDefined(stepStore.steps[id]))]));

        const partialWorkflow = { comments, steps, name: "" };

        super(workflowId, partialWorkflow, { left: 100, top: 200 });
    }

    get name() {
        return "duplicate selection";
    }
}

export class DeleteSelectionAction extends UndoRedoAction {
    storedSelectionAction: DuplicateSelectionAction;
    stateStore;
    connectionStore;
    storedConnections;

    constructor(workflowId: string, selection?: SelectionIds) {
        super();

        this.stateStore = useWorkflowStateStore(workflowId);
        this.connectionStore = useConnectionStore(workflowId);

        // undo restores these exact steps, so they keep their labels
        this.storedSelectionAction = new DuplicateSelectionAction(workflowId, { uniqueLabels: false, selection });
        this.storedSelectionAction.position = { top: 0, left: 0 };
        this.storedSelectionAction.loadWorkflowOptions = {
            appendData: true,
            reassignIds: false,
            createConnections: false,
        };

        const connectionsForSteps = this.stepIds.flatMap((id) => this.connectionStore.getConnectionsForStep(id));
        this.storedConnections = cloneRaw(new Set(connectionsForSteps));
    }

    get name() {
        return "delete selection";
    }

    get commentIds() {
        return this.storedSelectionAction.data.comments.map((comment) => comment.id);
    }

    get stepIds() {
        return Object.values(this.storedSelectionAction.data.steps).map((step) => step.id);
    }

    get commentStore() {
        return this.storedSelectionAction.commentStore;
    }

    get stepStore() {
        return this.storedSelectionAction.stepStore;
    }

    run() {
        this.commentIds.forEach((id) => {
            this.commentStore.deleteComment(id);
        });

        this.commentStore.clearMultiSelectedComments();

        this.stepIds.forEach((id) => {
            this.stepStore.removeStep(id);
        });

        this.stateStore.clearStepMultiSelection();
    }

    undo() {
        this.storedSelectionAction.redo();
        this.storedConnections.forEach((connection) => this.connectionStore.addConnection(cloneRaw(connection)));
    }
}

export class ExtractSubworkflowAction extends UndoRedoAction {
    // hardcoded offset to improve look of final position
    subworkflowPositionOffset = {
        left: 100,
        top: 80,
    };

    deleteSelectionSubAction?: DeleteSelectionAction;
    insertSubworkflowSubAction?: InsertStepAction;
    /** id of the stored workflow `run` created, deleted again if the move fails */
    createdWorkflowId?: string;

    asyncOperationDone: { value: boolean };
    /** Set when `run` fails; the action is then rolled back and undo/redo are no-ops */
    asyncOperationError: Error | null = null;

    get isPending() {
        return !this.asyncOperationDone.value;
    }

    get name() {
        return `move selection into sub-workflow "${this.partialWorkflow.name}"`;
    }

    services;

    stateStore;
    stepStore;
    commentStore;
    connectionStore;

    inputReconnectionMap: InputReconnectionMap;
    outputReconnectionMap: OutputReconnectionMap;
    partialWorkflow: PartialWorkflow;
    /** the steps and comments replaced by the sub-workflow step */
    movedIds: SelectionIds;

    constructor(
        partialWorkflow: PartialWorkflow,
        inputReconnectionMap: InputReconnectionMap,
        outputReconnectionMap: OutputReconnectionMap,
        movedIds: SelectionIds,
    ) {
        super();

        this.partialWorkflow = partialWorkflow;
        this.movedIds = movedIds;
        this.services = new Services();

        this.inputReconnectionMap = inputReconnectionMap;
        this.outputReconnectionMap = outputReconnectionMap;

        this.stateStore = useWorkflowStateStore(partialWorkflow.id);
        this.stepStore = useWorkflowStepStore(partialWorkflow.id);
        this.commentStore = useWorkflowCommentStore(partialWorkflow.id);
        this.connectionStore = useConnectionStore(partialWorkflow.id);

        this.asyncOperationDone = reactive({ value: false });
    }

    reconnect() {
        const stepId = this.insertSubworkflowSubAction?.stepId;
        const inputReconnectionMap = this.inputReconnectionMap;
        const outputReconnectionMap = this.outputReconnectionMap;

        assertDefined(stepId);

        // reconnect inputs

        // Labels are read now, so renames made in the review are picked up
        const inputConnections = inputReconnectionMap.map(({ stepId: inputStepId, connection }) => {
            const input: InputTerminal = {
                connectorType: "input",
                name: ensureDefined(this.partialWorkflow.steps[inputStepId]?.label),
                stepId,
            };

            const output: OutputTerminal = {
                connectorType: "output",
                name: connection.output_name,
                stepId: connection.id,
            };

            return {
                input,
                output,
            } as Connection;
        });

        inputConnections.forEach((connection) => {
            this.connectionStore.addConnection(connection);
        });

        // reconnect outputs

        const outputConnections = outputReconnectionMap.map(
            ({ stepId: movedStepId, internalOutputName, name, nodeId }) => {
                const input: InputTerminal = {
                    connectorType: "input",
                    name,
                    stepId: nodeId,
                };

                const output: OutputTerminal = {
                    connectorType: "output",
                    name: subworkflowOutputLabel(this.partialWorkflow.steps, movedStepId, internalOutputName),
                    stepId,
                };

                return {
                    input,
                    output,
                } as Connection;
            },
        );

        outputConnections.forEach((connection) => {
            this.connectionStore.addConnection(connection);
        });
    }

    getSelectionAABB(steps: Step[], comments: WorkflowComment[]) {
        const aabb = new AxisAlignedBoundingBox();

        steps.forEach((step) => {
            const rect = this.stateStore.stepPosition[step.id];

            if (rect && step.position) {
                const stepRect: Rectangle = {
                    x: step.position.left,
                    y: step.position.top,
                    width: rect.width,
                    height: rect.height,
                };

                aabb.fitRectangle(stepRect);
            }
        });

        comments.forEach((comment) => {
            const commentRect: Rectangle = {
                x: comment.position[0],
                y: comment.position[1],
                width: comment.size[0],
                height: comment.size[1],
            };

            aabb.fitRectangle(commentRect);
        });

        return aabb;
    }

    async run() {
        try {
            await this.extract();
        } catch (error) {
            this.asyncOperationError = error instanceof Error ? error : new Error(String(error));
            this.rollBack();
            // nothing happened, so the move must not show up in the history
            useUndoRedoStore(this.partialWorkflow.id).removeAction(this);
        } finally {
            this.asyncOperationDone.value = true;
        }
    }

    /** Undo whichever sub-actions already ran */
    rollBack() {
        this.insertSubworkflowSubAction?.undo();
        this.deleteSelectionSubAction?.undo();
        this.insertSubworkflowSubAction = undefined;
        this.deleteSelectionSubAction = undefined;

        if (this.createdWorkflowId) {
            // best effort; the move already failed and the editor is restored
            this.services.deleteWorkflow(this.createdWorkflowId).catch(() => {});
            this.createdWorkflowId = undefined;
        }
    }

    async extract() {
        const { steps: stepIds, comments: commentIds } = this.movedIds;

        const aabb = this.getSelectionAABB(
            stepIds.map((id) => ensureDefined(this.stepStore.getStep(id))),
            commentIds.map((id) => ensureDefined(this.commentStore.commentsRecord[id])),
        );

        // subworkflow outputs are named by label, so the parent keeps these outputs under the same names
        const parentWorkflowOutputs = stepIds.flatMap((id) =>
            (this.stepStore.getStep(id)?.workflow_outputs ?? []).flatMap(({ label }) =>
                label ? [{ output_name: label, label }] : [],
            ),
        );

        const deleteSelectionSubAction = new DeleteSelectionAction(this.partialWorkflow.id, this.movedIds);

        const newWf = await this.services.createWorkflow(this.partialWorkflow);
        this.createdWorkflowId = newWf.id;

        const insertSubworkflowSubAction = new InsertStepAction(this.stepStore, this.stateStore, {
            contentId: newWf.latest_workflow_id,
            name: newWf.name,
            type: "subworkflow",
            position: {
                top: aabb.y + aabb.height / 2.0 - this.subworkflowPositionOffset.top,
                left: aabb.x + aabb.width / 2.0 - this.subworkflowPositionOffset.left,
            },
        });

        // assign only once run, so `rollBack` undoes just what was applied
        deleteSelectionSubAction.run();
        this.deleteSelectionSubAction = deleteSelectionSubAction;
        insertSubworkflowSubAction.run();
        this.insertSubworkflowSubAction = insertSubworkflowSubAction;
        const stepData = insertSubworkflowSubAction.getNewStepData();

        const response = await getModule(
            { name: newWf.name, type: "subworkflow", content_id: newWf.latest_workflow_id },
            stepData.id,
            this.stateStore.setLoadingState,
        );

        const updatedStep = {
            ...stepData,
            tool_state: response.tool_state,
            inputs: response.inputs,
            outputs: response.outputs,
            config_form: response.config_form,
            workflow_outputs: parentWorkflowOutputs,
        };

        this.stepStore.updateStep(updatedStep);
        insertSubworkflowSubAction.updateStepData = updatedStep;
        this.stateStore.activeNodeId = stepData.id;

        await nextTick();
        this.reconnect();
    }

    undo() {
        if (this.asyncOperationError) {
            return;
        }

        assertDefined(this.insertSubworkflowSubAction);
        assertDefined(this.deleteSelectionSubAction);

        this.insertSubworkflowSubAction.undo();
        this.deleteSelectionSubAction.undo();
    }

    redo() {
        if (this.asyncOperationError) {
            return;
        }

        assertDefined(this.insertSubworkflowSubAction);
        assertDefined(this.deleteSelectionSubAction);

        // same order as `extract`: the subworkflow step may reuse the id of a deleted selected step
        this.deleteSelectionSubAction.redo();
        this.insertSubworkflowSubAction.redo();

        this.reconnect();
    }
}
