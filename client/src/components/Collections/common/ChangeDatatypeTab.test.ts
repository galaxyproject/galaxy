import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import Multiselect from "vue-multiselect";

import ChangeDatatypeTab from "./ChangeDatatypeTab.vue";

const localVue = getLocalVue();

const DATATYPES = [
    { id: "auto", text: "Auto-detect" },
    { id: "tabular", text: "tabular" },
    { id: "txt", text: "txt" },
];

describe("ChangeDatatypeTab", () => {
    it("renders the selector with the current datatype when it is not in the uploadable datatypes list", async () => {
        const wrapper = mount(ChangeDatatypeTab as object, {
            propsData: {
                datatypes: DATATYPES,
                datatypeFromElements: "html",
            },
            localVue,
        });

        const dropdown = wrapper.find(".datatype-dropdown");
        expect(dropdown.exists()).toBe(true);
        expect(dropdown.text()).toContain("html");

        const saveButton = wrapper.find(".save-datatype-edit");
        expect(saveButton.attributes("disabled")).toBe("disabled");

        const multiselect = wrapper.findComponent(Multiselect);
        multiselect.vm.$emit("input", DATATYPES[2]);
        await wrapper.vm.$nextTick();

        expect(saveButton.attributes("disabled")).toBeUndefined();

        await saveButton.trigger("click");
        expect(wrapper.emitted("clicked-save")).toEqual([[DATATYPES[2]]]);
        expect(saveButton.attributes("disabled")).toBe("disabled");
    });

    it("renders the selector and saves when the current datatype is in the datatypes list", async () => {
        const wrapper = mount(ChangeDatatypeTab as object, {
            propsData: {
                datatypes: DATATYPES,
                datatypeFromElements: "txt",
            },
            localVue,
        });

        const dropdown = wrapper.find(".datatype-dropdown");
        expect(dropdown.exists()).toBe(true);
        expect(dropdown.text()).toContain("txt");

        const saveButton = wrapper.find(".save-datatype-edit");
        expect(saveButton.attributes("disabled")).toBe("disabled");

        const multiselect = wrapper.findComponent(Multiselect);
        multiselect.vm.$emit("input", DATATYPES[1]);
        await wrapper.vm.$nextTick();

        expect(saveButton.attributes("disabled")).toBeUndefined();

        await saveButton.trigger("click");
        expect(wrapper.emitted("clicked-save")).toEqual([[DATATYPES[1]]]);
    });
});
