import type { Config } from "dompurify";
import { describe, expect, it, vi } from "vitest";

import { sanitizeSummaryHtml } from "./textSummaryHtml";

// On happy-dom DOMPurify stops at the first element it removes, so these tests check what the
// sanitizer is asked to do against a DOMPurify stand-in. TextSummary.test.ts runs the real one.
const { summaryInstance, createInstance } = vi.hoisted(() => {
    const summaryInstance = {
        sanitize: vi.fn((html: string, _config?: Config) => `clean(${html})`),
        addHook: vi.fn(),
    };
    return { summaryInstance, createInstance: vi.fn(() => summaryInstance) };
});

vi.mock("dompurify", () => ({ default: createInstance }));

type Hook = (node: Node) => void;

function relHook(): Hook {
    sanitizeSummaryHtml("");
    const calls = summaryInstance.addHook.mock.calls;
    expect(calls).toHaveLength(1);
    expect(calls[0]![0]).toBe("afterSanitizeAttributes");
    return calls[0]![1] as Hook;
}

describe("sanitizeSummaryHtml", () => {
    it("sanitizes with its own DOMPurify instance, created once", () => {
        expect(sanitizeSummaryHtml("<b>x</b>")).toBe("clean(<b>x</b>)");
        sanitizeSummaryHtml("<i>y</i>");

        expect(createInstance).toHaveBeenCalledTimes(1);
        expect(summaryInstance.addHook).toHaveBeenCalledTimes(1);
    });

    it("allows text formatting, lists, plain tables and links only", () => {
        sanitizeSummaryHtml("<b>x</b>");
        const config = summaryInstance.sanitize.mock.calls.at(-1)![1]!;
        const tags = config.ALLOWED_TAGS as string[];

        for (const tag of ["a", "b", "em", "code", "p", "h3", "ul", "li", "table", "td", "br"]) {
            expect(tags).toContain(tag);
        }
        for (const tag of [
            ...["img", "picture", "video", "audio", "source", "svg", "math", "iframe", "object", "embed"],
            ...["form", "input", "button", "select", "textarea", "details", "summary", "style", "script", "link"],
        ]) {
            expect(tags).not.toContain(tag);
        }
    });

    it("keeps the address, title and target of a link and no other attribute", () => {
        sanitizeSummaryHtml("<b>x</b>");
        const config = summaryInstance.sanitize.mock.calls.at(-1)![1]!;

        expect(config.ALLOWED_ATTR).toEqual(["href", "title", "target"]);
        expect(config.ALLOW_DATA_ATTR).toBe(false);
        expect(config.ALLOW_ARIA_ATTR).toBe(false);
    });

    it("stops a link that opens a new window from reaching its opener", () => {
        const hook = relHook();
        for (const target of ["_blank", "_BLANK", "docs"]) {
            const link = document.createElement("a");
            link.setAttribute("target", target);
            hook(link);
            expect(link.getAttribute("rel")).toBe("noopener noreferrer");
        }
    });

    it("leaves links without a target, same-window targets and text nodes alone", () => {
        const hook = relHook();
        const link = document.createElement("a");
        hook(link);
        expect(link.hasAttribute("rel")).toBe(false);
        for (const target of ["_self", "_top", "_parent"]) {
            const sameWindow = document.createElement("a");
            sameWindow.setAttribute("target", target);
            hook(sameWindow);
            expect(sameWindow.hasAttribute("rel")).toBe(false);
        }
        expect(() => hook(document.createTextNode("plain"))).not.toThrow();
    });
});
