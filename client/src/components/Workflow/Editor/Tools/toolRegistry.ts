import { faMarkdown } from "@fortawesome/free-brands-svg-icons";
import {
    faEraser,
    faMagnet,
    faMousePointer,
    faObjectGroup,
    faPen,
    type IconDefinition,
} from "@fortawesome/free-solid-svg-icons";
import { SquareDashed, Type, Workflow } from "@lucide/vue";
import type { Component } from "vue";

import type { WorkflowStores } from "@/composables/workflowStores";
import type { EditorTool } from "@/stores/workflowEditorToolbarStore";

import { AutoLayoutAction } from "../Actions/stepActions";
import { boxSelectBehavior } from "./behaviors/boxSelectBehavior";
import { frameCommentBehavior, markdownCommentBehavior, textCommentBehavior } from "./behaviors/commentBehavior";
import { freehandBehavior } from "./behaviors/freehandBehavior";
import type { ToolBehaviorFactory } from "./behaviors/toolBehavior";

import BoxSelectModeOption from "./Options/BoxSelectModeOption.vue";
import ColorOption from "./Options/ColorOption.vue";
import FreehandStrokeOptions from "./Options/FreehandStrokeOptions.vue";
import RemoveFreehandOption from "./Options/RemoveFreehandOption.vue";
import SnapDistanceOption from "./Options/SnapDistanceOption.vue";
import TextSizeOption from "./Options/TextSizeOption.vue";
import TextStyleOption from "./Options/TextStyleOption.vue";

export const optionComponents = {
    boxSelectMode: BoxSelectModeOption,
    color: ColorOption,
    freehandStroke: FreehandStrokeOptions,
    removeFreehand: RemoveFreehandOption,
    snapDistance: SnapDistanceOption,
    textSize: TextSizeOption,
    textStyle: TextStyleOption,
};

interface BaseTool {
    name: string;
    title: string;
    icon: IconDefinition | Component;
    shortcut: number;
}

/** Stays selected, and receives the pointer input on the canvas */
interface ModeTool extends BaseTool {
    kind: "mode";
    name: EditorTool;
    options: (keyof typeof optionComponents)[];
    behavior?: ToolBehaviorFactory;
    onActivate?: (stores: WorkflowStores) => void;
}

/** Runs immediately, without changing the selected tool */
interface CommandTool extends BaseTool {
    kind: "command";
    run: (stores: WorkflowStores) => void;
    isActive?: (stores: WorkflowStores) => boolean;
    activeTitle?: string;
}

type Tool = ModeTool | CommandTool;

export const toolGroups: Tool[][] = [
    [
        {
            kind: "mode",
            name: "pointer",
            title: "Pointer Tool",
            icon: faMousePointer,
            shortcut: 1,
            options: ["snapDistance"],
        },
        {
            kind: "command",
            name: "toggle_snap",
            title: "Activate snapping",
            activeTitle: "Deactivate snapping",
            icon: faMagnet,
            shortcut: 2,
            isActive: ({ toolbarStore }) => toolbarStore.snapActive,
            run: ({ toolbarStore }) => {
                toolbarStore.snapActive = !toolbarStore.snapActive;
            },
        },
    ],
    [
        {
            kind: "mode",
            name: "text_comment",
            title: "Text comment",
            icon: Type,
            shortcut: 3,
            options: ["snapDistance", "textStyle", "color", "textSize"],
            behavior: textCommentBehavior,
        },
        {
            kind: "mode",
            name: "markdown_comment",
            title: "Markdown comment",
            icon: faMarkdown,
            shortcut: 4,
            options: ["snapDistance", "color"],
            behavior: markdownCommentBehavior,
        },
        {
            kind: "mode",
            name: "frame_comment",
            title: "Frame comment",
            icon: faObjectGroup,
            shortcut: 5,
            options: ["snapDistance", "color"],
            behavior: frameCommentBehavior,
        },
    ],
    [
        {
            kind: "mode",
            name: "freehand_pen",
            title: "Freehand Pen",
            icon: faPen,
            shortcut: 6,
            options: ["color", "freehandStroke", "removeFreehand"],
            behavior: freehandBehavior,
        },
        {
            kind: "mode",
            name: "freehand_eraser",
            title: "Freehand Eraser",
            icon: faEraser,
            shortcut: 7,
            options: ["removeFreehand"],
        },
    ],
    [
        {
            kind: "mode",
            name: "box_select",
            title: "Box Select",
            icon: SquareDashed,
            shortcut: 8,
            options: ["boxSelectMode"],
            behavior: boxSelectBehavior,
            onActivate: ({ toolbarStore }) => {
                toolbarStore.boxSelectMode = "add";
            },
        },
    ],
    [
        {
            kind: "command",
            name: "auto_layout",
            title: "Auto Layout",
            icon: Workflow,
            shortcut: 9,
            run: ({ undoRedoStore, workflowId }) => undoRedoStore.applyAction(new AutoLayoutAction(workflowId)),
        },
    ],
];

export const tools = toolGroups.flat();

export const modeTools = tools.filter((tool): tool is ModeTool => tool.kind === "mode");

export function activateTool(tool: Tool, stores: WorkflowStores) {
    if (tool.kind === "mode") {
        tool.onActivate?.(stores);
        stores.toolbarStore.currentTool = tool.name;
    } else {
        tool.run(stores);
    }
}

export function isToolPressed(tool: Tool, stores: WorkflowStores) {
    return tool.kind === "mode" ? stores.toolbarStore.currentTool === tool.name : tool.isActive?.(stores);
}

export function toolTitle(tool: Tool, stores: WorkflowStores) {
    const title = (tool.kind === "command" && tool.isActive?.(stores) && tool.activeTitle) || tool.title;
    return `${title} (Ctrl + ${tool.shortcut})`;
}
