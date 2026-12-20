import { beforeEach, describe, expect, it, vi } from "vitest";

import { useRowTap } from "./useRowTap";

describe("useRowTap", () => {
    let row: HTMLDivElement;
    let label: HTMLSpanElement;
    let button: HTMLButtonElement;
    let enabled: boolean;
    const onTap = vi.fn();

    function press(target: Element, x: number, y: number) {
        target.dispatchEvent(new MouseEvent("pointerdown", { bubbles: true, clientX: x, clientY: y }));
    }

    function click(target: Element, x: number, y: number) {
        target.dispatchEvent(new MouseEvent("click", { bubbles: true, clientX: x, clientY: y }));
    }

    beforeEach(() => {
        onTap.mockClear();
        enabled = true;
        row = document.createElement("div");
        label = document.createElement("span");
        button = document.createElement("button");
        row.append(label, button);
        document.body.append(row);
        const { onPointerDown, onClick } = useRowTap(() => enabled, onTap);
        row.addEventListener("pointerdown", onPointerDown as EventListener);
        row.addEventListener("click", onClick);
    });

    it("reports a press and release in one place", () => {
        press(label, 10, 10);
        click(label, 12, 11);
        expect(onTap).toHaveBeenCalledTimes(1);
    });

    it("ignores the click that ends a drag", () => {
        press(label, 10, 10);
        click(label, 40, 60);
        expect(onTap).not.toHaveBeenCalled();
    });

    it("ignores a click on a control in the row", () => {
        press(button, 10, 10);
        click(button, 10, 10);
        expect(onTap).not.toHaveBeenCalled();
    });

    it("ignores a tap that began while it was disabled", () => {
        enabled = false;
        press(label, 10, 10);
        // the tap that selects a step enables its rows before the click arrives
        enabled = true;
        click(label, 10, 10);
        expect(onTap).not.toHaveBeenCalled();
    });
});
