import { createTestingPinia } from "@pinia/testing";
import { deferred } from "@tests/vitest/deferred";
import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, shallowMount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reactive } from "vue";

import type * as InvocationStoreModule from "@/stores/invocationStore";
import type * as WorkflowStoreModule from "@/stores/workflowStore";

import invocationData from "../Workflow/test/json/invocation.json";

import HistoryPageView from "../PageEditor/HistoryPageView.vue";
import WorkflowInvocationOverview from "./WorkflowInvocationOverview.vue";
import WorkflowInvocationState from "./WorkflowInvocationState.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";

const localVue = getLocalVue();

const selectors = {
    debugTab: ".invocation-debug-tab",
    reportTab: ".invocation-report-tab",
    exportTab: ".invocation-export-tab",
    cancelButton: "[data-description='cancel invocation button']",
};

const terminalJobsSummary = {
    model: "WorkflowInvocation",
    states: {},
    populated_state: "ok",
};

const runningJobsSummary = { ...terminalJobsSummary, states: { running: 1 } };

// Reactive, so a test can change an invocation or its jobs while it's shown
const storedInvocations: Record<string, any> = reactive({});
const storedJobsSummaries: Record<string, any> = reactive({});
const fetchInvocationById = vi.fn();
const fetchInvocationJobsSummaryForId = vi.fn();

vi.mock("@/stores/invocationStore", async () => {
    const originalModule = await vi.importActual<typeof InvocationStoreModule>("@/stores/invocationStore");
    return {
        ...originalModule,
        useInvocationStore: () => ({
            ...originalModule.useInvocationStore(),
            getInvocationById: (invocationId: string) => storedInvocations[invocationId],
            getInvocationJobsSummaryById: (invocationId: string) => storedJobsSummaries[invocationId],
            getInvocationStepJobsSummaryById: () => [
                { id: "job-id", model: "Job", populated_state: "ok", states: { ok: 1 } },
            ],
            isLoadingInvocation: (invocationId: string) => invocationId === "retrying-invocation",
            fetchInvocationById,
            fetchInvocationJobsSummaryForId,
        }),
    };
});

vi.mock("@/stores/workflowStore", async () => {
    const originalModule = await vi.importActual<typeof WorkflowStoreModule>("@/stores/workflowStore");
    return {
        ...originalModule,
        useWorkflowStore: () => ({
            ...originalModule.useWorkflowStore(),
            getStoredWorkflowByInstanceId: () => ({ id: "workflow-id", name: "Test Workflow", version: 0 }),
        }),
    };
});

beforeEach(() => {
    for (const id of Object.keys(storedInvocations)) {
        delete storedInvocations[id];
        delete storedJobsSummaries[id];
    }
    fetchInvocationById.mockReset();
    fetchInvocationJobsSummaryForId.mockReset();
});

afterEach(() => {
    vi.useRealTimers();
});
// Runs before the real timers return, and stops a test's polling from reacting to later tests' fixtures
enableAutoUnmount(afterEach);

/** Puts a copy of the scheduled `invocationData` with `id` and `overrides`, plus its jobs summary, in the store */
function storeInvocation(id: string, jobsSummary: object, overrides: object = {}) {
    storedInvocations[id] = { ...invocationData, id, ...overrides };
    storedJobsSummaries[id] = { ...jobsSummary };
}

function finishJobs(id: string) {
    storedJobsSummaries[id].states = { ok: 1 };
}

async function mountWorkflowInvocationState(
    invocationId: string,
    { isFullPage = false, renderNavigation = false } = {},
): Promise<VueWrapper<any>> {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    const router = createTestRouter();
    await router.push(`/workflows/invocations/${invocationId}/reports`);
    await router.isReady();

    const wrapper = shallowMount(WorkflowInvocationState, {
        props: { invocationId, isFullPage },
        global: {
            ...withPlugins(localVue, pinia, router),
            stubs: renderNavigation ? { BNav: false, BNavItem: false } : {},
        },
    });
    await flushPromises();
    return wrapper;
}

/** Terminal once the loaded invocation no longer offers a cancel button.
 * Needs a full page mount with the navigation rendered, where the button lives.
 */
function isInvocationAndJobTerminal(wrapper: VueWrapper) {
    return wrapper.findComponent(WorkflowInvocationOverview).exists() && !wrapper.find(selectors.cancelButton).exists();
}

/** The BNavItem stub echoes `disabled` as an attribute, which reads "false" under Vue 3, so check the prop.
 * BNavItem only has Vue 2 typings, hence the plain record. */
function isTabDisabled(wrapper: VueWrapper, selector: string) {
    const tab = wrapper.findComponent(selector) as VueWrapper;
    return (tab.props() as Record<string, unknown>).disabled;
}

/** Mount options that render the cancel button `isInvocationAndJobTerminal` looks for */
const withNavigation = { isFullPage: true, renderNavigation: true };

describe("WorkflowInvocationState terminal state and polling", () => {
    it("reports a scheduled invocation with terminal jobs as terminal and fetches it once without its jobs summary", async () => {
        storeInvocation(invocationData.id, terminalJobsSummary);

        const wrapper = await mountWorkflowInvocationState(invocationData.id, withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);
        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(fetchInvocationById).toHaveBeenCalledWith({ id: invocationData.id });
        expect(fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
    });

    it("polls a new invocation after the initial fetch, and its jobs summary while scheduling can add jobs", async () => {
        storeInvocation("non-terminal-id", terminalJobsSummary, { state: "new" });

        const wrapper = await mountWorkflowInvocationState("non-terminal-id", withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(fetchInvocationById).toHaveBeenCalledTimes(2);
        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1);
    });

    it("polls only the jobs summary of a scheduled invocation with a running job", async () => {
        storeInvocation("non-terminal-jobs", runningJobsSummary);

        const wrapper = await mountWorkflowInvocationState("non-terminal-jobs", withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1);
        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledWith({ id: "non-terminal-jobs" });
    });

    it("polls only the jobs summary of a scheduled invocation whose jobs are still being populated", async () => {
        storeInvocation("non-terminal-populated-state", { ...terminalJobsSummary, populated_state: "new" });

        const wrapper = await mountWorkflowInvocationState("non-terminal-populated-state", withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1);
    });

    it("shows an info alert and fetches no jobs summary when the fetched invocation is not in the store", async () => {
        storedInvocations["not-fetched-invocation"] = null;
        storedJobsSummaries["not-fetched-invocation"] = null;

        const wrapper = await mountWorkflowInvocationState("not-fetched-invocation");

        expect(wrapper.findComponent(WorkflowInvocationOverview).exists()).toBe(false);
        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
        const alert = wrapper.findComponent(GAlert);
        expect(alert.attributes("variant")).toBe("info");
        expect(alert.find("span").text()).toBe("Invocation not found.");
    });

    it("shows the error of a failed invocation fetch as a danger alert and fetches no jobs summary", async () => {
        fetchInvocationById.mockImplementation(() => {
            throw new Error("User does not own specified item.");
        });

        const wrapper = await mountWorkflowInvocationState("error-invocation");

        expect(wrapper.findComponent(WorkflowInvocationOverview).exists()).toBe(false);
        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
        const alert = wrapper.findComponent(GAlert);
        expect(alert.attributes("variant")).toBe("danger");
        expect(alert.text()).toBe("User does not own specified item.");
    });

    it("shows loading, not 'not found', while a failed fetch waits to retry", async () => {
        storedInvocations["retrying-invocation"] = null;
        storedJobsSummaries["retrying-invocation"] = null;
        const wrapper = await mountWorkflowInvocationState("retrying-invocation");

        const alert = wrapper.findComponent(GAlert);
        expect(alert.attributes("variant")).toBe("info");
        expect(alert.find("loading-span-stub").attributes("message")).toBe("Loading invocation");
        expect(alert.text()).not.toContain("Invocation not found.");
    });

    it("checks a scheduled invocation a few times after seeing its jobs finish, for the server marking it completed", async () => {
        vi.useFakeTimers();
        storeInvocation("finishing-jobs", runningJobsSummary);
        await mountWorkflowInvocationState("finishing-jobs");

        finishJobs("finishing-jobs");
        await vi.runAllTimersAsync();

        // the first fetch, then 4 checks, after which it stays scheduled and polling stops
        expect(fetchInvocationById).toHaveBeenCalledTimes(5);
    });

    it("stops checking once the server marks the invocation completed", async () => {
        vi.useFakeTimers();
        storeInvocation("finishing-jobs", runningJobsSummary);
        await mountWorkflowInvocationState("finishing-jobs");
        fetchInvocationById.mockImplementationOnce(() => {
            storedInvocations["finishing-jobs"].state = "completed";
        });

        finishJobs("finishing-jobs");
        await vi.runAllTimersAsync();

        // the first fetch, then the check that sees it completed
        expect(fetchInvocationById).toHaveBeenCalledTimes(2);
    });

    it("checks once the invocation is scheduled, even if its jobs finished while it was still scheduling", async () => {
        vi.useFakeTimers();
        storeInvocation("scheduling-invocation", runningJobsSummary, { state: "ready" });
        await mountWorkflowInvocationState("scheduling-invocation");
        // the step poll at 3s still sees it scheduling; the one at 6s sees it scheduled
        fetchInvocationById
            .mockImplementationOnce(() => {})
            .mockImplementationOnce(() => {
                storedInvocations["scheduling-invocation"].state = "scheduled";
            });

        finishJobs("scheduling-invocation");
        await vi.runAllTimersAsync();

        // the first fetch, the step polls at 0s, 3s and 6s, then 4 checks
        expect(fetchInvocationById).toHaveBeenCalledTimes(8);
    });

    it("keeps polling jobs while the invocation is still scheduling, even if they're all done so far", async () => {
        vi.useFakeTimers();
        storeInvocation("scheduling-invocation", { ...terminalJobsSummary, states: { ok: 1 } }, { state: "ready" });

        await mountWorkflowInvocationState("scheduling-invocation");
        await vi.advanceTimersByTimeAsync(6000);

        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(3);
    });

    it("doesn't poll jobs again after unmounting during a job poll's fetch", async () => {
        vi.useFakeTimers();
        storeInvocation("non-terminal-jobs", runningJobsSummary);
        const wrapper = await mountWorkflowInvocationState("non-terminal-jobs");
        const pendingFetch = deferred<void>();
        fetchInvocationJobsSummaryForId.mockReturnValueOnce(pendingFetch.promise);
        await vi.advanceTimersByTimeAsync(3000);

        wrapper.unmount();
        pendingFetch.resolve();
        await vi.advanceTimersByTimeAsync(9000);

        // the job polls at 0s and 3s, and none after unmounting
        expect(fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(2);
    });

    it("doesn't keep polling the previous invocation's chain after switching during its fetch", async () => {
        vi.useFakeTimers();
        storeInvocation("non-terminal-id", terminalJobsSummary, { state: "new" });
        storeInvocation("scheduling-invocation", runningJobsSummary, { state: "ready" });
        const wrapper = await mountWorkflowInvocationState("non-terminal-id");
        const pendingFetch = deferred<void>();
        fetchInvocationById.mockReturnValueOnce(pendingFetch.promise);
        await vi.advanceTimersByTimeAsync(3000);

        await wrapper.setProps({ invocationId: "scheduling-invocation" });
        pendingFetch.resolve();
        fetchInvocationById.mockClear();
        await vi.advanceTimersByTimeAsync(9000);

        // only the new invocation's step polls at 3s, 6s and 9s
        expect(fetchInvocationById).toHaveBeenCalledTimes(3);
    });

    it("doesn't carry over having seen the previous invocation running when switching to another", async () => {
        vi.useFakeTimers();
        storeInvocation("finishing-jobs", runningJobsSummary);
        storeInvocation(invocationData.id, terminalJobsSummary);
        const wrapper = await mountWorkflowInvocationState("finishing-jobs");

        await wrapper.setProps({ invocationId: invocationData.id });
        await vi.runAllTimersAsync();

        // the first fetch of each invocation, with no checks for the one that had already finished
        expect(fetchInvocationById).toHaveBeenCalledTimes(2);
    });

    it("doesn't check an invocation whose jobs had already finished, which may never be marked completed", async () => {
        vi.useFakeTimers();
        storeInvocation(invocationData.id, terminalJobsSummary);

        await mountWorkflowInvocationState(invocationData.id);
        await vi.runAllTimersAsync();

        expect(fetchInvocationById).toHaveBeenCalledTimes(1);
    });
});

describe("WorkflowInvocationState full page tabs", () => {
    it("keeps invocation actions inside a list item alongside navigation tabs", async () => {
        storeInvocation(invocationData.id, terminalJobsSummary);
        const wrapper = await mountWorkflowInvocationState(invocationData.id, {
            isFullPage: true,
            renderNavigation: true,
        });
        const navigation = wrapper.get("ul.nav");

        expect(Array.from(navigation.element.children).every((child) => child.tagName === "LI")).toBe(true);
        expect(navigation.get("li.ml-auto").element.tagName).toBe("LI");
    });

    it("disables the Report and Export tabs of a new invocation", async () => {
        storeInvocation("non-terminal-id", terminalJobsSummary, { state: "new" });

        const wrapper = await mountWorkflowInvocationState("non-terminal-id", { isFullPage: true });

        expect(isTabDisabled(wrapper, selectors.reportTab)).toBe(true);
        expect(isTabDisabled(wrapper, selectors.exportTab)).toBe(true);
    });

    it("enables the Report and Export tabs of a scheduled invocation with terminal jobs", async () => {
        storeInvocation(invocationData.id, terminalJobsSummary);

        const wrapper = await mountWorkflowInvocationState(invocationData.id, { isFullPage: true });

        expect(isTabDisabled(wrapper, selectors.reportTab)).toBe(false);
        expect(isTabDisabled(wrapper, selectors.exportTab)).toBe(false);
    });

    it("hides the Debug tab while an invocation with a failed job still has a running job", async () => {
        storeInvocation("non-terminal-error-jobs", { ...terminalJobsSummary, states: { running: 1, error: 1 } });

        const wrapper = await mountWorkflowInvocationState("non-terminal-error-jobs", withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(wrapper.find(selectors.debugTab).exists()).toBe(false);
    });

    it("shows the Debug tab once an invocation with a failed job is terminal", async () => {
        storeInvocation("terminal-error-jobs", { ...terminalJobsSummary, states: { ok: 1, error: 1 } });

        const wrapper = await mountWorkflowInvocationState("terminal-error-jobs", withNavigation);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);
        expect(wrapper.find(selectors.debugTab).exists()).toBe(true);
    });
});

describe("WorkflowInvocationState notebook reports", () => {
    it("switches notebook report ids through the route without remounting the invocation", async () => {
        storeInvocation(invocationData.id, terminalJobsSummary);
        const wrapper = await mountWorkflowInvocationState(invocationData.id);
        await wrapper.setProps({ tab: "reports" });
        const vm = wrapper.vm;
        const router = wrapper.vm.$router;

        await router.push({ query: { id: "first-report" } });
        await flushPromises();
        expect(wrapper.findComponent(HistoryPageView).props("pageId")).toBe("first-report");

        await router.push({ query: { id: "second-report" } });
        await flushPromises();
        expect(wrapper.findComponent(HistoryPageView).props("pageId")).toBe("second-report");
        expect(wrapper.vm).toBe(vm);

        await router.push({ query: {} });
        await flushPromises();
        expect(wrapper.findComponent(HistoryPageView).props("pageId")).toBeUndefined();
    });
});
