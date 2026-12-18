import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { nextTick, reactive } from "vue";

import FormText from "./FormText.vue";

const localVue = getLocalVue();

describe("FormText", () => {
    const mountFormText = async (props) =>
        await mount(FormText, {
            props: props,
            global: localVue,
        });

    it("should render the appropriate input type", async () => {
        const wrapper = await mountFormText({});
        const el = wrapper.find("input[type='text']");
        expect(el.exists()).toBe(true);
        await wrapper.setProps({ type: "password" });
        const elPassword = wrapper.find("input[type='password']");
        expect(elPassword.exists()).toBe(true);
        await wrapper.setProps({ type: "anyothertype" });
        const elOtherType = wrapper.find("input[type='text']");
        expect(elOtherType.exists()).toBe(true);
    });

    it("should pass the autocomplete hint to the input only when given", async () => {
        const wrapper = await mountFormText({ type: "password" });
        expect(wrapper.find("input").attributes("autocomplete")).toBeUndefined();
        await wrapper.setProps({ autocomplete: "new-password" });
        expect(wrapper.find("input").attributes("autocomplete")).toBe("new-password");
    });

    it("should render the appropriate component", async () => {
        const wrapper = await mountFormText({ area: true });
        const el = wrapper.find("textarea");
        expect(el.exists()).toBe(true);
        await wrapper.setProps({ area: false, multiple: true });
        const elMultiple = wrapper.find("textarea");
        expect(elMultiple.exists()).toBe(true);
    });

    it("should be able to render a datalist", async () => {
        const wrapper = await mountFormText({ id: "text-input", datalist: ["one", "two", "three"] });
        let el = wrapper.find("datalist");
        expect(el.exists()).toBe(true);
        el = wrapper.find("option");
        expect(el.exists()).toBe(true);
        el = wrapper.find("[list='text-input-datalist']");
        expect(el.exists()).toBe(true);
    });

    it("should not point at a datalist without options", async () => {
        for (const datalist of [undefined, []]) {
            const wrapper = await mountFormText({ id: "section|text-input", datalist });
            expect(wrapper.find("datalist").exists()).toBe(false);
            expect(wrapper.find("[list]").exists()).toBe(false);
        }
    });

    it("should be able to render border and text color from props", async () => {
        const wrapper = await mountFormText({});
        const el = wrapper.find("input");
        expect(el.element.style.color).toBeFalsy();
        await wrapper.setProps({ color: "green" });
        expect(el.element.style.color).toBe("green");
        expect(el.element.style.borderColor).toBe("green");
        await wrapper.setProps({ cls: "my-custom-class" });
        expect(el.element.classList).toContain("my-custom-class");
    });

    it("should render a GFormInput that keeps its id, class, placeholder and readonly flag", async () => {
        const wrapper = await mountFormText({
            id: "text-input",
            cls: "my-custom-class",
            placeholder: "Type here",
            readonly: true,
        });
        const el = wrapper.find("input");
        expect(el.classes()).toEqual(expect.arrayContaining(["g-form-input", "ui-input", "my-custom-class"]));
        expect(el.attributes("id")).toBe("text-input");
        expect(el.attributes("placeholder")).toBe("Type here");
        expect(el.element.readOnly).toBe(true);
    });

    it("should show the validation state only when asked to", async () => {
        const wrapper = await mountFormText({ showState: true, optional: false });
        const el = wrapper.find("input");
        expect(el.classes()).toContain("g-invalid");
        await wrapper.setProps({ modelValue: "something" });
        expect(el.classes()).toContain("g-valid");
        await wrapper.setProps({ showState: false });
        expect(el.classes()).not.toContain("g-valid");
        expect(el.classes()).not.toContain("g-invalid");
    });

    it("should emit the typed text", async () => {
        const wrapper = await mountFormText({});
        await wrapper.find("input").setValue("typed");
        expect(wrapper.emitted("update:modelValue")).toEqual([["typed"]]);
    });

    it("should be able to accept a default value", async () => {
        const v = "something";
        const wrapper = await mountFormText({ modelValue: v });
        const el = wrapper.find("input");
        expect(el.element.value).toEqual(v);
    });

    it("should be able to accept an array as value", async () => {
        const v = ["field_1", "field_2", "field_3"];
        const wrapper = await mountFormText({ modelValue: v });
        const el = wrapper.find("input");
        expect(el.element.value).toEqual("field_1");
        await wrapper.setProps({ multiple: true });
        const elMultiple = wrapper.find("textarea");
        expect(elMultiple.element.value).toEqual("field_1\nfield_2\nfield_3");
    });

    it("should pick up an array value that is changed in place", async () => {
        const v = reactive(["field_1", "field_2"]);
        const wrapper = await mountFormText({ modelValue: v });
        const el = wrapper.find("input");
        v.splice(0, 1, "changed");
        await nextTick();
        // Focusing switches the input over to the locally held value, which
        // has to have followed the in-place change.
        await el.trigger("focus");
        expect(el.element.value).toEqual("changed");
    });

    it("should be able to accept an empty array as value", async () => {
        const v = [];
        const wrapper = await mountFormText({ modelValue: v });
        const el = wrapper.find("input");
        expect(el.element.value).toEqual("");
    });
});
