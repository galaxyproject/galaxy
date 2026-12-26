import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import OrganizationForm from "./OrganizationForm.vue";

const localVue = getLocalVue();

function mountForm(organization: Record<string, string>) {
    return mount(OrganizationForm as object, { props: { organization }, global: localVue });
}

describe("OrganizationForm", () => {
    it("renders each shown attribute as a GFormInput with its input type", () => {
        const wrapper = mountForm({ name: "Galaxy", url: "https://galaxyproject.org", telephone: "123" });

        expect(wrapper.findAll("input.g-form-input")).toHaveLength(3);
        expect((wrapper.find("#name").element as HTMLInputElement).type).toBe("text");
        expect(wrapper.find("#name").attributes("placeholder")).toBe("Enter name.");
        expect(wrapper.find("#url").attributes("type")).toBe("url");
        expect(wrapper.find("#telephone").attributes("type")).toBe("tel");
    });

    it("saves the typed values", async () => {
        const wrapper = mountForm({ name: "Galaxy" });

        await wrapper.find("#name").setValue("Galaxy Project");
        await wrapper.find("form").trigger("submit");

        expect(wrapper.emitted("onSave")).toEqual([[{ class: "Organization", name: "Galaxy Project" }]]);
    });

    it("flags an empty attribute invalid until it is focused again", async () => {
        const wrapper = mountForm({ name: "Galaxy" });

        await wrapper.find("#name").setValue("");
        await wrapper.find("form").trigger("submit");

        expect(wrapper.emitted("onSave")).toBeUndefined();
        expect(wrapper.find("#name").classes()).toContain("g-invalid");

        await wrapper.find("#name").trigger("focus");

        expect(wrapper.find("#name").classes()).not.toContain("g-invalid");
    });
});
