import type { WorkflowStores } from "@/composables/workflowStores";
import type { Vector } from "@/utils/geometry";

export interface ToolBehavior {
    pointerDown: (position: Vector) => void;
    pointerMove: (position: Vector) => void;
    pointerUp: () => void;
    pointerLeave?: () => void;
    interrupt: () => void;
}

export type ToolBehaviorFactory = (stores: WorkflowStores) => ToolBehavior;
