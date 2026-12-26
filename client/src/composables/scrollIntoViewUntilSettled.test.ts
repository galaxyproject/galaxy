import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { scrollIntoViewUntilSettled } from "./scrollIntoViewUntilSettled";

const FRAME_MS = 16;

describe("scrollIntoViewUntilSettled", () => {
    let el: HTMLElement;
    let top: number;
    let scroll: ReturnType<typeof vi.fn<Element["scrollIntoView"]>>;

    beforeEach(() => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "requestAnimationFrame", "cancelAnimationFrame"] });
        el = document.createElement("div");
        top = 500;
        // Scrolling aligns the element with the top of the viewport.
        scroll = vi.fn<Element["scrollIntoView"]>(() => {
            top = 0;
        });
        el.scrollIntoView = scroll;
        el.getBoundingClientRect = () => ({ top }) as DOMRect;
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("scrolls the element back when content above it pushes it down", () => {
        const stop = scrollIntoViewUntilSettled(el);
        expect(scroll).toHaveBeenCalledOnce();
        expect(scroll).toHaveBeenCalledWith({ block: "start" });

        vi.advanceTimersByTime(FRAME_MS * 3);
        expect(scroll).toHaveBeenCalledOnce();

        top = 1033;
        vi.advanceTimersByTime(FRAME_MS);
        expect(scroll).toHaveBeenCalledTimes(2);
        expect(top).toBe(0);
        stop();
    });

    it("leaves an element that cannot reach the top where the scroll left it", () => {
        // A short page cannot scroll the element all the way up.
        scroll.mockImplementation(() => {
            top = 300;
        });
        const stop = scrollIntoViewUntilSettled(el);
        vi.advanceTimersByTime(FRAME_MS * 3);
        expect(scroll).toHaveBeenCalledOnce();
        stop();
    });

    it.each(["wheel", "touchstart", "keydown", "pointerdown"])("stops once the user interacts (%s)", (event) => {
        scrollIntoViewUntilSettled(el);
        window.dispatchEvent(new Event(event));
        top = 1033;
        vi.advanceTimersByTime(FRAME_MS * 3);
        expect(scroll).toHaveBeenCalledOnce();
    });

    it("stops after the settle time or when stopped", () => {
        scrollIntoViewUntilSettled(el, 1000);
        vi.advanceTimersByTime(1000);
        top = 1033;
        vi.advanceTimersByTime(FRAME_MS * 3);
        expect(scroll).toHaveBeenCalledOnce();

        scroll.mockClear();
        const stop = scrollIntoViewUntilSettled(el);
        stop();
        top = 1033;
        vi.advanceTimersByTime(FRAME_MS * 3);
        expect(scroll).toHaveBeenCalledOnce();
    });
});
