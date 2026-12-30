import { getLocalVue } from "@tests/jest/helpers";
import { mount } from "@vue/test-utils";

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

    it("drops images, media, forms and frames from an HTML description and keeps their text", () => {
        const description =
            'Reads <img src="https://example.org/pixel.png" alt="pixel">' +
            '<video src="https://example.org/clip.mp4" autoplay>clip</video>' +
            '<audio src="https://example.org/clip.mp3"></audio>' +
            '<svg><circle r="1"></circle></svg><math><mi>x</mi></math>' +
            '<iframe src="https://example.org"></iframe>' +
            '<form action="/"><input name="q"><button>go</button></form>' +
            "<details><summary>more</summary>hidden</details> mapped";
        const paragraph = mountSummary({ description, isHtml: true }).find(".html-paragraph");

        expect(paragraph.element.children.length).toBe(0);
        expect(paragraph.text()).toBe("Reads gomorehidden mapped");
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
        "&#106;avascript:alert(1)",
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
