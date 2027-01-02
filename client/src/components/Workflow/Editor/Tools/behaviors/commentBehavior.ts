import type { WorkflowComment } from "@/stores/workflowEditorCommentStore";
import type { EditorTool, WorkflowEditorToolbarStore } from "@/stores/workflowEditorToolbarStore";
import { assertDefined } from "@/utils/assertions";
import { rectFromPoints, vecSnap, type Vector } from "@/utils/geometry";

import { AddCommentAction } from "../../Actions/commentActions";
import type { ToolBehaviorFactory } from "./toolBehavior";

type CommentOptions = WorkflowEditorToolbarStore["commentOptions"];
type BoxComment = Exclude<WorkflowComment, { type: "freehand" }>;
type InitialComment = Pick<BoxComment, "type" | "data">;

function createCommentBehavior(initialComment: (options: CommentOptions) => InitialComment): ToolBehaviorFactory {
    return ({ toolbarStore, commentStore, undoRedoStore }) => {
        let drawing: { commentId: number; start: Vector; tool: EditorTool } | null = null;

        function finish() {
            if (drawing) {
                const { commentId, tool } = drawing;
                drawing = null;
                const comment = commentStore.commentsRecord[commentId];
                assertDefined(comment);
                undoRedoStore.applyAction(new AddCommentAction(commentStore, comment));
                if (toolbarStore.currentTool === tool) {
                    toolbarStore.currentTool = "pointer";
                }
            }
        }

        return {
            pointerDown(position) {
                const commentId = commentStore.highestCommentId + 1;
                commentStore.createComment({
                    id: commentId,
                    position,
                    size: [0, 0],
                    color: toolbarStore.commentOptions.color,
                    ...initialComment(toolbarStore.commentOptions),
                });
                drawing = { commentId, start: position, tool: toolbarStore.currentTool };
            },
            pointerMove(position) {
                if (drawing) {
                    const snap = (point: Vector) =>
                        toolbarStore.snapActive ? vecSnap(point, toolbarStore.snapDistance) : point;
                    const { x, y, width, height } = rectFromPoints(snap(drawing.start), snap(position));
                    commentStore.changePosition(drawing.commentId, [x, y]);
                    commentStore.changeSize(drawing.commentId, [width, height]);
                }
            },
            pointerUp: finish,
            interrupt: finish,
        };
    };
}

export const textCommentBehavior = createCommentBehavior((options) => ({
    type: "text",
    data: {
        size: options.textSize,
        text: "Enter Text",
        bold: options.bold || undefined,
        italic: options.italic || undefined,
    },
}));

export const markdownCommentBehavior = createCommentBehavior(() => ({
    type: "markdown",
    data: { text: "*Enter Text*" },
}));

export const frameCommentBehavior = createCommentBehavior(() => ({
    type: "frame",
    data: { title: "Frame" },
}));
