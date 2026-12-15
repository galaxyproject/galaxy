import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import SearchField from "./SearchField.vue";

const localVue = getLocalVue();

function mountField(typingDelay = 1000) {
    return mount(SearchField as object, { props: { typingDelay }, global: localVue });
}

describe("SearchField", () => {
    afterEach(() => {
        vi.useRealTimers();
    });

    it("renders a GFormInput search field", () => {
        const input = mountField().find("#filterInput");
        expect(input.classes()).toContain("g-form-input");
        expect(input.attributes("type")).toBe("search");
        expect(input.attributes("placeholder")).toBe("Search");
    });

    it("searches right away on Enter", async () => {
        const wrapper = mountField();
        const input = wrapper.find("#filterInput");

        await input.setValue("fastq");
        await input.trigger("keyup.enter");

        expect(wrapper.emitted("updateSearch")).toEqual([["fastq"]]);
    });

    it("searches after the typing delay", async () => {
        vi.useFakeTimers();
        const wrapper = mountField(500);

        await wrapper.find("#filterInput").setValue("fastq");
        expect(wrapper.emitted("updateSearch")).toBeUndefined();

        vi.advanceTimersByTime(500);

        expect(wrapper.emitted("updateSearch")).toEqual([["fastq"]]);
    });
});
