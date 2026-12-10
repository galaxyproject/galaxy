export interface Size {
    width: number;
    height: number;
}

export interface Rect extends Size {
    x: number;
    y: number;
}

/** Space (px) left around the graph when it is fitted to the canvas. */
const FIT_PADDING = 40;

/**
 * Zoom level that fits `content` into `view` with some padding, never zooming
 * in past 100% or out past `minZoom`. `null` when either has no size yet
 * (e.g. the canvas is in a hidden tab).
 */
export function fitZoom(content: Size, view: Size, minZoom: number): number | null {
    if (view.width <= 0 || view.height <= 0 || content.width <= 0 || content.height <= 0) {
        return null;
    }
    const fit = Math.min((view.width - FIT_PADDING) / content.width, (view.height - FIT_PADDING) / content.height);
    return Math.max(minZoom, Math.min(1, fit));
}

function intersects(a: Rect, b: Rect): boolean {
    return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

/** Whether `rect` lies fully inside `view` and overlaps none of `obstructions`. */
export function isRectClear(rect: Rect, view: Rect, obstructions: Rect[] = []): boolean {
    const inside =
        rect.x >= view.x &&
        rect.y >= view.y &&
        rect.x + rect.width <= view.x + view.width &&
        rect.y + rect.height <= view.y + view.height;
    return inside && !obstructions.some((obstruction) => intersects(rect, obstruction));
}
