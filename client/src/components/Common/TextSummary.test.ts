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
        expect(link("named").attributes()).toMatchObject({ target: "docs", rel: "nofollow noopener noreferrer" });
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
});
