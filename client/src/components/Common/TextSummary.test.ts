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
});
