import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import TextSummary from "./TextSummary.vue";

const DESCRIPTION = 'Trimmed <b onclick="alert(1)">paired</b> reads<script>alert(1)</script>';

function mountSummary(propsData: Record<string, unknown>) {
    return mount(TextSummary as object, { localVue: getLocalVue(), propsData });
}

describe("TextSummary", () => {
    it("renders the description as text by default", () => {
        const paragraph = mountSummary({ description: DESCRIPTION }).find(".html-paragraph");

        expect(paragraph.element.children.length).toBe(0);
        expect(paragraph.text()).toBe(DESCRIPTION);
    });

    it("renders the description as HTML without event handlers or scripts when isHtml is set", () => {
        const paragraph = mountSummary({ description: DESCRIPTION, isHtml: true }).find(".html-paragraph");

        expect(paragraph.find("b").text()).toBe("paired");
        expect(paragraph.find("b").attributes("onclick")).toBeUndefined();
        expect(paragraph.find("script").exists()).toBe(false);
        expect(paragraph.text()).toBe("Trimmed paired reads");
    });

    it("keeps the target of a link and stops a new window from reaching its opener", () => {
        const description =
            '<a href="https://example.org" target="_blank">new</a>' +
            '<a href="https://example.org" target="docs" rel="nofollow">named</a>' +
            '<a href="https://example.org" target="_self">self</a>' +
            '<a href="https://example.org">plain</a>';
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph");
        const link = (text: string) =>
            paragraph
                .findAll("a")
                .filter((a) => a.text() === text)
                .at(0);

        expect(link("new").attributes()).toMatchObject({ target: "_blank", rel: "noopener noreferrer" });
        expect(link("named").attributes()).toMatchObject({ target: "docs", rel: "noopener noreferrer" });
        expect(link("self").attributes("target")).toBe("_self");
        expect(link("self").attributes("rel")).toBeUndefined();
        expect(link("plain").attributes("target")).toBeUndefined();
        expect(link("plain").attributes("rel")).toBeUndefined();
    });

    it("drops style, class and id attributes from an HTML description", () => {
        const description = '<p id="masthead" class="position-fixed w-100" style="position: fixed; top: 0">Mapped</p>';
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph p");

        expect(paragraph.text()).toBe("Mapped");
        expect(paragraph.attributes()).toEqual({});
    });

    it("keeps text formatting, lists and links of an HTML description", () => {
        const description =
            "<h3>Mapping</h3><p>Maps <b>paired</b> and <em>single</em> reads</p>" +
            '<ul><li>trims</li><li>maps</li></ul><a href="https://example.org/docs" title="Manual">manual</a>';
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph");

        expect(paragraph.find("h3").text()).toBe("Mapping");
        expect(paragraph.find("b").text()).toBe("paired");
        expect(paragraph.find("em").text()).toBe("single");
        expect(paragraph.findAll("ul li").wrappers.map((item) => item.text())).toEqual(["trims", "maps"]);
        expect(paragraph.find("a").attributes()).toEqual({ href: "https://example.org/docs", title: "Manual" });
    });

    // One removed element per description: on happy-dom DOMPurify stops at the first element it removes.
    // The elements name no address, because happy-dom would request it.
    // textSummaryHtml.test.ts checks the list of allowed tags.
    it.each([
        ["img", '<img alt="pixel">'],
        ["video", "<video autoplay>clip</video>"],
        ["audio", "<audio controls></audio>"],
        ["iframe", '<iframe srcdoc="frame"></iframe>'],
        ["form", '<form action="/">go</form>'],
        ["input", '<input name="q">'],
        ["button", "<button>go</button>"],
        ["details", "<details>hidden</details>"],
    ])("drops <%s> from an HTML description", (tag, markup) => {
        const description = `Reads ${markup} mapped`;
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph");

        expect(paragraph.find(tag).exists()).toBe(false);
        expect(paragraph.element.children.length).toBe(0);
        expect(paragraph.text()).toMatch(/^Reads .*mapped$/);
    });

    it("drops data, aria and layout attributes from an HTML description", () => {
        const description =
            '<p data-toggle="modal" aria-hidden="true" align="center" width="900" name="location" lang="en">Mapped</p>';
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph p");

        expect(paragraph.text()).toBe("Mapped");
        expect(paragraph.attributes()).toEqual({});
    });

    it.each([
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        " javascript:alert(1)",
        "java\tscript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
    ])("drops the link address %s", (href) => {
        const description = `<a href="${href}">link</a>`;
        const link = mountSummary({ description, isHtml: true }).find(".html-paragraph a");

        expect(link.text()).toBe("link");
        expect(link.attributes("href")).toBeUndefined();
    });
});
