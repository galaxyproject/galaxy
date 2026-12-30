import { getLocalVue } from "@tests/vitest/helpers";
import { enableAutoUnmount, shallowMount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";

import type { DataOutput, PostJobActions, Step } from "@/stores/workflowStepStore";

import FormSection from "./FormSection.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import FormElement from "@/components/Form/FormElement.vue";

const localVue = getLocalVue();

enableAutoUnmount(afterEach);

function mountFormSection(supportsJobBasedActions?: boolean, postJobActions: PostJobActions = {}) {
    return shallowMount(FormSection, {
        global: localVue,
        props: {
            id: 0,
            nodeInputs: [],
            // Children are stubbed; this boundary only reads the output name and step identity.
            nodeOutputs: [{ name: "output" } satisfies Pick<DataOutput, "name">],
            step: { id: 0, type: "pick_value" } satisfies Pick<Step, "id" | "type">,
            datatypes: [],
            postJobActions,
            supportsJobBasedActions,
        },
    });
}

describe("FormSection", () => {
    it("does not offer new email actions", () => {
        const wrapper = mountFormSection();

        const actions = wrapper.findAllComponents(FormElement);
        expect(actions.map((action) => action.props("title"))).toEqual(["Output cleanup"]);
    });

    it("explains that existing email actions are inactive and allows removing them", async () => {
        const wrapper = mountFormSection(true, {
            EmailActionoutput: {
                action_type: "EmailAction",
                output_name: "output",
                action_arguments: { host: "galaxy.example.org" },
            },
        });
        expect(wrapper.text()).toContain("This action no longer sends email");
        expect(wrapper.text()).toContain("workflow run form");

        await wrapper.findComponent(GButton).vm.$emit("click");
        await wrapper.vm.$nextTick();

        expect(wrapper.emitted("onChange")).toEqual([[{}]]);
        expect(wrapper.findAllComponents(FormElement)).toHaveLength(1);
    });

    it("hides job-based actions when the step cannot execute them", () => {
        const wrapper = mountFormSection(false);

        expect(wrapper.findAllComponents(FormElement)).toHaveLength(0);
    });
});
