import { emittedArg, getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { nextTick } from "vue";

import FormDrilldown from "./FormDrilldown.vue";

const localVue = getLocalVue();

const OPTIONS = [
    {
        name: "a",
        value: "a",
        options: [
            { name: "aa", value: "aa", options: [] },
            { name: "ab", value: "ab", options: [{ name: "aba", value: "aba", options: [] }] },
        ],
    },
    { name: "b", value: "b", options: [{ name: "ba", value: "ba", options: [] }] },
];

function mountDrilldown({ multiple, value }) {
    return mount(FormDrilldown, {
        props: { id: "dd", modelValue: value, options: OPTIONS, multiple },
        global: localVue,
    });
}

async function toggle(wrapper, name, checked) {
    await wrapper.get(`#drilldown-option-${name}`).setValue(checked);
}

describe("FormDrilldown", () => {
    it("submits only the chosen option when it has descendants", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: [] });
        await toggle(wrapper, "a", true);

        expect(emittedArg(wrapper, "update:modelValue")).toEqual(["a"]);
    });

    it("keeps other selections when adding one", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["ba"] });
        await toggle(wrapper, "ab", true);

        expect(emittedArg(wrapper, "update:modelValue")).toEqual(["ba", "ab"]);
    });

    it("removes only the deselected option, keeping its selected descendants", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["a", "aa"] });
        await toggle(wrapper, "a", false);

        expect(emittedArg(wrapper, "update:modelValue")).toEqual(["aa"]);
    });

    it("emits the chosen value alone when not multiple", async () => {
        const wrapper = mountDrilldown({ multiple: false, value: null });
        await toggle(wrapper, "aba", true);

        expect(emittedArg(wrapper, "update:modelValue")).toBe("aba");
    });

    it("checks the options in the current value", () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["aa", "ba"] });
        expect(wrapper.find("#drilldown-option-aa").element.checked).toBe(true);
        expect(wrapper.find("#drilldown-option-ba").element.checked).toBe(true);
        expect(wrapper.find("#drilldown-option-ab").element.checked).toBe(false);
    });

    it("selects every value from select all", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: [] });
        await wrapper.find(".select-all-checkbox input").setValue(true);
        expect([...emittedArg(wrapper, "update:modelValue")].sort()).toEqual(["a", "aa", "ab", "aba", "b", "ba"]);
    });

    it("clears the value from select all", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["a", "aa", "ab", "aba", "b", "ba"] });
        const selectAll = wrapper.find(".select-all-checkbox input");
        expect(selectAll.element.checked).toBe(true);
        await selectAll.setValue(false);
        expect(emittedArg(wrapper, "update:modelValue")).toBeNull();
    });

    it("marks select all as partly checked when some values are selected", () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["aa"] });
        expect(wrapper.find(".select-all-checkbox input").element.indeterminate).toBe(true);
    });

    it("names each expand button after its option and reports whether it is open", async () => {
        const wrapper = mountDrilldown({ multiple: true, value: ["ba"] });
        await nextTick();
        const buttons = wrapper.findAll("button");
        expect(buttons.map((button) => button.attributes("aria-label"))).toEqual([
            "Options under a",
            "Options under ab",
            "Options under b",
        ]);
        expect(buttons.map((button) => button.attributes("aria-expanded"))).toEqual(["false", "false", "true"]);
        await buttons[0].trigger("click");
        expect(buttons[0].attributes("aria-expanded")).toBe("true");
    });

    it("gives single-select radios one shared name for keyboard navigation", () => {
        const wrapper = mountDrilldown({ multiple: false, value: "ab" });
        const radios = wrapper.findAll("input[type=radio]");
        expect(radios.length).toBe(6);
        const names = new Set(radios.map((radio) => radio.attributes("name")));
        expect(names.size).toBe(1);
        expect([...names][0]).toBeTruthy();
        expect(wrapper.find("#drilldown-option-ab").element.checked).toBe(true);
        expect(wrapper.find(".select-all-checkbox").exists()).toBe(false);
    });

    it("keeps the radios of two drilldowns with the same id in separate groups", async () => {
        const mountSingle = (value) =>
            mount(FormDrilldown, {
                props: { id: "dd", modelValue: value, options: OPTIONS, multiple: false },
                global: localVue,
                attachTo: document.body,
            });
        const first = mountSingle("a");
        const second = mountSingle("b");
        const firstName = first.find("input[type=radio]").attributes("name");
        const secondName = second.find("input[type=radio]").attributes("name");
        expect(firstName).toBeTruthy();
        expect(firstName).not.toBe(secondName);
        await first.find("#drilldown-option-aa").setValue(true);
        expect(second.find("#drilldown-option-b").element.checked).toBe(true);
        first.unmount();
        second.unmount();
    });
});
