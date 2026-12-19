import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type {
    InvocationState,
    InvocationStep,
    InvocationStepIteration,
    WorkflowInvocationElementView,
} from "@/api/invocations";
import type { WorkflowStepTyped } from "@/api/workflows";
import { useInvocationStore } from "@/stores/invocationStore";

import invocationData from "../Workflow/test/json/invocation.json";

import WorkflowInvocationStep from "./WorkflowInvocationStep.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

const LOOP_ITERATION = { element_index: 0, element_identifiers: null, subworkflow_invocation_id: "child" };

const SELECTORS = {
    SUBWORKFLOW_ALERT: "[data-description='subworkflow alert']",
    LOOP_ITERATIONS: ".workflow-loop-iterations",
    ITERATION: "[data-description='loop iteration']",
};

const SUBWORKFLOW_STEP = {
    id: 0,
    type: "subworkflow",
    input_steps: {},
    annotation: null,
} as unknown as WorkflowStepTyped;

/** Mount an expanded subworkflow step; `stepFetches` counts the requests for the step's details. */
async function mountSubworkflowStep(
    iterations: InvocationStepIteration[],
    stepState: InvocationStep["state"] = "scheduled",
    invocationState: InvocationState = "scheduled",
) {
    const invocationStep = {
        ...invocationData.steps[0],
        workflow_step_label: "subworkflow",
        subworkflow_invocation_id: "newest-child",
        state: stepState,
        iterations,
    } as InvocationStep;
    const stepFetches = { count: 0, response: invocationStep, hold: Promise.resolve() };
    server.use(
        http.get("/api/invocations/steps/{step_id}", async ({ response }) => {
            stepFetches.count++;
            await stepFetches.hold;
            return response(200).json(stepFetches.response);
        }),
        http.untyped.post("/api/workflows/build_module", () => HttpResponse.json({})),
    );
    const invocation = {
        ...invocationData,
        state: invocationState,
        steps: [invocationStep],
    } as unknown as WorkflowInvocationElementView;
    const wrapper = mount(WorkflowInvocationStep as object, {
        props: { invocation, workflowStep: SUBWORKFLOW_STEP, expanded: true },
        global: {
            ...withPlugins(localVue, createTestingPinia({ createSpy: vi.fn, stubActions: false })),
            stubs: {
                ...localVue.stubs,
                WorkflowInvocationStepHeader: true,
                GTabs: true,
                GTab: true,
                FormDefault: true,
                SubworkflowAlert: { template: "<div data-description='subworkflow alert' />" },
            },
        },
    });
    await flushPromises();
    return { wrapper, stepFetches, invocation, invocationStep };
}

/** Wait past the step's 3 second poll interval */
async function afterPollInterval() {
    await vi.advanceTimersByTimeAsync(3500);
    await flushPromises();
}

describe("WorkflowInvocationStep", () => {
    it("shows the subworkflow alert and no iteration list for a subworkflow step that is not a loop", async () => {
        const { wrapper } = await mountSubworkflowStep([]);
        expect(wrapper.find(SELECTORS.SUBWORKFLOW_ALERT).exists()).toBe(true);
        expect(wrapper.find(SELECTORS.LOOP_ITERATIONS).exists()).toBe(false);
    });

    it("shows the iterations of a loop step in place of the subworkflow alert", async () => {
        const { wrapper } = await mountSubworkflowStep([
            { ...LOOP_ITERATION, iteration: 0, loop_outcome: "continue" },
            { ...LOOP_ITERATION, iteration: 1, loop_outcome: "stop" },
        ]);
        expect(wrapper.find(SELECTORS.SUBWORKFLOW_ALERT).exists()).toBe(false);
        expect(wrapper.findAll(SELECTORS.ITERATION)).toHaveLength(2);
    });

    describe("polling", () => {
        const failedLoop: InvocationStepIteration[] = [{ ...LOOP_ITERATION, iteration: 0, loop_outcome: "failed" }];

        beforeEach(() => {
            vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        });

        afterEach(() => {
            vi.useRealTimers();
        });

        it("keeps polling a loop step that is new while the invocation is active", async () => {
            const { stepFetches } = await mountSubworkflowStep(failedLoop, "new", "ready");
            const fetchesAfterMount = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBeGreaterThan(fetchesAfterMount);
        });

        it("stops polling a loop step that stayed new once the invocation failed", async () => {
            const { stepFetches } = await mountSubworkflowStep(failedLoop, "new", "failed");
            const fetchesAfterMount = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBe(fetchesAfterMount);
        });

        it("shows how a loop ended and fetches its outputs, when the invocation's end is seen before the step's", async () => {
            const running = { ...LOOP_ITERATION, iteration: 1, loop_outcome: null };
            const { wrapper, invocation, invocationStep, stepFetches } = await mountSubworkflowStep(
                [{ ...LOOP_ITERATION, iteration: 0, loop_outcome: "continue" }, running],
                "new",
                "ready",
            );
            expect(wrapper.find(SELECTORS.LOOP_ITERATIONS).text()).toContain("Loop running: iteration 1");

            // The step's details in the store are still those of the running loop.
            const ended = {
                ...invocationStep,
                state: "scheduled",
                iterations: [invocationStep.iterations[0]!, { ...running, loop_outcome: "stop" }],
                outputs: { looks: { src: "hda", id: "last-look" } },
            };
            stepFetches.response = ended as unknown as InvocationStep;
            await wrapper.setProps({ invocation: { ...invocation, state: "scheduled", steps: [ended] } } as object);
            expect(wrapper.find(SELECTORS.LOOP_ITERATIONS).text()).toContain("Loop stopped after 2 iterations");
            expect(useInvocationStore().getInvocationStepById(invocationStep.id)?.outputs).toEqual({});

            await afterPollInterval();
            expect(useInvocationStore().getInvocationStepById(invocationStep.id)?.outputs).toEqual(ended.outputs);
            const fetchesAfterEnd = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBe(fetchesAfterEnd);
        });

        it("keeps polling a loop step while the invocation is cancelling, until it is cancelled", async () => {
            const { wrapper, invocation, stepFetches } = await mountSubworkflowStep(failedLoop, "new", "cancelling");
            await afterPollInterval();
            const fetchesWhileCancelling = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBeGreaterThan(fetchesWhileCancelling);

            await wrapper.setProps({ invocation: { ...invocation, state: "cancelled" } } as object);
            await afterPollInterval();
            const fetchesAfterEnd = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBe(fetchesAfterEnd);
        });

        it("fetches a loop step again if the invocation ended while the step was being fetched", async () => {
            const { wrapper, invocation, stepFetches } = await mountSubworkflowStep(failedLoop, "new", "ready");
            let release = () => {};
            stepFetches.hold = new Promise((resolve) => (release = resolve));
            await afterPollInterval();
            await wrapper.setProps({ invocation: { ...invocation, state: "failed" } } as object);
            release();
            await flushPromises();
            const fetchesBeforeEnd = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBe(fetchesBeforeEnd + 1);
            await afterPollInterval();
            expect(stepFetches.count).toBe(fetchesBeforeEnd + 1);
        });

        it("keeps polling an ordinary subworkflow step that is new, whatever the invocation's state", async () => {
            const { stepFetches } = await mountSubworkflowStep([], "new", "failed");
            const fetchesAfterMount = stepFetches.count;
            await afterPollInterval();
            expect(stepFetches.count).toBeGreaterThan(fetchesAfterMount);
        });
    });
});
