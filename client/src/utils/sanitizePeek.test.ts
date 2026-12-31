import { describe, expect, it } from "vitest";

import { sanitizePeek } from "./sanitizePeek";

function parse(peek: string) {
    const container = document.createElement("div");
    container.innerHTML = sanitizePeek(peek);
    return container;
}

describe("sanitizePeek", () => {
    it("keeps a table and its layout attributes", () => {
        const peek = '<table cellspacing="0" cellpadding="3"><tr><th colspan="2">1.Chrom</th></tr></table>';
        const container = parse(peek);
        expect(container.querySelector("table")?.getAttribute("cellpadding")).toBe("3");
        expect(container.querySelector("th")?.getAttribute("colspan")).toBe("2");
        expect(container.textContent).toBe("1.Chrom");
    });

    it("drops every attribute a table does not need", () => {
        const container = parse(
            '<table><tr><td style="position: fixed" class="c" id="i" data-x="1" aria-label="l" onclick="alert(1)">' +
                "cell</td></tr></table>",
        );
        expect(container.querySelector("td")?.attributes.length).toBe(0);
        expect(container.textContent).toBe("cell");
    });

    it.each([
        ["a", '<a href="https://example.org">link</a>'],
        ["img", '<img src="https://example.org/x.png">'],
        ["script", "<script>alert(1)</script>"],
    ])("drops <%s>", (tag, markup) => {
        const container = parse(`<table><tr><td>before ${markup} after</td></tr></table>`);
        expect(container.querySelector(tag)).toBeNull();
        expect(container.querySelector("td")).not.toBeNull();
    });

    it("returns an empty string for a missing peek", () => {
        expect(sanitizePeek(null)).toBe("");
        expect(sanitizePeek(undefined)).toBe("");
    });
});
