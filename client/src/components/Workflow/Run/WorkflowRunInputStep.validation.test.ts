import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import WorkflowRunInputStep from "./WorkflowRunInputStep.vue";

const localVue = getLocalVue();

function mountStep(input: Record<string, unknown>) {
    return mount(WorkflowRunInputStep, {
        props: {
            model: {
                index: "2",
                step_type: "parameter_input",
                step_label: "strandedness",
                fixed_title: "3: strandedness",
                expanded: true,
                inputs: [
                    {
                        name: "input",
                        label: "Strandedness",
                        type: "select",
                        optional: false,
                        value: null,
                        options: [
                            ["stranded - forward", "stranded - forward", false],
                            ["unstranded", "unstranded", false],
                        ],
                        ...input,
                    },
                ],
            },
            validationScrollTo: [],
            historyId: "history_id",
        },
        global: { ...localVue, plugins: [...(localVue.plugins ?? []), createTestingPinia({ createSpy: vi.fn })] },
    });
}

describe("WorkflowRunInputStep validation", () => {
    it("reports a required restricted parameter that starts unset before any edit", async () => {
        const wrapper = mountStep({ default_to_first_option: false });
        await flushPromises();
        expect(wrapper.emitted("onValidation")?.at(-1)).toEqual([
            "2",
            ["input", "Please provide a value for this option."],
        ]);
    });

    it("reports nothing for a parameter that starts with a value", async () => {
        const wrapper = mountStep({ value: "unstranded", default_to_first_option: false });
        await flushPromises();
        expect(wrapper.emitted("onValidation")).toBeUndefined();
    });
});
