const USER_SCROLL_EVENTS = ["wheel", "touchstart", "keydown", "pointerdown"] as const;

/**
 * Scroll `el` to the top of its scroll containers and keep it there while the page settles.
 *
 * Content above `el` that is still loading (for example sibling items rendered as placeholders)
 * grows after a one-off scroll and pushes `el` down, possibly out of view. Every animation frame
 * this checks whether `el` moved and, if so, scrolls it back. It stops once the user scrolls,
 * clicks or presses a key, after `settleMs`, or when the returned function is called.
 */
export function scrollIntoViewUntilSettled(el: HTMLElement, settleMs = 10000): () => void {
    let frame = 0;
    let top = scrollToTop();

    function scrollToTop() {
        el.scrollIntoView({ block: "start" });
        return el.getBoundingClientRect().top;
    }

    function check() {
        if (Math.abs(el.getBoundingClientRect().top - top) >= 1) {
            top = scrollToTop();
        }
        frame = requestAnimationFrame(check);
    }

    const timeout = setTimeout(stop, settleMs);
    for (const event of USER_SCROLL_EVENTS) {
        window.addEventListener(event, stop, { capture: true, passive: true });
    }
    frame = requestAnimationFrame(check);

    function stop() {
        cancelAnimationFrame(frame);
        clearTimeout(timeout);
        for (const event of USER_SCROLL_EVENTS) {
            window.removeEventListener(event, stop, { capture: true });
        }
    }

    return stop;
}
