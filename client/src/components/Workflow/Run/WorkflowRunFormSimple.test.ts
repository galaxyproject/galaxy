import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import WorkflowRunFormSimple from "./WorkflowRunFormSimple.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";

vi.mock("@/composables/config");
vi.mock("@/composables/userLocalStorageFromHashedId", async () => {
    const { ref } = await import("vue");
    return { useUserLocalStorageFromHashId: (_key: string, initialValue: unknown) => ref(initialValue) };
});
vi.mock("@/composables/fileSources", async () => {
    const { ref } = await import("vue");
    return { useFileSources: () => ({ hasWritable: ref(false) }) };
});
vi.mock("@/composables/useWorkflowInstance", async () => {
    const { ref } = await import("vue");
    return { useWorkflowInstance: () => ({ workflow: ref(null), loading: ref(false) }) };
});

function parameterStep(index: number, label: string, type: string) {
    return {
        step_index: index,
        step_type: "parameter_input",
        step_label: label,
        annotation: "",
        inputs: [{ name: "input", type, value: null }],
    };
}

function mountWithLanding(requestState: Record<string, unknown>) {
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        initialState: {
            userStore: { currentUser: { id: "u1", email: "u@galaxy.test", isAnonymous: false } },
            historyStore: { storedCurrentHistoryId: "h1", storedHistories: { h1: { id: "h1", name: "History" } } },
        },
    });
    return shallowMount(WorkflowRunFormSimple as object, {
        props: {
            model: {
                name: "wf",
                workflowId: "wf1",
                historyId: "h1",
                runData: { workflow_id: "wf1" },
                wpInputs: {},
                steps: [parameterStep(0, "a text", "text"), parameterStep(1, "a boolean", "boolean")],
            },
            canMutateCurrentHistory: true,
            requestState,
        },
        global: {
            ...withPlugins(getLocalVue(), pinia),
            stubs: { GOverlay: { template: "<div><slot /></div>" } },
        },
    });
}

describe("WorkflowRunFormSimple", () => {
    it("fills in landing request values as ones the run request accepts", () => {
        const wrapper = mountWithLanding({ "a text": 5, "a boolean": "yes" });
        const inputs = wrapper.findComponent(FormDisplay as object).props("inputs");
        expect(inputs.map((input: { value: unknown }) => input.value)).toEqual(["5", true]);
    });
});
