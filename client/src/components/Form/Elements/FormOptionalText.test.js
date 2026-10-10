import { emittedArg, getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import FormOptionalText from "./FormOptionalText.vue";

const localVue = getLocalVue();

const SELECTORS = {
    SWITCH: "input[type='checkbox']",
    TEXT_INPUT: "input[type='text']",
};

function mountFormOptionalText(value) {
    return mount(FormOptionalText, {
        props: { modelValue: value },
        global: localVue,
    });
}

describe("FormOptionalText", () => {
    it("names an optional input and keeps its label associated after toggling", async () => {
        const wrapper = mountFormOptionalText("hg38");
        const label = wrapper.find("label.sr-only");
        expect(label.text()).toBe("Optional value");
        expect(label.attributes("for")).toBe(wrapper.find("input[type=text]").attributes("id"));
        await wrapper.find("input[type=checkbox]").setValue(false);
        await wrapper.setProps({ modelValue: null });
        expect(wrapper.find("label.sr-only").exists()).toBe(false);
        await wrapper.find("input[type=checkbox]").setValue(true);
        await wrapper.setProps({ modelValue: "" });
        expect(wrapper.find("label.sr-only").attributes("for")).toBe(label.attributes("for"));
    });

    it("renders the optional toggle as a switch on the ui-switch label", async () => {
        const wrapper = mountFormOptionalText(null);
        const toggle = wrapper.find("label.ui-switch");
        expect(toggle.text()).toBe("Set value for this optional select field?");
        expect(toggle.find("input[type=checkbox]").attributes("role")).toBe("switch");
    });

    it("switches on and shows an existing value", () => {
        const wrapper = mountFormOptionalText("somevalue");

        expect(wrapper.find(SELECTORS.SWITCH).element.checked).toBe(true);
        expect(wrapper.find(SELECTORS.TEXT_INPUT).element.value).toBe("somevalue");
    });

    it("emits null when switched off and an empty string when switched back on", async () => {
        const wrapper = mountFormOptionalText("somevalue");
        const toggle = wrapper.find(SELECTORS.SWITCH);

        await toggle.setValue(false);
        expect(emittedArg(wrapper, "update:modelValue", 0)).toBeNull();
        await wrapper.setProps({ modelValue: null });
        expect(toggle.element.checked).toBe(false);
        expect(wrapper.find(SELECTORS.TEXT_INPUT).exists()).toBe(false);

        await toggle.setValue(true);
        expect(emittedArg(wrapper, "update:modelValue", 1)).toBe("");
        await wrapper.setProps({ modelValue: "" });
        expect(toggle.element.checked).toBe(true);
        expect(wrapper.find(SELECTORS.TEXT_INPUT).element.value).toBe("");
    });

    it("starts switched off for a null value and switches on once a value is set", async () => {
        const wrapper = mountFormOptionalText(null);
        const toggle = wrapper.find(SELECTORS.SWITCH);
        expect(toggle.element.checked).toBe(false);
        expect(wrapper.find(SELECTORS.TEXT_INPUT).exists()).toBe(false);

        await wrapper.setProps({ modelValue: "" });

        expect(toggle.element.checked).toBe(true);
        expect(wrapper.find(SELECTORS.TEXT_INPUT).exists()).toBe(true);
    });
});
