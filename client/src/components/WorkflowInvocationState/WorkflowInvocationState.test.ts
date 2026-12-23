import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { shallowMount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reactive } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";

import invocationData from "../Workflow/test/json/invocation.json";

import CitationsList from "../Citation/CitationsList.vue";
import HistoryPageView from "../PageEditor/HistoryPageView.vue";
import WorkflowInvocationState from "./WorkflowInvocationState.vue";

const localVue = getLocalVue();

const selectors = {
    invocationSummary: ".invocation-overview",
    gAlertStub: "g-alert-stub",
    spanElement: "span",
    invocationDebugTab: ".invocation-debug-tab",
    invocationReportTab: ".invocation-report-tab",
    invocationExportTab: ".invocation-export-tab",
    fullPageHeading: "anonymous-stub[h1='true']",
    cancelButton: "[data-description='cancel invocation button']",
};

/** Invocation data to be expected in the store; reactive, so a test can have the server mark one completed */
const invocationById: Record<string, any> = reactive({
    [invocationData.id]: invocationData,
    "not-fetched-invocation": null,
    "retrying-invocation": null,
    "non-terminal-id": {
        ...invocationData,
        id: "non-terminal-id",
        state: "new",
    },
    "non-terminal-jobs": {
        ...invocationData,
        id: "non-terminal-jobs",
    },
    "non-terminal-populated-state": {
        ...invocationData,
        id: "non-terminal-populated-state",
    },
    "non-terminal-error-jobs": {
        ...invocationData,
        id: "non-terminal-error-jobs",
    },
    "terminal-error-jobs": {
        ...invocationData,
        id: "terminal-error-jobs",
    },
    "finishing-jobs": {
        ...invocationData,
        id: "finishing-jobs",
    },
    "scheduling-invocation": {
        ...invocationData,
        id: "scheduling-invocation",
        state: "ready",
    },
});

// Jobs summary constants
const invocationDataJobsSummary = {
    model: "WorkflowInvocation",
    states: {},
    populated_state: "ok",
};
/** A jobs summary with a running job, which a test can then finish */
function runningJobsSummary() {
    return { ...invocationDataJobsSummary, states: { running: 1 } };
}
// reactive, so a test can finish an invocation's jobs while it's shown
const invocationJobsSummaryById: Record<string, any> = reactive({
    [invocationData.id]: invocationDataJobsSummary,
    "not-fetched-invocation": null,
    "retrying-invocation": null,
    "non-terminal-id": invocationDataJobsSummary,
    "non-terminal-jobs": {
        ...invocationDataJobsSummary,
        states: {
            running: 1,
        },
    },
    "non-terminal-populated-state": {
        ...invocationDataJobsSummary,
        populated_state: "new",
    },
    "non-terminal-error-jobs": {
        ...invocationDataJobsSummary,
        states: {
            running: 1,
            error: 1,
        },
    },
    "terminal-error-jobs": {
        ...invocationDataJobsSummary,
        states: {
            ok: 1,
            error: 1,
        },
    },
    "finishing-jobs": runningJobsSummary(),
    "scheduling-invocation": runningJobsSummary(),
});

// Mock functions that we'll export for assertions
const mockFetchInvocationById = vi.fn().mockImplementation((fetchParams) => {
    if (fetchParams.id === "error-invocation") {
        throw new Error("User does not own specified item.");
    }
});
const mockFetchInvocationJobsSummaryForId = vi.fn();

// Mock the invocation store to return the expected invocation data given the invocation ID
vi.mock("@/stores/invocationStore", async () => {
    const originalModule = await vi.importActual("@/stores/invocationStore");
    return {
        ...originalModule,
        useInvocationStore: () => ({
            ...(originalModule as any).useInvocationStore(),
            getInvocationById: vi.fn().mockImplementation((invocationId) => {
                return invocationById[invocationId];
            }),
            getInvocationJobsSummaryById: vi.fn().mockImplementation((invocationId) => {
                return invocationJobsSummaryById[invocationId];
            }),
            getInvocationStepJobsSummaryById: vi.fn().mockImplementation(() => {
                return [
                    {
                        id: "job-id",
                        model: "Job",
                        populated_state: "ok",
                        states: {
                            ok: 1,
                        },
                    },
                ];
            }),
            isLoadingInvocation: vi.fn().mockImplementation((invocationId) => invocationId === "retrying-invocation"),
            fetchInvocationById: mockFetchInvocationById,
            fetchInvocationJobsSummaryForId: mockFetchInvocationJobsSummaryForId,
        }),
    };
});

// Mock the workflow store to return a workflow for `getStoredWorkflowByInstanceId`
vi.mock("@/stores/workflowStore", async () => {
    const originalModule = await vi.importActual("@/stores/workflowStore");
    return {
        ...originalModule,
        useWorkflowStore: () => ({
            ...(originalModule as any).useWorkflowStore(),
            getStoredWorkflowByInstanceId: vi.fn().mockImplementation(() => {
                return {
                    id: "workflow-id",
                    name: "Test Workflow",
                    version: 0,
                };
            }),
        }),
    };
});

/** Wrappers mounted by the current test, unmounted after it so their polling can't react to later tests' fixtures */
const mountedWrappers: VueWrapper[] = [];
afterEach(() => {
    mountedWrappers.splice(0).forEach((wrapper) => wrapper.unmount());
});

/** Mount the WorkflowInvocationState component with the given invocation ID
 * @param invocationId The invocation ID to be passed as a prop
 * @param shallow Whether to use shallowMount or mount
 * @param fullPage Whether to render the header as well or just the invocation state tabs
 * @returns The mounted wrapper
 */
async function mountWorkflowInvocationState(
    invocationId: string,
    isFullPage = false,
    renderNavigation = false,
): Promise<VueWrapper<any>> {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    const router = createRouter({
        history: createMemoryHistory(),
        routes: [{ path: "/:pathMatch(.*)*", component: { template: "<div />" } }],
    });
    await router.push(`/workflows/invocations/${invocationId}/reports`);
    await router.isReady();

    const wrapper = shallowMount(WorkflowInvocationState, {
        props: {
            invocationId,
            isFullPage,
        },
        global: {
            ...withPlugins(localVue, pinia, router),
            stubs: renderNavigation ? { BNav: false, BNavItem: false } : {},
        },
    });
    mountedWrappers.push(wrapper);
    await flushPromises();
    return wrapper;
}

describe("WorkflowInvocationState check invocation and job terminal states", () => {
    beforeEach(() => {
        mockFetchInvocationById.mockClear();
        mockFetchInvocationJobsSummaryForId.mockClear();
    });

    afterEach(() => {
        vi.useRealTimers();
        invocationJobsSummaryById["finishing-jobs"] = runningJobsSummary();
        invocationById["finishing-jobs"].state = "scheduled";
        invocationJobsSummaryById["scheduling-invocation"] = runningJobsSummary();
        invocationById["scheduling-invocation"].state = "ready";
    });

    it("determines that invocation and job states are terminal with terminal invocation", async () => {
        const wrapper = await mountWorkflowInvocationState(invocationData.id, true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);

        // Invocation is fetched once and the jobs summary isn't fetched at all for terminal invocations
        assertInvocationFetched(1);
        assertJobsSummaryFetched(0);
    });

    it("checks a scheduled invocation a few times after seeing its jobs finish, for the server marking it completed", async () => {
        vi.useFakeTimers();
        await mountWorkflowInvocationState("finishing-jobs");
        invocationJobsSummaryById["finishing-jobs"].states = { ok: 1 };
        await vi.runAllTimersAsync();

        // the first fetch, then 4 checks, after which it stays scheduled and polling stops
        assertInvocationFetched(5);
    });

    it("stops checking once the server marks the invocation completed", async () => {
        vi.useFakeTimers();
        await mountWorkflowInvocationState("finishing-jobs");
        mockFetchInvocationById.mockImplementationOnce(() => {
            invocationById["finishing-jobs"].state = "completed";
        });
        invocationJobsSummaryById["finishing-jobs"].states = { ok: 1 };
        await vi.runAllTimersAsync();

        // the first fetch, then the check that sees it completed
        assertInvocationFetched(2);
    });

    it("checks once the invocation is scheduled, even if its jobs finished while it was still scheduling", async () => {
        vi.useFakeTimers();
        await mountWorkflowInvocationState("scheduling-invocation");
        invocationJobsSummaryById["scheduling-invocation"].states = { ok: 1 };
        // the jobs finish while it is scheduling; the step poll at 6s then sees it scheduled
        mockFetchInvocationById
            .mockImplementationOnce(() => {})
            .mockImplementationOnce(() => {
                invocationById["scheduling-invocation"].state = "scheduled";
            });
        await vi.runAllTimersAsync();

        // the first fetch, the step polls at 0s, 3s and 6s, then 4 checks
        assertInvocationFetched(8);
    });

    it("keeps polling jobs while the invocation is still scheduling, even if they're all done so far", async () => {
        vi.useFakeTimers();
        invocationJobsSummaryById["scheduling-invocation"].states = { ok: 1 };
        await mountWorkflowInvocationState("scheduling-invocation");
        await vi.advanceTimersByTimeAsync(6000);

        assertJobsSummaryFetched(3);
    });

    it("doesn't poll jobs again after unmounting during a job poll's fetch", async () => {
        vi.useFakeTimers();
        const wrapper = await mountWorkflowInvocationState("non-terminal-jobs");
        let finishFetch = () => {};
        mockFetchInvocationJobsSummaryForId.mockImplementationOnce(
            () => new Promise<void>((resolve) => (finishFetch = resolve)),
        );
        await vi.advanceTimersByTimeAsync(3000);
        wrapper.unmount();
        finishFetch();
        await vi.advanceTimersByTimeAsync(9000);

        // the job polls at 0s and 3s, and none after unmounting
        assertJobsSummaryFetched(2);
    });

    it("doesn't keep polling the previous invocation's chain after switching during its fetch", async () => {
        vi.useFakeTimers();
        const wrapper = await mountWorkflowInvocationState("non-terminal-id");
        let finishFetch = () => {};
        mockFetchInvocationById.mockImplementationOnce(() => new Promise<void>((resolve) => (finishFetch = resolve)));
        await vi.advanceTimersByTimeAsync(3000);
        await wrapper.setProps({ invocationId: "scheduling-invocation" });
        finishFetch();
        mockFetchInvocationById.mockClear();
        await vi.advanceTimersByTimeAsync(9000);

        // only the new invocation's step polls at 3s, 6s and 9s
        assertInvocationFetched(3);
    });

    it("doesn't carry over having seen the previous invocation running when switching to another", async () => {
        vi.useFakeTimers();
        const wrapper = await mountWorkflowInvocationState("finishing-jobs");
        await wrapper.setProps({ invocationId: invocationData.id });
        await vi.runAllTimersAsync();

        // the first fetch of each invocation, with no checks for the one that had already finished
        assertInvocationFetched(2);
    });

    it("doesn't check an invocation whose jobs had already finished, which may never be marked completed", async () => {
        vi.useFakeTimers();
        await mountWorkflowInvocationState(invocationData.id);
        await vi.runAllTimersAsync();

        assertInvocationFetched(1);
    });

    it("determines that invocation and job states are not terminal with no fetched invocation", async () => {
        const wrapper = await mountWorkflowInvocationState("not-fetched-invocation", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);

        // Invocation is fetched once and the jobs summary is then never fetched if the invocation is not in the store
        assertInvocationFetched(1);
        assertJobsSummaryFetched(0);

        // expect there to be an alert for the missing invocation
        const alert = wrapper.find(selectors.gAlertStub);
        expect(alert.attributes("variant")).toBe("info");
        const span = alert.find(selectors.spanElement);
        expect(span.text()).toBe("Invocation not found.");
    });

    it("determines that invocation is not terminal with non-terminal state", async () => {
        const wrapper = await mountWorkflowInvocationState("non-terminal-id", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);

        // The invocation is fetched once initially and then polled; the jobs summary is polled while scheduling can add jobs
        assertInvocationFetched(2);
        assertJobsSummaryFetched(1);
    });

    it("determines that job states are not terminal with non-terminal jobs but scheduled invocation", async () => {
        const wrapper = await mountWorkflowInvocationState("non-terminal-jobs", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);

        // Only the jobs summary should be polled, the invocation is initially fetched only since it is in scheduled/terminal state
        assertInvocationFetched(1);
        assertJobsSummaryFetched(1);
    });

    it("determines that job states are not terminal with non-terminal populated state for summary", async () => {
        const wrapper = await mountWorkflowInvocationState("non-terminal-populated-state", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);

        // Only the jobs summary should be polled, the invocation is initially fetched only since it is in scheduled/terminal state
        assertInvocationFetched(1);
        assertJobsSummaryFetched(1);
    });

    it("determines that errored invocation fetches are handled correctly", async () => {
        const wrapper = await mountWorkflowInvocationState("error-invocation", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);

        // Invocation is fetched once and the jobs summary isn't fetched at all for errored invocations
        assertInvocationFetched(1);
        assertJobsSummaryFetched(0);

        // expect there to be an alert for the handled error
        const alert = wrapper.find(selectors.gAlertStub);
        expect(alert.attributes("variant")).toBe("danger");
        expect(alert.text()).toBe("User does not own specified item.");
    });

    it("shows loading, not 'not found', while a failed fetch waits to retry", async () => {
        const wrapper = await mountWorkflowInvocationState("retrying-invocation");

        const alert = wrapper.find(selectors.gAlertStub);
        expect(alert.attributes("variant")).toBe("info");
        expect(alert.find("loading-span-stub").attributes("message")).toBe("Loading invocation");
        expect(alert.text()).not.toContain("Invocation not found.");
    });
});

describe("WorkflowInvocationState check 'Report' and 'Export' tab disabled state and header", () => {
    it("keeps invocation actions inside a list item alongside navigation tabs", async () => {
        const wrapper = await mountWorkflowInvocationState(invocationData.id, true, true);
        const navigation = wrapper.get("ul.nav");

        expect(Array.from(navigation.element.children).every((child) => child.tagName === "LI")).toBe(true);
        expect(navigation.get("li.ml-auto").element.tagName).toBe("LI");
    });
    it("for non-terminal invocation", async () => {
        const wrapper = await mountWorkflowInvocationState("non-terminal-id", true);
        expect(tabDisabledProp(wrapper, selectors.invocationReportTab)).toBe(true);
        expect(tabDisabledProp(wrapper, selectors.invocationExportTab)).toBe(true);
    });
    it("for terminal invocation", async () => {
        const wrapper = await mountWorkflowInvocationState(invocationData.id, true);
        expect(tabDisabledProp(wrapper, selectors.invocationReportTab)).toBe(false);
        expect(tabDisabledProp(wrapper, selectors.invocationExportTab)).toBe(false);
    });
});

/** The BNavItem stub echoes `disabled` as an attribute, which reads "false" under Vue 3, so check the prop.
 * BNavItem only has Vue 2 typings, hence the plain record. */
function tabDisabledProp(wrapper: VueWrapper, selector: string): unknown {
    const tab = wrapper.findComponent(selector) as VueWrapper;
    return (tab.props() as Record<string, unknown>).disabled;
}

describe("WorkflowInvocationState check 'Debug' tab", () => {
    it("does not exist for non-terminal invocation", async () => {
        const wrapper = await mountWorkflowInvocationState("non-terminal-error-jobs", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(wrapper.find(selectors.invocationDebugTab).exists()).toBe(false);
    });

    it("exists for terminal invocation", async () => {
        const wrapper = await mountWorkflowInvocationState("terminal-error-jobs", true, true);
        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);
        expect(wrapper.find(selectors.invocationDebugTab).exists()).toBe(true);
    });
});

describe("WorkflowInvocationState 'References' tab", () => {
    afterEach(() => {
        invocationJobsSummaryById["finishing-jobs"] = runningJobsSummary();
        invocationJobsSummaryById["scheduling-invocation"] = runningJobsSummary();
        invocationById["scheduling-invocation"].state = "ready";
    });

    it("lists the references of the invocation", async () => {
        const wrapper = await mountWorkflowInvocationState(invocationData.id, true);
        await wrapper.setProps({ tab: "references" });

        expect(wrapper.findComponent(CitationsList).props()).toMatchObject({
            id: invocationData.id,
            source: "invocations",
        });
        expect(wrapper.find(selectors.gAlertStub).exists()).toBe(false);
    });

    it("lists the references without the job states, and only warns once they show the workflow running", async () => {
        invocationJobsSummaryById["finishing-jobs"] = null;
        const wrapper = await mountWorkflowInvocationState("finishing-jobs", true);
        await wrapper.setProps({ tab: "references" });
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(false);
        expect(wrapper.find(selectors.gAlertStub).exists()).toBe(false);

        invocationJobsSummaryById["finishing-jobs"] = runningJobsSummary();
        await flushPromises();
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(true);
        expect(wrapper.find(selectors.gAlertStub).exists()).toBe(true);
    });

    it("updates the references of an invocation that was still scheduling, even if its job states come once it is done", async () => {
        invocationJobsSummaryById["scheduling-invocation"] = null;
        const wrapper = await mountWorkflowInvocationState("scheduling-invocation", true);
        await wrapper.setProps({ tab: "references" });
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(true);

        // once scheduled, it waits for the job states, which may show jobs still running
        invocationById["scheduling-invocation"].state = "scheduled";
        await flushPromises();
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(true);
        invocationJobsSummaryById["scheduling-invocation"] = runningJobsSummary();
        await flushPromises();
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(true);

        invocationJobsSummaryById["scheduling-invocation"].states = { ok: 1 };
        await flushPromises();
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(false);
    });

    it("warns while the workflow is running, and updates the references once it is done", async () => {
        const wrapper = await mountWorkflowInvocationState("finishing-jobs", true);
        await wrapper.setProps({ tab: "references" });
        expect(wrapper.find(selectors.gAlertStub).exists()).toBe(true);
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(true);

        invocationJobsSummaryById["finishing-jobs"].states = { ok: 1 };
        await flushPromises();

        expect(wrapper.find(selectors.gAlertStub).exists()).toBe(false);
        expect(wrapper.findComponent(CitationsList).props("updating")).toBe(false);
    });
});

/** The invocation and its jobs are terminal once the loaded invocation no longer offers a cancel button.
 * Needs a full page mount with the navigation rendered, where the button lives.
 */
function isInvocationAndJobTerminal(wrapper: VueWrapper): boolean {
    return wrapper.find(selectors.invocationSummary).exists() && !wrapper.find(selectors.cancelButton).exists();
}

/** Asserts that the invocation was fetched in the store the given number of times */
function assertInvocationFetched(count = 1) {
    expect(mockFetchInvocationById).toHaveBeenCalledTimes(count);
}

/** Asserts that the jobs summary was fetched in the store the given number of times */
function assertJobsSummaryFetched(count = 1) {
    expect(mockFetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(count);
}

it("switches notebook report ids through the route without remounting the invocation", async () => {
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
    wrapper.unmount();
});
