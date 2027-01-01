import { getLocalVue } from "@tests/vitest/helpers";
import { type DOMWrapper, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import DataDialogSearch from "./DataDialogSearch.vue";

function mountSearch(modelValue = "") {
    const wrapper = mount(DataDialogSearch as object, {
        props: {
            modelValue,
            title: "Datasets",
            "onUpdate:modelValue": (value: string) => wrapper.setProps({ modelValue: value } as object),
        } as object,
        global: getLocalVue(),
    });
    return wrapper;
}

/** Types without the change event `setValue` adds, which the browser only fires on Enter or blur. */
async function type(input: Pick<DOMWrapper<Element>, "element" | "trigger">, text: string) {
    (input.element as HTMLInputElement).value = text;
    await input.trigger("input");
}

describe("DataDialogSearch", () => {
    beforeEach(() => {
        vi.useFakeTimers();
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("filters once, 500ms after the typing stops", async () => {
        const wrapper = mountSearch();
        const input = wrapper.get("input[placeholder='search datasets']");
        await type(input, "ge");
        await vi.advanceTimersByTimeAsync(300);
        await type(input, "genome");
        await vi.advanceTimersByTimeAsync(499);
        expect(wrapper.emitted("update:modelValue")).toBeUndefined();
        await vi.advanceTimersByTimeAsync(1);
        expect(wrapper.emitted("update:modelValue")).toEqual([["genome"]]);
    });

    it("filters at once on Enter or blur, and not again later", async () => {
        const wrapper = mountSearch();
        const input = wrapper.get("input");
        await type(input, "genome");
        await input.trigger("change");
        expect(wrapper.emitted("update:modelValue")).toEqual([["genome"]]);
        await vi.advanceTimersByTimeAsync(1000);
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
    });

    it("clears at once", async () => {
        const wrapper = mountSearch("genome");
        const input = wrapper.get("input");
        const clear = wrapper.get("button[aria-label='Clear search']");
        await clear.trigger("click");
        expect(wrapper.emitted("update:modelValue")).toEqual([[""]]);
        expect((input.element as HTMLInputElement).value).toBe("");
        expect(clear.attributes("aria-disabled")).toBe("true");
    });

    it("drops pending text when the filter changes from outside", async () => {
        const wrapper = mountSearch("folder");
        await type(wrapper.get("input"), "folders");
        await wrapper.setProps({ modelValue: "" } as object);
        expect((wrapper.get("input").element as HTMLInputElement).value).toBe("");
        await vi.advanceTimersByTimeAsync(1000);
        expect(wrapper.emitted("update:modelValue")).toBeUndefined();
    });
});
