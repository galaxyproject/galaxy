import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { type EffectScope, effectScope } from "vue";

import { useWorkflowStores, type WorkflowStores } from "@/composables/workflowStores";
import type { NewStep } from "@/stores/workflowStepStore";
import type { Vector } from "@/utils/geometry";

import { createMockStepPosition } from "../test_fixtures";
import { useToolLogic } from "./useToolLogic";

const STEP: Omit<NewStep, "position"> = {
    type: "data_input",
    name: "Input",
    input_connections: {},
    inputs: [],
    outputs: [],
    workflow_outputs: [],
    post_job_actions: {},
    tool_state: {},
};
const NO_BOX = { x: 0, y: 0, width: 0, height: 0 };

let scope: EffectScope;
let stores: WorkflowStores;

beforeEach(() => {
    setActivePinia(createPinia());
    stores = useWorkflowStores("tool-logic-test");
    stores.toolbarStore.snapActive = false;
    scope = effectScope();
    scope.run(() => useToolLogic(stores));
});

afterEach(() => scope.stop());

function drag(...[start, ...path]: [Vector, ...Vector[]]) {
    stores.toolbarStore.emitInputCatcherEvent({ type: "pointerdown", position: start });
    path.forEach(move);
}

function move(position: Vector) {
    stores.toolbarStore.emitInputCatcherEvent({ type: "pointermove", position });
}

function end(type: "pointerup" | "pointerleave" = "pointerup") {
    stores.toolbarStore.emitInputCatcherEvent({ type });
}

describe("comment tools", () => {
    it.each([
        ["text_comment", "text"],
        ["markdown_comment", "markdown"],
        ["frame_comment", "frame"],
    ] as const)("%s draws one undoable comment and returns to the pointer", (tool, type) => {
        const { commentStore, toolbarStore, undoRedoStore } = stores;
        toolbarStore.currentTool = tool;
        drag([50, 40], [10, 10]);
        end();

        expect(commentStore.comments).toHaveLength(1);
        expect(commentStore.comments[0]).toMatchObject({ type, position: [10, 10], size: [40, 30] });
        expect(toolbarStore.currentTool).toBe("pointer");
        expect(undoRedoStore.undoStackLength).toBe(1);

        undoRedoStore.undo();
        expect(commentStore.comments).toHaveLength(0);
        undoRedoStore.redo();
        expect(commentStore.comments[0]).toMatchObject({ type, position: [10, 10], size: [40, 30] });
    });

    it("snaps the drawn box", () => {
        stores.toolbarStore.snapActive = true;
        stores.toolbarStore.snapDistance = 10;
        stores.toolbarStore.currentTool = "frame_comment";
        drag([12, 13], [47, 38]);
        expect(stores.commentStore.comments[0]).toMatchObject({ position: [10, 10], size: [40, 30] });
    });

    it("keeps an unfinished comment, once, when the tool changes", () => {
        stores.toolbarStore.currentTool = "frame_comment";
        drag([0, 0], [30, 30]);
        stores.toolbarStore.currentTool = "text_comment";
        move([90, 90]);
        expect(stores.commentStore.comments).toHaveLength(1);
        expect(stores.commentStore.comments[0]).toMatchObject({ type: "frame", size: [30, 30] });
        expect(stores.undoRedoStore.undoStackLength).toBe(1);
        expect(stores.toolbarStore.currentTool).toBe("text_comment");
    });
});

describe("interrupted comment tools", () => {
    beforeEach(() => {
        stores.toolbarStore.currentTool = "frame_comment";
    });

    it("finishes the comment when input is disabled while drawing", () => {
        drag([0, 0], [30, 30]);
        stores.toolbarStore.inputCatcherTemporarilyDisabled = true;
        stores.toolbarStore.inputCatcherTemporarilyDisabled = false;
        move([90, 90]);
        expect(stores.commentStore.comments).toHaveLength(1);
        expect(stores.commentStore.comments[0]).toMatchObject({ size: [30, 30] });
        expect(stores.undoRedoStore.undoStackLength).toBe(1);
        expect(stores.toolbarStore.currentTool).toBe("pointer");
    });

    it("keeps the tool when nothing was drawn yet", () => {
        stores.toolbarStore.inputCatcherTemporarilyDisabled = true;
        expect(stores.toolbarStore.currentTool).toBe("frame_comment");
    });

    it("continues when the pointer leaves the canvas and returns", () => {
        drag([0, 0], [30, 30]);
        end("pointerleave");
        move([50, 40]);
        end();
        expect(stores.commentStore.comments).toHaveLength(1);
        expect(stores.commentStore.comments[0]).toMatchObject({ size: [50, 40] });
    });
});

describe("freehand tool", () => {
    beforeEach(() => {
        stores.toolbarStore.currentTool = "freehand_pen";
    });

    it.each([
        ["the pointer is released", () => end()],
        ["the pointer leaves the canvas", () => end("pointerleave")],
        ["input is disabled", () => (stores.toolbarStore.inputCatcherTemporarilyDisabled = true)],
        ["the tool changes", () => (stores.toolbarStore.currentTool = "pointer")],
    ])("finishes the stroke when %s", (_reason, finish) => {
        drag([100, 100], [110, 90], [120, 110]);
        finish();
        move([500, 500]);

        expect(stores.commentStore.comments).toHaveLength(1);
        expect(stores.commentStore.comments[0]).toMatchObject({
            type: "freehand",
            position: [100, 90],
            size: [20, 20],
            data: {
                line: [
                    [0, 10],
                    [10, 0],
                    [20, 20],
                ],
            },
        });
        expect(stores.undoRedoStore.undoStackLength).toBe(1);
    });

    it("draws separate strokes without leaving the tool", () => {
        drag([0, 0], [10, 10]);
        end();
        drag([50, 50], [60, 60]);
        end();
        expect(stores.commentStore.comments).toHaveLength(2);
        expect(stores.undoRedoStore.undoStackLength).toBe(2);
        expect(stores.toolbarStore.currentTool).toBe("freehand_pen");
    });
});

describe("box select tool", () => {
    beforeEach(() => {
        const frame = { type: "frame", size: [10, 10], color: "none", data: { title: "Frame" } } as const;
        stores.commentStore.addComments([
            { ...frame, id: 0, position: [20, 20], size: [10, 10] },
            { ...frame, id: 1, position: [200, 200], size: [10, 10] },
        ]);
        stores.toolbarStore.currentTool = "box_select";
    });

    it("adds and removes what the box contains", () => {
        drag([0, 0], [50, 50]);
        expect(stores.toolbarStore.boxSelectRect).toEqual({ x: 0, y: 0, width: 50, height: 50 });
        end();
        expect(stores.commentStore.multiSelectedCommentIds).toEqual([0]);
        expect(stores.toolbarStore.boxSelectRect).toEqual(NO_BOX);

        stores.toolbarStore.boxSelectMode = "remove";
        drag([0, 0], [50, 50]);
        end();
        expect(stores.commentStore.multiSelectedCommentIds).toEqual([]);
    });

    it("selects steps which are fully inside of the box by their rendered size", () => {
        const { stateStore, stepStore, toolbarStore } = stores;
        const addStep = (id: number, left: number, top: number) => {
            stepStore.addStep({ ...STEP, id, position: { left, top } });
            stateStore.stepPosition[id] = createMockStepPosition(200, 100);
        };
        addStep(0, 300, 300);
        addStep(1, 350, 300);
        addStep(2, 300, 350);

        drag([290, 290], [510, 410]);
        end();
        expect(stateStore.multiSelectedStepIds).toEqual([0]);

        drag([290, 290], [550, 450]);
        end();
        expect(stateStore.multiSelectedStepIds).toEqual([0, 1, 2]);

        toolbarStore.boxSelectMode = "remove";
        drag([340, 290], [550, 450]);
        end();
        expect(stateStore.multiSelectedStepIds).toEqual([0, 2]);
    });

    it("cancels the selection when input is disabled", () => {
        drag([0, 0], [50, 50]);
        stores.toolbarStore.inputCatcherTemporarilyDisabled = true;
        expect(stores.toolbarStore.boxSelectRect).toEqual(NO_BOX);

        stores.toolbarStore.inputCatcherTemporarilyDisabled = false;
        move([60, 60]);
        expect(stores.toolbarStore.boxSelectRect).toEqual(NO_BOX);
        end();
        expect(stores.commentStore.multiSelectedCommentIds).toEqual([]);
        expect(stores.undoRedoStore.undoStackLength).toBe(0);
    });

    it("continues when the pointer leaves the canvas and returns", () => {
        drag([0, 0], [10, 10]);
        end("pointerleave");
        move([50, 50]);
        end();
        expect(stores.commentStore.multiSelectedCommentIds).toEqual([0]);
    });

    it("clears the box when the tool changes", () => {
        drag([0, 0], [50, 50]);
        stores.toolbarStore.currentTool = "pointer";
        expect(stores.toolbarStore.boxSelectRect).toEqual(NO_BOX);
    });
});

describe("disposal", () => {
    it("keeps an unfinished comment and stops handling input", () => {
        stores.toolbarStore.currentTool = "frame_comment";
        drag([0, 0], [30, 30]);
        scope.stop();
        expect(stores.commentStore.comments).toHaveLength(1);
        expect(stores.undoRedoStore.undoStackLength).toBe(1);
        expect(stores.toolbarStore.inputCatcherPressed).toBe(false);

        stores.toolbarStore.currentTool = "frame_comment";
        drag([50, 50], [90, 90]);
        expect(stores.commentStore.comments).toHaveLength(1);
    });

    it("finishes an unfinished stroke", () => {
        stores.toolbarStore.currentTool = "freehand_pen";
        drag([0, 0], [30, 30]);
        scope.stop();
        expect(stores.undoRedoStore.undoStackLength).toBe(1);
        expect(stores.commentStore.isJustCreated(0)).toBe(false);
    });

    it("clears an unfinished box", () => {
        stores.toolbarStore.currentTool = "box_select";
        drag([0, 0], [30, 30]);
        scope.stop();
        expect(stores.toolbarStore.boxSelectRect).toEqual(NO_BOX);
    });
});
