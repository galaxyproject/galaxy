import { emittedArg, getLocalVue } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import FormHidden from "./Elements/FormHidden.vue";
import FormNumber from "./Elements/FormNumber.vue";
import FormText from "./Elements/FormText.vue";
import FormValueList from "./Elements/FormValueList.vue";
import FormElement from "./FormElement.vue";

enableAutoUnmount(afterEach);

function mountElement(props = {}) {
    return mount(FormElement, {
        props: {
            id: "input",
            modelValue: "initial_value",
            help: "help_text",
            error: "error_text",
            title: "title_text",
            ...props,
        },
        global: getLocalVue(),
    });
}

describe("FormElement", () => {
    it("renders help, error and title, then removes a cleared error", async () => {
        const wrapper = mountElement();
        const help = wrapper.find(".ui-form-info");
        expect(help.text()).toBe("help_text");

        const error = wrapper.find(".ui-form-error-text");
        expect(error.text()).toBe("error_text");

        await wrapper.setProps({ error: undefined });
        expect(wrapper.findAll(".ui-form-error")).toHaveLength(0);

        const title = wrapper.find(".ui-form-title");
        expect(title.text()).toContain("title_text");
    });

    it("hides and restores the field when disabled changes", async () => {
        const wrapper = mountElement({ disabled: true });
        expect(wrapper.findAll(".ui-form-field").length).toEqual(0);

        await wrapper.setProps({ disabled: false });
        expect(wrapper.findAll(".ui-form-field").length).toEqual(1);
    });

    it("collapses and restores values using custom button labels", async () => {
        const wrapper = mountElement({
            attributes: { default_value: "default_value", collapsible_value: "collapsible_value" },
        });
        expect(wrapper.find(".ui-form-title-text").text()).toEqual("title_text");
        expect(wrapper.findAll("button[data-title='Disable']").length).toEqual(1);

        await wrapper.find("[data-collapsible]").trigger("click");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual("collapsible_value");
        expect(wrapper.emitted("update:modelValue")[0][1]).toEqual("input");

        await wrapper.setProps({
            collapsedEnableText: "Enable Collapsible",
            collapsedDisableText: "Disable Collapsible",
        });
        expect(wrapper.findAll("button[data-title='Enable Collapsible']").length).toEqual(1);
        expect(wrapper.findAll("button[data-title='Disable Collapsible']").length).toEqual(0);

        await wrapper.find("[data-collapsible]").trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual("default_value");
        expect(wrapper.findAll("button[data-title='Disable Collapsible']").length).toEqual(1);
        expect(wrapper.findAll("button[data-title='Enable Collapsible']").length).toEqual(0);
    });

    it.each([
        { type: "text", initial: "initial", selector: "input.ui-input", typed: "typed" },
        { type: "integer", initial: 1, selector: "input[type='number']", typed: "7" },
    ])(
        "passes a $type child's edits up through v-model with the parameter id",
        async ({ type, initial, selector, typed }) => {
            const wrapper = mountElement({ id: "param_id", type, modelValue: initial });
            await wrapper.find(selector).setValue(typed);
            expect(wrapper.emitted("update:modelValue")?.at(-1)).toEqual([typed, "param_id"]);
        },
    );

    it.each([
        ["integer", 1, {}, "input[type='number']"],
        ["float", 1, { min: 0, max: 2 }, "input[type='number']"],
        ["upload", null, {}, "input[type='file']"],
    ])("connects the title to the %s input", async (type, modelValue, attributes, selector) => {
        const wrapper = mountElement({ type, modelValue, attributes });
        expect(wrapper.get(".ui-form-title-text label").attributes("for")).toBe("input");
        expect(wrapper.get(selector).attributes("id")).toBe("input");
        expect(wrapper.findAll("[id='input']").length).toBe(1);
    });

    it("uses a hidden field when a text input becomes title-only", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({ type: "text" });
        expect(wrapper.findComponent(FormText).exists()).toBe(true);
        expect(wrapper.findComponent(FormHidden).exists()).toBe(false);

        await wrapper.setProps({ attributes: { titleonly: true } });
        expect(wrapper.findComponent(FormHidden).exists()).toBe(true);
        expect(wrapper.findComponent(FormText).exists()).toBe(false);
    });

    it("renders workflow data columns as text fields", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({ type: "data_column", attributes: { is_workflow: true } });
        expect(wrapper.findComponent(FormText).exists()).toBe(true);
    });

    it.each(["integer", "float"])(
        "switches multiple %s values to one number field when multiple is cleared",
        async (type) => {
            const wrapper = mountElement();
            await wrapper.setProps({ type, modelValue: [1, 2], workflowRun: true, attributes: { multiple: true } });
            expect(wrapper.findComponent(FormValueList).exists()).toBe(true);
            expect(wrapper.findAllComponents(FormNumber).length).toBe(2);

            await wrapper.setProps({ modelValue: 1, attributes: { multiple: false } });
            expect(wrapper.findComponent(FormValueList).exists()).toBe(false);
            expect(wrapper.findAllComponents(FormNumber).length).toBe(1);
        },
    );

    it("names a list of fields after its title", () => {
        const wrapper = mountElement({
            type: "text",
            modelValue: ["a", "b"],
            workflowRun: true,
            title: "Sample names",
            attributes: { multiple: true },
        });
        // The name is looked up in the document.
        document.body.append(wrapper.element);

        expect(wrapper.get("[role='group']").element).toHaveAccessibleName("Sample names");
    });

    it("displays a multiple text as a list of text fields", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({
            type: "text",
            modelValue: ["a", "b"],
            workflowRun: true,
            attributes: { multiple: true },
        });
        expect(wrapper.findComponent(FormValueList).exists()).toBe(true);
        expect(wrapper.findAllComponents(FormText).length).toBe(2);

        const datalist = [{ label: "First", value: "a" }];
        await wrapper.setProps({ attributes: { multiple: true, datalist } });
        expect(wrapper.findComponent(FormValueList).props("datalist")).toEqual(datalist);

        await wrapper.setProps({ modelValue: "a", attributes: { multiple: false } });
        expect(wrapper.findComponent(FormValueList).exists()).toBe(false);
        expect(wrapper.findAllComponents(FormText).length).toBe(1);
    });

    it("names a checkbox select group by the parameter title", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({
            type: "select",
            modelValue: null,
            attributes: {
                display: "checkboxes",
                options: [
                    ["Alpha", "a"],
                    ["Beta", "b"],
                ],
            },
        });
        const titleId = wrapper.find("fieldset").attributes("aria-labelledby");
        expect(titleId).toBe("form-element-input-title");
        expect(wrapper.find(`#${titleId}`).text()).toBe("title_text");

        await wrapper.setProps({ title: undefined });
        expect(wrapper.find("fieldset").attributes("aria-labelledby")).toBeUndefined();
    });

    it("names a radio select group by the parameter title", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({
            type: "select",
            modelValue: null,
            attributes: {
                display: "radio",
                options: [
                    ["Alpha", "a"],
                    ["Beta", "b"],
                ],
            },
        });
        const titleId = wrapper.find("fieldset").attributes("aria-labelledby");
        expect(titleId).toBe("form-element-input-title");
        expect(wrapper.find(`#${titleId}`).text()).toBe("title_text");

        await wrapper.setProps({ title: undefined });
        expect(wrapper.find("fieldset").attributes("aria-labelledby")).toBeUndefined();
    });

    it("marks required values", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({ type: "text", attributes: { optional: false } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(true);
        expect(wrapper.find(".ui-form-title-message").exists()).toBe(false);
    });

    it("marks optional values", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({ type: "text", attributes: { optional: true } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(false);
        expect(wrapper.find(".ui-form-title-message").text()).toContain("optional");
    });

    it("warns about empty required values", async () => {
        const wrapper = mountElement();
        await wrapper.setProps({ type: "text", modelValue: "", attributes: { optional: false } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(true);
        expect(wrapper.find(".ui-form-title-message").text()).toContain("required");
    });

    it("shows alerts as plain text", async () => {
        const message = "9 must fulfill (1 <= value <= 5), <img src=x onerror=alert(1)> see https://galaxyproject.org";
        const wrapper = mountElement({ error: message });
        const error = wrapper.find(".ui-form-error-text");
        expect(error.text()).toBe(message);
        expect(error.element.children.length).toBe(0);
    });

    it("renders html help through v-sanitize-html", async () => {
        const wrapper = mountElement();
        vi.mocked(sanitizeHtml).mockClear();
        await wrapper.setProps({ help: "Use <b>bold</b> values" });
        expect(sanitizeHtml).toHaveBeenLastCalledWith("Use <b>bold</b> values", "default");
        expect(wrapper.find(".ui-form-info b").text()).toBe("bold");
    });
});
