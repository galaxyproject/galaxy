import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import DidYouMean from "./DidYouMean.vue";

const SUGGESTION = '[data-description="did you mean suggestion"]';

describe("DidYouMean", () => {
    it("renders the suggestion as a keyboard operable button named by its visible term", () => {
        const wrapper = mount(DidYouMean, { props: { term: "filter" } });

        const link = wrapper.find(SUGGESTION);
        expect(link.element.tagName).toBe("BUTTON");
        expect(link.attributes("type")).toBe("button");
        expect(link.attributes("href")).toBeUndefined();
        expect(link.attributes("aria-label")).toBeUndefined();
        expect(link.element.textContent).toBe("filter");
        expect(wrapper.text()).toBe("Did you mean filter?");
    });

    it("emits select with the term when the suggestion is clicked", async () => {
        const wrapper = mount(DidYouMean, { props: { term: "filter" } });

        await wrapper.find(SUGGESTION).trigger("click");

        expect(wrapper.emitted("select")).toEqual([["filter"]]);
    });

    it("keeps a polite live region mounted, empty without a term", async () => {
        const wrapper = mount(DidYouMean, { props: { term: null } });

        expect(wrapper.attributes("aria-live")).toBe("polite");
        expect(wrapper.find(SUGGESTION).exists()).toBe(false);
        expect(wrapper.text()).toBe("");

        await wrapper.setProps({ term: "filter" });

        expect(wrapper.attributes("aria-live")).toBe("polite");
        expect(wrapper.find(SUGGESTION).exists()).toBe(true);
    });

    it("leaves the live region node untouched when the term stays the same", async () => {
        const wrapper = mount(DidYouMean, { props: { term: "filter" } });
        const textNode = wrapper.find(SUGGESTION).element.firstChild;

        await wrapper.setProps({ term: "filter" });

        expect(wrapper.find(SUGGESTION).element.firstChild).toBe(textNode);
        expect(wrapper.text()).toBe("Did you mean filter?");
    });
});
