import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";

import {
    type InputCatcherEvent,
    useWorkflowEditorToolbarStore,
    type WorkflowEditorToolbarStore,
} from "./workflowEditorToolbarStore";

describe("workflowEditorToolbarStore", () => {
    let toolbarStore: WorkflowEditorToolbarStore;
    let received: InputCatcherEvent[];

    beforeEach(() => {
        setActivePinia(createPinia());
        toolbarStore = useWorkflowEditorToolbarStore("mock-workflow-id");
        received = [];
        toolbarStore.onInputCatcherEvent((event) => received.push(event));
    });

    it("passes input catcher events to its listeners and tracks if the pointer is pressed", () => {
        toolbarStore.emitInputCatcherEvent({ type: "pointerdown", position: [100, 200] });
        expect(toolbarStore.inputCatcherPressed).toBe(true);
        toolbarStore.emitInputCatcherEvent({ type: "pointerup" });
        expect(toolbarStore.inputCatcherPressed).toBe(false);
        expect(received).toEqual([{ type: "pointerdown", position: [100, 200] }, { type: "pointerup" }]);
    });

    it.each([
        ["input is disabled", () => (toolbarStore.inputCatcherTemporarilyDisabled = true)],
        ["another tool is selected", () => (toolbarStore.currentTool = "box_select")],
        ["the pointer is selected", () => (toolbarStore.currentTool = "pointer")],
    ])("interrupts a pressed pointer when %s", (_reason, change) => {
        toolbarStore.currentTool = "freehand_eraser";
        toolbarStore.emitInputCatcherEvent({ type: "pointerdown", position: [0, 0] });
        change();
        expect(toolbarStore.inputCatcherPressed).toBe(false);
        expect(received).toEqual([{ type: "pointerdown", position: [0, 0] }, { type: "interrupt" }]);
    });
});
