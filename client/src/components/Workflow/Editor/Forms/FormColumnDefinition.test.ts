import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, nth, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import FormColumnDefinition from "./FormColumnDefinition.vue";

const localVue = getLocalVue();

describe("FormColumnDefinition", () => {
    it.each(["string", "int", "float", "boolean"])("labels the default value field of a %s column", (type) => {
        const wrapper = mount(FormColumnDefinition as object, {
            props: {
                value: { name: "condition", type, description: "", optional: false },
                index: 0,
                prefix: "column_0",
            },
            global: {
                ...withPlugins(localVue, createTestingPinia({ createSpy: vi.fn })),
                stubs: { ...localVue.stubs, FormColumnDefinitionType: true },
            },
        });
        const label = wrapper.findAll("label").find((element) => element.text() === "Default Value")!;
        expect(wrapper.findAll(`input#${label.attributes("for")}`)).toHaveLength(1);
    });

    it("marks the column optional when the checkbox is checked", async () => {
        const wrapper = mount(FormColumnDefinition as object, {
            props: {
                value: { name: "condition", type: "string", description: "", optional: false },
                index: 2,
                prefix: "column_2",
            },
            global: { stubs: { FormElement: true, FormColumnDefinitionType: true } },
        });

        await wrapper.find("#column_2_optional").setValue(true);

        const [state, index] = nth(wrapper.emitted<[Record<string, unknown>, number]>("onChange"), -1);
        expect(state.optional).toBe(true);
        expect(index).toBe(2);
    });
});
