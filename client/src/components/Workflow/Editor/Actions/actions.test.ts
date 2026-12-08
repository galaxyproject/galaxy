import { until } from "@vueuse/core";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toRaw } from "vue";

import { getModule } from "@/components/Workflow/Editor/modules/services";
import { LazyUndoRedoAction, type UndoRedoAction, useUndoRedoStore } from "@/stores/undoRedoStore";
import { useConnectionStore } from "@/stores/workflowConnectionStore";
import { useWorkflowCommentStore } from "@/stores/workflowEditorCommentStore";
import { useWorkflowStateStore } from "@/stores/workflowEditorStateStore";
import { useWorkflowStepStore } from "@/stores/workflowStepStore";

import type { PartialWorkflow } from "../modules/extractSubworkflow";
import { fromSimple, type Workflow } from "../modules/model";
import {
    AddCommentAction,
    ChangeColorAction,
    DeleteCommentAction,
    LazyChangeDataAction,
    LazyChangePositionAction,
    LazyChangeSizeAction,
    RemoveAllFreehandCommentsAction,
    ToggleCommentSelectedAction,
} from "./commentActions";
import { mockComment, mockFreehandComment, mockToolStep, mockWorkflow } from "./mockData";
import {
    CopyStepAction,
    InsertStepAction,
    LazyMutateStepAction,
    LazySetLabelAction,
    LazySetOutputLabelAction,
    RemoveStepAction,
    ToggleStepSelectedAction,
    UpdateStepAction,
    useStepActions,
} from "./stepActions";
import {
    AddToSelectionAction,
    ClearSelectionAction,
    CopyIntoWorkflowAction,
    DeleteSelectionAction,
    DuplicateSelectionAction,
    ExtractSubworkflowAction,
    LazyMoveMultipleAction,
    LazySetValueAction,
    RemoveFromSelectionAction,
} from "./workflowActions";

vi.mock("@/components/Workflow/services", () => ({
    Services: class {
        createWorkflow = vi.fn(async () => ({ id: "stored-sub-id", name: "Sub", latest_workflow_id: "sub-id" }));
        deleteWorkflow = vi.fn(async () => ({}));
    },
}));
vi.mock("@/components/Workflow/Editor/modules/services", () => ({ getModule: vi.fn() }));

const workflowId = "mock-workflow";

describe("Workflow Undo Redo Actions", () => {
    vi.useFakeTimers();

    const pinia = createPinia();
    setActivePinia(pinia);

    let workflow = mockWorkflow();
    let stores = resetStores();

    beforeEach(async () => {
        workflow = mockWorkflow();
        stores = resetStores();

        await fromSimple(workflowId, workflow);
    });

    function testUndoRedo(action: UndoRedoAction | LazyUndoRedoAction, afterApplyCallback?: () => void) {
        const beforeApplyAction = getWorkflowSnapshot(workflow);

        if (action instanceof LazyUndoRedoAction) {
            undoRedoStore.applyLazyAction(action);
            undoRedoStore.flushLazyAction();
        } else {
            undoRedoStore.applyAction(action);
        }

        afterApplyCallback?.();

        const afterApplyActionSnapshot = getWorkflowSnapshot(workflow);
        expect(afterApplyActionSnapshot).not.toEqual(beforeApplyAction);

        stores.undoRedoStore.undo();

        const undoSnapshot = getWorkflowSnapshot(workflow);
        expect(undoSnapshot).toEqual(beforeApplyAction);

        stores.undoRedoStore.redo();

        const redoSnapshot = getWorkflowSnapshot(workflow);
        expect(redoSnapshot).toEqual(afterApplyActionSnapshot);
    }

    const { commentStore, undoRedoStore, stepStore, stateStore, connectionStore } = stores;

    function addComment() {
        const comment = mockComment(commentStore.highestCommentId + 1);
        commentStore.addComments([comment]);
        return comment;
    }

    function addFreehandComment() {
        const comment = mockFreehandComment(commentStore.highestCommentId + 1);
        commentStore.addComments([comment]);
        return comment;
    }

    function addStep() {
        const step = mockToolStep(stepStore.getStepIndex + 1);
        stepStore.addStep(step);
        return step;
    }

    describe("Comment Actions", () => {
        it("AddCommentAction", () => {
            expect(commentStore.comments.length).toBe(0);

            const comment = mockComment(0);
            const insertAction = new AddCommentAction(commentStore, comment);

            testUndoRedo(insertAction, () => commentStore.addComments([comment]));
        });

        it("DeleteCommentAction", () => {
            const comment = addComment();
            const action = new DeleteCommentAction(commentStore, comment);
            testUndoRedo(action);
        });

        it("ChangeColorAction", () => {
            const comment = addComment();
            const action = new ChangeColorAction(commentStore, comment, "pink");
            testUndoRedo(action);
        });

        it("LazyChangeDataAction", () => {
            const comment = addComment();
            const action = new LazyChangeDataAction(commentStore, comment, { text: "abc", size: 1 });
            testUndoRedo(action);
        });

        it("LazyChangePositionAction", () => {
            const comment = addComment();
            const action = new LazyChangePositionAction(commentStore, comment, [20, 80]);
            testUndoRedo(action);
        });

        it("LazyChangeSizeAction", () => {
            const comment = addComment();
            const action = new LazyChangeSizeAction(commentStore, comment, [1000, 1000]);
            testUndoRedo(action);
        });

        it("ToggleCommentSelectedAction", () => {
            const comment = addComment();
            const action = new ToggleCommentSelectedAction(commentStore, comment);
            testUndoRedo(action);
        });

        it("RemoveAllFreehandCommentsAction", () => {
            addFreehandComment();
            addFreehandComment();
            addFreehandComment();

            const action = new RemoveAllFreehandCommentsAction(commentStore);
            testUndoRedo(action);
        });
    });

    describe("Workflow Actions", () => {
        it("LazySetValueAction", () => {
            const setValueCallback = (tags: string[]) => {
                workflow.tags = tags;
            };

            const showCanvasCallback = vi.fn();

            const action = new LazySetValueAction([], ["hello", "world"], setValueCallback, showCanvasCallback);
            testUndoRedo(action);

            expect(showCanvasCallback).toBeCalledTimes(2);
        });

        it("CopyIntoWorkflowAction", () => {
            const other = mockWorkflow();
            const action = new CopyIntoWorkflowAction(workflowId, other, { left: 10, top: 20 });
            testUndoRedo(action);
        });

        it("LazyMoveMultipleAction", () => {
            addComment();
            const action = new LazyMoveMultipleAction(
                commentStore,
                stores.stepStore,
                commentStore.comments,
                Object.values(stores.stepStore.steps) as any,
                { x: 0, y: 0 },
                { x: 500, y: 500 },
            );
            testUndoRedo(action);
        });

        function setupSelected() {
            addComment();
            addComment();
            addStep();
            addStep();
            commentStore.setCommentMultiSelected(0, true);
            stateStore.setStepMultiSelected(2, true);
        }

        it("ClearSelectionAction", () => {
            setupSelected();
            const action = new ClearSelectionAction(commentStore, stateStore);
            testUndoRedo(action);
        });

        it("AddToSelectionAction", () => {
            setupSelected();
            const action = new AddToSelectionAction(commentStore, stateStore, { comments: [1], steps: [0] });
            testUndoRedo(action);
        });

        it("RemoveFromSelectionAction", () => {
            setupSelected();
            const action = new RemoveFromSelectionAction(commentStore, stateStore, { comments: [0], steps: [2] });
            testUndoRedo(action);
        });

        it("DuplicateSelectionAction", () => {
            setupSelected();
            const action = new DuplicateSelectionAction(workflowId);
            testUndoRedo(action);
        });

        it("DeleteSelectionAction", () => {
            setupSelected();
            const action = new DeleteSelectionAction(workflowId);
            testUndoRedo(action);
        });

        it("DeleteSelectionAction keeps step labels across repeated delete and undo", () => {
            const step = { ...mockToolStep(stepStore.getStepIndex + 1), label: "my_label" };
            stepStore.addStep(step);

            for (let attempt = 0; attempt < 2; attempt++) {
                stateStore.setStepMultiSelected(step.id, true);
                undoRedoStore.applyAction(new DeleteSelectionAction(workflowId));
                undoRedoStore.undo();
                expect(stepStore.steps[step.id]?.label).toBe("my_label");
            }
        });

        describe("ExtractSubworkflowAction", () => {
            const partialWorkflow = (): PartialWorkflow => ({
                comments: [],
                steps: {},
                name: "Sub",
                id: workflowId,
                annotation: "",
            });

            async function applyExtract(moved = partialWorkflow()) {
                const action = new ExtractSubworkflowAction(moved, [], [], { steps: [2], comments: [] });
                undoRedoStore.applyAction(action);
                await until(() => action.asyncOperationDone.value).toBe(true);
                return action;
            }

            beforeEach(() => {
                addStep();
                addStep();
                // the highest id, so the subworkflow step reuses it once the selection is deleted
                stateStore.setStepMultiSelected(2, true);
            });

            it("undoes and redoes when the subworkflow reuses a deleted step's id", async () => {
                vi.mocked(getModule).mockResolvedValue({ tool_state: {}, inputs: [], outputs: [], config_form: {} });
                const before = getWorkflowSnapshot(workflow);

                await applyExtract();
                expect(stepStore.steps[2]?.type).toBe("subworkflow");
                const after = getWorkflowSnapshot(workflow);

                undoRedoStore.undo();
                expect(getWorkflowSnapshot(workflow)).toEqual(before);
                undoRedoStore.redo();
                expect(getWorkflowSnapshot(workflow)).toEqual(after);
            });

            it("keeps the parent's workflow outputs of moved steps on the subworkflow step", async () => {
                stepStore.updateStep({
                    ...stepStore.steps[2]!,
                    workflow_outputs: [{ output_name: "out_file1", label: "final" }],
                });
                vi.mocked(getModule).mockResolvedValue({
                    tool_state: {},
                    inputs: [],
                    outputs: [{ name: "final", extensions: ["input"], optional: false }],
                    config_form: {},
                });

                await applyExtract();
                expect(stepStore.steps[2]?.workflow_outputs).toEqual([{ output_name: "final", label: "final" }]);

                undoRedoStore.undo();
                undoRedoStore.redo();
                expect(stepStore.steps[2]?.workflow_outputs).toEqual([{ output_name: "final", label: "final" }]);
            });

            it("keeps the parent's label for an output renamed in the review", async () => {
                const parentStep = {
                    ...stepStore.steps[2]!,
                    workflow_outputs: [{ output_name: "out_file1", label: "final" }],
                };
                stepStore.updateStep(parentStep);
                vi.mocked(getModule).mockResolvedValue({
                    tool_state: {},
                    inputs: [],
                    outputs: [{ name: "renamed", extensions: ["input"], optional: false }],
                    config_form: {},
                });
                const renamedInReview = {
                    ...partialWorkflow(),
                    steps: { 2: { ...parentStep, workflow_outputs: [{ output_name: "out_file1", label: "renamed" }] } },
                };

                await applyExtract(renamedInReview);

                expect(stepStore.steps[2]?.workflow_outputs).toEqual([{ output_name: "renamed", label: "final" }]);
            });

            it("ignores undo while the move is still running", async () => {
                let finishModule: (value: unknown) => void = () => {};
                vi.mocked(getModule).mockReturnValue(new Promise((resolve) => (finishModule = resolve)) as never);
                const before = getWorkflowSnapshot(workflow);

                const action = new ExtractSubworkflowAction(partialWorkflow(), [], [], { steps: [2], comments: [] });
                undoRedoStore.applyAction(action);
                await until(() => stepStore.steps[2]?.type === "subworkflow").toBe(true);
                const duringMove = getWorkflowSnapshot(workflow);

                undoRedoStore.undo();
                expect(getWorkflowSnapshot(workflow)).toEqual(duringMove);

                finishModule({ tool_state: {}, inputs: [], outputs: [], config_form: {} });
                await until(() => action.asyncOperationDone.value).toBe(true);
                undoRedoStore.undo();
                expect(getWorkflowSnapshot(workflow)).toEqual(before);
            });

            it("stops rolling back at a move that is still running", async () => {
                undoRedoStore.applyAction(
                    new AddToSelectionAction(commentStore, stateStore, { comments: [], steps: [2] }),
                );
                // the store keeps actions as reactive proxies, so take the entry the history panel would pass
                const earlierAction = undoRedoStore.undoActionStack.at(-1);
                expect(earlierAction).toBeDefined();

                vi.mocked(getModule).mockReturnValue(new Promise(() => {}) as never);
                undoRedoStore.applyAction(
                    new ExtractSubworkflowAction(partialWorkflow(), [], [], { steps: [2], comments: [] }),
                );
                await until(() => stepStore.steps[2]?.type === "subworkflow").toBe(true);
                const duringMove = getWorkflowSnapshot(workflow);

                undoRedoStore.rollBackTo(earlierAction as UndoRedoAction);

                expect(getWorkflowSnapshot(workflow)).toEqual(duringMove);
            });

            it("rolls back, records the error and leaves the undo history when it fails", async () => {
                vi.mocked(getModule).mockRejectedValue(new Error("module failed"));
                const before = getWorkflowSnapshot(workflow);
                const undoStackLength = undoRedoStore.undoStackLength;

                const action = await applyExtract();

                expect(action.asyncOperationError?.message).toBe("module failed");
                expect(action.services.deleteWorkflow).toHaveBeenCalledWith("stored-sub-id");
                expect(undoRedoStore.undoStackLength).toBe(undoStackLength);
                expect(getWorkflowSnapshot(workflow)).toEqual(before);
                undoRedoStore.undo();
                undoRedoStore.redo();
                expect(getWorkflowSnapshot(workflow)).toEqual(before);
            });
        });
    });

    describe("Step Actions", () => {
        it("LazyMutateStepAction", () => {
            const step = addStep();
            const action = new LazyMutateStepAction(stepStore, step.id, "annotation", "", "hello world");
            testUndoRedo(action);
        });

        it("UpdateStepAction", () => {
            const step = addStep();
            const action = new UpdateStepAction(
                stepStore,
                stateStore,
                step.id,
                {
                    outputs: step.outputs,
                },
                {
                    outputs: [{ name: "output", extensions: ["input"], type: "data", optional: true }],
                },
            );
            testUndoRedo(action);
        });

        it("InsertStepAction", () => {
            const step = mockToolStep(1);
            const action = new InsertStepAction(stepStore, stateStore, {
                contentId: "mock",
                name: "step",
                type: "tool",
                position: { left: 0, top: 0 },
            });
            action.updateStepData = step;
            testUndoRedo(action);
        });

        it("RemoveStepAction", () => {
            const step = addStep();
            const action = new RemoveStepAction(stepStore, stateStore, connectionStore, step);
            testUndoRedo(action);
        });

        it("CopyStepAction", () => {
            const step = addStep();
            const action = new CopyStepAction(stepStore, stateStore, step);
            testUndoRedo(action);
        });

        it("LazySetLabelAction", () => {
            const step = addStep();
            const action = new LazySetLabelAction(stepStore, stateStore, step.id, step.label, "custom_label");
            testUndoRedo(action);
        });

        it("LazySetOutputLabelAction", () => {
            const step = addStep();
            const action = new LazySetOutputLabelAction(stepStore, stateStore, step.id, null, "abc", [
                {
                    label: "abc",
                    output_name: "out_file1",
                },
            ]);

            testUndoRedo(action);
        });

        it("setInputDefaults merges consecutive edits into one undo entry", () => {
            const step = addStep();
            const { setInputDefaults } = useStepActions(stepStore, undoRedoStore, stateStore, connectionStore);
            const fileDefault = (location: string) => ({ input: { default: { class: "File", location } } });

            setInputDefaults(stepStore.getStep(step.id)!, fileDefault("h"));
            setInputDefaults(stepStore.getStep(step.id)!, fileDefault("ht"));
            setInputDefaults(stepStore.getStep(step.id)!, fileDefault("http"));
            undoRedoStore.flushLazyAction();

            expect(undoRedoStore.undoStackLength).toBe(1);
            expect(stepStore.getStep(step.id)?.in).toEqual(fileDefault("http"));
            undoRedoStore.undo();
            expect(stepStore.getStep(step.id)?.in).toBeUndefined();
        });

        it("ToggleStepSelectedAction", () => {
            const step = addStep();
            const action = new ToggleStepSelectedAction(stateStore, stepStore, step.id);
            testUndoRedo(action);
        });
    });
});

function resetStores(id = workflowId) {
    const stepStore = useWorkflowStepStore(id);
    const stateStore = useWorkflowStateStore(id);
    const connectionStore = useConnectionStore(id);
    const commentStore = useWorkflowCommentStore(id);
    const undoRedoStore = useUndoRedoStore(id);

    stepStore.$reset();
    stateStore.$reset();
    connectionStore.$reset();
    commentStore.$reset();
    undoRedoStore.$reset();

    return {
        stepStore,
        stateStore,
        commentStore,
        connectionStore,
        undoRedoStore,
    };
}

function deepToRaw<T>(value: T): T {
    const raw = toRaw(value);
    if (raw && typeof raw === "object") {
        if (Array.isArray(raw)) {
            return raw.map((item) => deepToRaw(item)) as T;
        } else {
            const result: any = {};
            for (const key in raw) {
                result[key] = deepToRaw(raw[key]);
            }
            return result;
        }
    }
    return raw;
}

function extractKeys<O extends object>(object: O, keys: (keyof O)[]): Partial<O> {
    const extracted: Partial<O> = {};

    keys.forEach((key) => {
        extracted[key] = deepToRaw(object[key]) as O[typeof key];
    });

    return extracted;
}

function getWorkflowSnapshot(workflow: Workflow, id = workflowId): object {
    const stepStore = useWorkflowStepStore(id);
    const stateStore = useWorkflowStateStore(id);
    const connectionStore = useConnectionStore(id);
    const commentStore = useWorkflowCommentStore(id);

    const state = {
        stepStoreState: extractKeys(stepStore, ["steps", "stepExtraInputs", "stepInputMapOver", "stepMapOver"]),
        stateStoreState: extractKeys(stateStore, [
            "inputTerminals",
            "outputTerminals",
            "stepPosition",
            "stepLoadingState",
            "report",
            "multiSelectedStepIds",
        ]),
        connectionStoreState: extractKeys(connectionStore, [
            "connections",
            "invalidConnections",
            "inputTerminalToOutputTerminals",
            "terminalToConnection",
            "stepToConnections",
        ]),
        commentStoreState: extractKeys(commentStore, ["commentsRecord", "multiSelectedCommentIds"]),
        workflowState: deepToRaw(workflow),
    };

    return structuredClone(state);
}
