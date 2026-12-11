export function selectAllText(element: HTMLElement) {
    element.focus();

    if (element instanceof HTMLTextAreaElement) {
        element.select();
    } else {
        const range = document.createRange();
        range.selectNodeContents(element);
        window.getSelection()?.removeAllRanges();
        window.getSelection()?.addRange(range);
        deselectOnClick();
    }
}

function deselectOnClick() {
    const listener = () => {
        window.getSelection()?.removeAllRanges();
        window.removeEventListener("click", listener, { capture: true });
    };

    window.addEventListener("click", listener, { capture: true });
}

/**
 * Keep focus where it is when a button inside a comment is pressed.
 *
 * Safari and Firefox on macOS don't focus a clicked button, so focus would drop to the body,
 * and the comment's controls, shown only while focus is within the comment, would vanish
 * before the click lands.
 */
export function keepFocusOnButtonPress(event: MouseEvent) {
    if (event.target instanceof Element && event.target.closest("button")) {
        event.preventDefault();
    }
}
