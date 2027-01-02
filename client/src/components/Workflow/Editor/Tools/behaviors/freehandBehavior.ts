import simplify from "simplify-js";

import { assertDefined } from "@/utils/assertions";
import { vecReduceFigures, vecSubtract, type Vector } from "@/utils/geometry";

import { AddCommentAction } from "../../Actions/commentActions";
import type { ToolBehaviorFactory } from "./toolBehavior";

export const freehandBehavior: ToolBehaviorFactory = ({ toolbarStore, commentStore, undoRedoStore }) => {
    let commentId: number | null = null;

    function finish() {
        if (commentId !== null) {
            const comment = commentStore.commentsRecord[commentId];
            assertDefined(comment);
            if (comment.type !== "freehand") {
                throw new Error("Comment is not of type freehand");
            }
            const points = comment.data.line.map(([x, y]) => ({ x, y }));
            const line = simplify(points, toolbarStore.commentOptions.smoothing).map(
                (point) => vecReduceFigures(vecSubtract([point.x, point.y], comment.position)) as Vector,
            );
            commentStore.changeData(comment.id, { ...comment.data, line });
            commentStore.changePosition(comment.id, vecReduceFigures(comment.position));
            commentStore.changeSize(comment.id, vecReduceFigures(comment.size));
            commentStore.clearJustCreated(comment.id);
            const finished = commentStore.commentsRecord[comment.id];
            assertDefined(finished);
            undoRedoStore.applyAction(new AddCommentAction(commentStore, finished));
        }
        commentId = null;
    }

    return {
        pointerDown(position) {
            const comment = {
                id: commentStore.highestCommentId + 1,
                position,
                size: [0, 0] as Vector,
                color: toolbarStore.commentOptions.color,
                type: "freehand" as const,
                data: { thickness: toolbarStore.commentOptions.lineThickness, line: [position] },
            };
            commentStore.createComment(comment);
            commentId = comment.id;
        },
        pointerMove(position) {
            if (commentId !== null) {
                commentStore.addPoint(commentId, position);
            }
        },
        pointerUp: finish,
        pointerLeave: finish,
        interrupt: finish,
    };
};
