import { onScopeDispose } from "vue";

import type { WorkflowStores } from "@/composables/workflowStores";
import type { EditorTool } from "@/stores/workflowEditorToolbarStore";

import type { ToolBehavior } from "./behaviors/toolBehavior";
import { modeTools } from "./toolRegistry";

export function useToolLogic(stores: WorkflowStores) {
    const { toolbarStore } = stores;

    const behaviors = new Map<EditorTool, ToolBehavior | undefined>(
        modeTools.map((tool) => [tool.name, tool.behavior?.(stores)]),
    );

    let activeBehavior: ToolBehavior | undefined;

    onScopeDispose(() => toolbarStore.emitInputCatcherEvent({ type: "interrupt" }));

    toolbarStore.onInputCatcherEvent((event) => {
        switch (event.type) {
            case "pointerdown":
                activeBehavior?.interrupt();
                activeBehavior = behaviors.get(toolbarStore.currentTool);
                activeBehavior?.pointerDown(event.position);
                break;
            case "pointermove":
                activeBehavior?.pointerMove(event.position);
                break;
            case "pointerup":
                activeBehavior?.pointerUp();
                break;
            case "pointerleave":
                activeBehavior?.pointerLeave?.();
                break;
            case "interrupt":
                activeBehavior?.interrupt();
                break;
        }
    });
}
