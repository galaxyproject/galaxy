import katex from "katex";
import MarkdownIt from "markdown-it";
import { afterEach, describe, expect, it, vi } from "vitest";

import markdownItKatex from "./markdown-it-katex";

const md = MarkdownIt();
md.use(markdownItKatex, { throwOnError: false });

const SOURCE = '<img src="x">{x}';

describe("markdown-it-katex", () => {
    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("renders inline and block math with KaTeX", () => {
        const render = vi.spyOn(katex, "renderToString");
        md.render("$x^2$");
        md.render("$$x^2$$");
        expect(render.mock.calls.map((call) => call[0].trim())).toEqual(["x^2", "x^2"]);
    });

    it("shows math that KaTeX cannot render as text", () => {
        vi.spyOn(katex, "renderToString").mockImplementation(() => {
            throw new Error("KaTeX parse error");
        });
        for (const content of [`$${SOURCE}$`, `$$${SOURCE}$$`]) {
            const container = document.createElement("div");
            container.innerHTML = md.render(content);
            expect(container.querySelector("img")).toBeNull();
            expect(container.textContent.trim()).toBe(SOURCE);
        }
    });
});
