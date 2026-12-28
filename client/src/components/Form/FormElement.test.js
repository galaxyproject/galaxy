import { emittedArg, getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import FormHidden from "./Elements/FormHidden.vue";
import FormNumber from "./Elements/FormNumber.vue";
import FormText from "./Elements/FormText.vue";
import FormValueList from "./Elements/FormValueList.vue";
import FormElement from "./FormElement.vue";

const localVue = getLocalVue();

describe("FormElement", () => {
    let wrapper;

    beforeEach(() => {
        wrapper = mount(FormElement, {
            props: {
                id: "input",
                modelValue: "initial_value",
                help: "help_text",
                error: "error_text",
                title: "title_text",
            },
            global: localVue,
        });
    });

    it("check props", async () => {
        const help = wrapper.find(".ui-form-info");
        expect(help.text()).toBe("help_text");

        const error = wrapper.find(".ui-form-error-text");
        expect(error.text()).toBe("error_text");

        await wrapper.setProps({ error: undefined });
        const no_error = wrapper.findAll(".ui-form-error");
        expect(no_error.length).toBe(0);

        const title = wrapper.find(".ui-form-title");
        expect(title.text()).toContain("title_text");
    });

    it("check collapsibles and other features", async () => {
        await wrapper.setProps({ disabled: true });
        expect(wrapper.findAll(".ui-form-field").length).toEqual(0);

        await wrapper.setProps({ disabled: false });
        expect(wrapper.findAll(".ui-form-field").length).toEqual(1);

        await wrapper.setProps({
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
        ["text", "initial", "input.ui-input", "typed", "typed"],
        ["integer", 1, "input[type='number']", "7", "7"],
    ])(
        "passes a %s child's edits up through v-model with the parameter id",
        async (type, initial, selector, typed, expected) => {
            const element = mount(FormElement, {
                props: { id: "param_id", type, modelValue: initial },
                global: localVue,
            });
            await element.find(selector).setValue(typed);
            expect(element.emitted("update:modelValue")?.at(-1)).toEqual([expected, "param_id"]);
            element.unmount();
        },
    );

    it.each([
        ["integer", 1, {}, "input[type='number']"],
        ["float", 1, { min: 0, max: 2 }, "input[type='number']"],
        ["upload", null, {}, "input[type='file']"],
    ])("connects the title to the %s input", async (type, modelValue, attributes, selector) => {
        await wrapper.setProps({ type, modelValue, attributes });
        expect(wrapper.get(".ui-form-title-text label").attributes("for")).toBe("input");
        expect(wrapper.get(selector).attributes("id")).toBe("input");
        expect(wrapper.findAll("[id='input']").length).toBe(1);
    });

    it("check type matching", async () => {
        await wrapper.setProps({ type: "text" });
        expect(wrapper.findComponent(FormText).exists()).toBe(true);
        expect(wrapper.findComponent(FormHidden).exists()).toBe(false);

        await wrapper.setProps({ attributes: { titleonly: true } });
        expect(wrapper.findComponent(FormHidden).exists()).toBe(true);
        expect(wrapper.findComponent(FormText).exists()).toBe(false);
    });

    it("displays as the correct type if is_workflow is true", async () => {
        await wrapper.setProps({ type: "data_column", attributes: { is_workflow: true } });
        expect(wrapper.findComponent(FormText).exists()).toBe(true);
    });

    it.each(["integer", "float"])("displays a multiple %s as a list of number fields", async (type) => {
        await wrapper.setProps({ type, modelValue: [1, 2], workflowRun: true, attributes: { multiple: true } });
        expect(wrapper.findComponent(FormValueList).exists()).toBe(true);
        expect(wrapper.findAllComponents(FormNumber).length).toBe(2);

        await wrapper.setProps({ modelValue: 1, attributes: { multiple: false } });
        expect(wrapper.findComponent(FormValueList).exists()).toBe(false);
        expect(wrapper.findAllComponents(FormNumber).length).toBe(1);
    });

    it("names a list of fields after its title", () => {
        const attached = mount(FormElement, {
            props: {
                id: "list",
                type: "text",
                modelValue: ["a", "b"],
                workflowRun: true,
                title: "Sample names",
                attributes: { multiple: true },
            },
            global: localVue,
            attachTo: document.body,
        });
        expect(attached.get("[role='group']").element).toHaveAccessibleName("Sample names");
        attached.unmount();
    });

    it("displays a multiple text as a list of text fields", async () => {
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
        await wrapper.setProps({ type: "text", attributes: { optional: false } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(true);
        expect(wrapper.find(".ui-form-title-message").exists()).toBe(false);
    });

    it("marks optional values", async () => {
        await wrapper.setProps({ type: "text", attributes: { optional: true } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(false);
        expect(wrapper.find(".ui-form-title-message").text()).toContain("optional");
    });

    it("warns about empty required values", async () => {
        await wrapper.setProps({ type: "text", modelValue: "", attributes: { optional: false } });
        expect(wrapper.find(".ui-form-title-star").exists()).toBe(true);
        expect(wrapper.find(".ui-form-title-message").text()).toContain("required");
    });

    it("shows alerts as plain text", async () => {
        const message = "9 must fulfill (1 <= value <= 5), <img src=x onerror=alert(1)> see https://galaxyproject.org";
        await wrapper.setProps({ error: message });
        const error = wrapper.find(".ui-form-error-text");
        expect(error.text()).toBe(message);
        expect(error.element.children.length).toBe(0);
    });

    it("renders html help through v-sanitize-html", async () => {
        vi.mocked(sanitizeHtml).mockClear();
        await wrapper.setProps({ help: "Use <b>bold</b> values" });
        expect(sanitizeHtml).toHaveBeenLastCalledWith("Use <b>bold</b> values", "default");
        expect(wrapper.find(".ui-form-info b").text()).toBe("bold");
    });
});
