import MarkdownIt from "markdown-it";

import markdownItKatex from "./markdown-it-katex";

const md = MarkdownIt();
md.use(markdownItKatex, { throwOnError: false });

// Nested too deeply for KaTeX to parse, so the plugin falls back to showing the source.
const DEPTH = 20000;
const unparsable = `<img src="x">${"{".repeat(DEPTH)}x${"}".repeat(DEPTH)}`;

describe("markdown-it-katex", () => {
    it("renders inline and block math", () => {
        expect(md.render("$x^2$")).toContain('class="katex"');
        expect(md.render("$$x^2$$")).toContain('class="katex-display"');
    });

    it("shows math that cannot be rendered as text", () => {
        for (const content of [`$${unparsable}$`, `$$${unparsable}$$`]) {
            const container = document.createElement("div");
            container.innerHTML = md.render(content);
            expect(container.querySelector("img")).toBeNull();
            expect(container.textContent.startsWith('<img src="x">{')).toBe(true);
        }
    });
});
