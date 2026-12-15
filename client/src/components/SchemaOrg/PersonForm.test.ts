import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import PersonForm from "./PersonForm.vue";

const localVue = getLocalVue();

function mountForm(person: Record<string, string>) {
    return mount(PersonForm as object, { props: { person }, global: localVue });
}

describe("PersonForm", () => {
    it("renders each shown attribute as a GFormInput with its input type", () => {
        const wrapper = mountForm({ name: "Ada", url: "https://example.org", email: "mailto:ada@example.org" });

        expect(wrapper.findAll("input.g-form-input")).toHaveLength(3);
        expect((wrapper.find("#name").element as HTMLInputElement).type).toBe("text");
        expect(wrapper.find("#name").attributes("placeholder")).toBe("Enter name.");
        expect(wrapper.find("#url").attributes("type")).toBe("url");
        expect(wrapper.find("#email").attributes("type")).toBe("email");
        expect((wrapper.find("#email").element as HTMLInputElement).value).toBe("ada@example.org");
    });

    it("saves the typed values, restoring the mailto prefix on the email", async () => {
        const wrapper = mountForm({ name: "Ada", email: "mailto:ada@example.org" });

        await wrapper.find("#name").setValue("Ada Lovelace");
        await wrapper.find("form").trigger("submit");

        expect(wrapper.emitted("onSave")).toEqual([
            [{ class: "Person", name: "Ada Lovelace", email: "mailto:ada@example.org" }],
        ]);
    });

    it("flags an empty attribute invalid until it is focused again", async () => {
        const wrapper = mountForm({ name: "Ada" });

        await wrapper.find("#name").setValue("");
        await wrapper.find("form").trigger("submit");

        expect(wrapper.emitted("onSave")).toBeUndefined();
        expect(wrapper.find(".error").text()).toBe("Please provide a value");
        expect(wrapper.find("#name").classes()).toContain("g-invalid");

        await wrapper.find("#name").trigger("focus");

        expect(wrapper.find(".error").exists()).toBe(false);
        expect(wrapper.find("#name").classes()).not.toContain("g-invalid");
    });
});
