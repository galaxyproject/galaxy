import { createTestingPinia } from "@pinia/testing";
import { composeStories } from "@storybook/vue3-vite";
import { deferred } from "@tests/vitest/deferred";
import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { type StoryOf, useStoryMount } from "@tests/vitest/stories";
import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";
import { reactive } from "vue";

import invocationData from "@/components/Workflow/test/json/invocation.json";
import { useInvocationStore } from "@/stores/invocationStore";
import { useWorkflowStore } from "@/stores/workflowStore";

import * as WorkflowInvocationStateStories from "./WorkflowInvocationState.stories";

import HistoryPageView from "../PageEditor/HistoryPageView.vue";
import WorkflowInvocationOverview from "./WorkflowInvocationOverview.vue";
import WorkflowInvocationState from "./WorkflowInvocationState.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const stories = composeStories(WorkflowInvocationStateStories);
const mountStory = useStoryMount();

const terminalJobsSummary = { model: "WorkflowInvocation", states: {}, populated_state: "ok" };
const runningJobsSummary = { ...terminalJobsSummary, states: { running: 1 } };

/** Fakes only what polling uses: the graph in the stories keeps an animation frame loop going, which never runs out. */
function fakePollTimers() {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
}

afterEach(() => {
    vi.useRealTimers();
});
// Runs before the real timers return, so the page's cleanup clears the timers it set
enableAutoUnmount(afterEach);

/**
 * Mounts a story once its invocation is loaded and the page's own fetches have settled, and returns
 * the invocation store the page polls. The story preloads through the store's getters, whose fetches
 * don't reach the action spies, so the spies count only what the page asks for.
 */
async function mountInvocation(story: StoryOf<typeof stories>) {
    // happy-dom has no canvas for the graph's minimap to draw on.
    const wrapper = mountStory(story, { stubs: { WorkflowMinimap: true } });
    await vi.waitFor(() => expect(wrapper.findComponent(WorkflowInvocationState).exists()).toBe(true));
    const invocationStore = useInvocationStore();
    await Promise.all(vi.mocked(invocationStore.fetchInvocationById).mock.results.map((result) => result.value));
    await flushPromises();
    return { wrapper, invocationStore };
}

/**
 * An invocation store that holds what a test puts in it, and whose fetches are spies that load
 * nothing. The stories use the real store, which can't hold a state between two polls, or a fetch
 * that throws or brings back nothing.
 */
function fakeInvocationStore() {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    const invocationStore = useInvocationStore(pinia);
    // Reactive, so a test can change an invocation or its jobs while it's shown
    const invocations = reactive<Record<string, typeof invocationData>>({});
    const jobsSummaries = reactive<Record<string, { states: Record<string, number> }>>({});
    // The testing pinia makes getters writable
    Object.assign(invocationStore, {
        getInvocationById: (id: string) => invocations[id] ?? null,
        getInvocationJobsSummaryById: (id: string) => jobsSummaries[id] ?? null,
        getInvocationStepJobsSummaryById: () => [
            { id: "job-id", model: "Job", populated_state: "ok", states: { ok: 1 } },
        ],
        isLoadingInvocation: (id: string) => id === "retrying-invocation",
    });
    Object.assign(useWorkflowStore(pinia), {
        getStoredWorkflowByInstanceId: () => ({ id: "workflow-id", name: "Test Workflow", version: 0 }),
    });
    return {
        pinia,
        invocations,
        fetchInvocationById: vi.mocked(invocationStore.fetchInvocationById),
        fetchInvocationJobsSummaryForId: vi.mocked(invocationStore.fetchInvocationJobsSummaryForId),
        /** Puts a copy of the scheduled `invocationData` with `id` and `overrides`, plus its jobs summary, in the store */
        storeInvocation(id: string, jobsSummary: { states: Record<string, number> }, overrides: object = {}) {
            invocations[id] = { ...invocationData, id, ...overrides };
            jobsSummaries[id] = { ...jobsSummary };
        },
        finishJobs(id: string) {
            jobsSummaries[id]!.states = { ok: 1 };
        },
    };
}

/** Mounts the page alone, without the components it shows the invocation with, on a `fakeInvocationStore()`. */
async function mountWithFakeStore(
    { pinia }: ReturnType<typeof fakeInvocationStore>,
    invocationId: string,
    router = createTestRouter(),
) {
    const wrapper = mount(WorkflowInvocationState, {
        props: { invocationId },
        shallow: true,
        global: { ...withPlugins(getLocalVue(), pinia, router), stubs: { GAlert: false, LoadingSpan: false } },
    });
    await flushPromises();
    return wrapper;
}

/** Terminal once the loaded invocation no longer offers a cancel button in the full page navigation */
function isInvocationAndJobTerminal(wrapper: VueWrapper) {
    return (
        wrapper.findComponent(WorkflowInvocationOverview).exists() &&
        !wrapper.find("[data-description='cancel invocation button']").exists()
    );
}

describe("WorkflowInvocationState terminal state and polling", () => {
    it("reports a scheduled invocation with terminal jobs as terminal and fetches it once without its jobs summary", async () => {
        const { wrapper, invocationStore } = await mountInvocation(stories.Completed);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledWith({ id: stories.Completed.args.invocationId });
        expect(invocationStore.fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
    });

    it("polls a new invocation after the initial fetch, and its jobs summary while scheduling can add jobs", async () => {
        const { wrapper, invocationStore } = await mountInvocation(stories.SchedulingNew);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(2);
        await vi.waitFor(() => expect(invocationStore.fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1));
    });

    it("polls only the jobs summary of a scheduled invocation with a running job", async () => {
        const { wrapper, invocationStore } = await mountInvocation(stories.JobRunning);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).toHaveBeenCalledWith({
            id: stories.JobRunning.args.invocationId,
        });
    });

    it("polls only the jobs summary of a scheduled invocation whose jobs are still being populated", async () => {
        const { wrapper, invocationStore } = await mountInvocation(stories.JobsBeingCreated);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(1);
    });

    it("shows an info alert and fetches no jobs summary when the fetched invocation is not in the store", async () => {
        const invocationStore = fakeInvocationStore();
        const wrapper = await mountWithFakeStore(invocationStore, "not-fetched-invocation");

        expect(wrapper.findComponent(WorkflowInvocationOverview).exists()).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
        const alert = wrapper.findComponent(GAlert);
        expect(alert.props("variant")).toBe("info");
        expect(alert.find("span").text()).toBe("Invocation not found.");
    });

    it("shows the error of a failed invocation fetch as a danger alert and fetches no jobs summary", async () => {
        const invocationStore = fakeInvocationStore();
        invocationStore.fetchInvocationById.mockRejectedValue(new Error("User does not own specified item."));
        const wrapper = await mountWithFakeStore(invocationStore, "error-invocation");

        expect(wrapper.findComponent(WorkflowInvocationOverview).exists()).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
        const alert = wrapper.findComponent(GAlert);
        expect(alert.props("variant")).toBe("danger");
        expect(alert.text()).toBe("User does not own specified item.");
    });

    it("shows the error the server returns for an invocation as a danger alert and fetches no jobs summary", async () => {
        const { wrapper, invocationStore } = await mountInvocation(stories.LoadFailed);

        expect(wrapper.findComponent(WorkflowInvocationOverview).exists()).toBe(false);
        expect(invocationStore.fetchInvocationById).toHaveBeenCalledTimes(1);
        expect(invocationStore.fetchInvocationJobsSummaryForId).not.toHaveBeenCalled();
        const alert = wrapper.findComponent(GAlert);
        // `LoadFailed`'s play reads the alert's text.
        expect(alert.props("variant")).toBe("danger");
    });

    it("checks a scheduled invocation a few times after seeing its jobs finish, for the server marking it completed", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("finishing-jobs", runningJobsSummary);
        await mountWithFakeStore(store, "finishing-jobs");

        store.finishJobs("finishing-jobs");
        await vi.runAllTimersAsync();

        // the first fetch, then 4 checks, after which it stays scheduled and polling stops
        expect(store.fetchInvocationById).toHaveBeenCalledTimes(5);
    });

    it("stops checking once the server marks the invocation completed", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("finishing-jobs", runningJobsSummary);
        await mountWithFakeStore(store, "finishing-jobs");
        store.fetchInvocationById.mockImplementationOnce(async () => {
            store.invocations["finishing-jobs"]!.state = "completed";
            return undefined;
        });

        store.finishJobs("finishing-jobs");
        await vi.runAllTimersAsync();

        // the first fetch, then the check that sees it completed
        expect(store.fetchInvocationById).toHaveBeenCalledTimes(2);
    });

    it("checks once the invocation is scheduled, even if its jobs finished while it was still scheduling", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("scheduling-invocation", runningJobsSummary, { state: "ready" });
        await mountWithFakeStore(store, "scheduling-invocation");
        // the step poll at 3s still sees it scheduling; the one at 6s sees it scheduled
        store.fetchInvocationById
            .mockImplementationOnce(async () => undefined)
            .mockImplementationOnce(async () => {
                store.invocations["scheduling-invocation"]!.state = "scheduled";
                return undefined;
            });

        store.finishJobs("scheduling-invocation");
        await vi.runAllTimersAsync();

        // the first fetch, the step polls at 0s, 3s and 6s, then 4 checks
        expect(store.fetchInvocationById).toHaveBeenCalledTimes(8);
    });

    it("keeps polling jobs while the invocation is still scheduling, even if they're all done so far", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation(
            "scheduling-invocation",
            { ...terminalJobsSummary, states: { ok: 1 } },
            { state: "ready" },
        );

        await mountWithFakeStore(store, "scheduling-invocation");
        await vi.advanceTimersByTimeAsync(6000);

        expect(store.fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(3);
    });

    it("doesn't poll jobs again after unmounting during a job poll's fetch", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("non-terminal-jobs", runningJobsSummary);
        const wrapper = await mountWithFakeStore(store, "non-terminal-jobs");
        const pendingFetch = deferred<undefined>();
        store.fetchInvocationJobsSummaryForId.mockReturnValueOnce(pendingFetch.promise);
        await vi.advanceTimersByTimeAsync(3000);

        wrapper.unmount();
        pendingFetch.resolve(undefined);
        await vi.advanceTimersByTimeAsync(9000);

        // the job polls at 0s and 3s, and none after unmounting
        expect(store.fetchInvocationJobsSummaryForId).toHaveBeenCalledTimes(2);
    });

    it("doesn't keep polling the previous invocation's chain after switching during its fetch", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("non-terminal-id", terminalJobsSummary, { state: "new" });
        store.storeInvocation("scheduling-invocation", runningJobsSummary, { state: "ready" });
        const wrapper = await mountWithFakeStore(store, "non-terminal-id");
        const pendingFetch = deferred<undefined>();
        store.fetchInvocationById.mockReturnValueOnce(pendingFetch.promise);
        await vi.advanceTimersByTimeAsync(3000);

        await wrapper.setProps({ invocationId: "scheduling-invocation" });
        pendingFetch.resolve(undefined);
        store.fetchInvocationById.mockClear();
        await vi.advanceTimersByTimeAsync(9000);

        // only the new invocation's step polls at 3s, 6s and 9s
        expect(store.fetchInvocationById).toHaveBeenCalledTimes(3);
    });

    it("doesn't carry over having seen the previous invocation running when switching to another", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation("finishing-jobs", runningJobsSummary);
        store.storeInvocation(invocationData.id, terminalJobsSummary);
        const wrapper = await mountWithFakeStore(store, "finishing-jobs");

        await wrapper.setProps({ invocationId: invocationData.id });
        await vi.runAllTimersAsync();

        // the first fetch of each invocation, with no checks for the one that had already finished
        expect(store.fetchInvocationById).toHaveBeenCalledTimes(2);
    });

    it("doesn't check an invocation whose jobs had already finished, which may never be marked completed", async () => {
        fakePollTimers();
        const store = fakeInvocationStore();
        store.storeInvocation(invocationData.id, terminalJobsSummary);

        await mountWithFakeStore(store, invocationData.id);
        await vi.runAllTimersAsync();

        expect(store.fetchInvocationById).toHaveBeenCalledTimes(1);
    });
});

describe("WorkflowInvocationState full page navigation", () => {
    it("keeps invocation actions inside a list item alongside navigation tabs", async () => {
        const { wrapper } = await mountInvocation(stories.Completed);
        const navigation = wrapper.get("ul.nav");

        expect(Array.from(navigation.element.children).every((child) => child.tagName === "LI")).toBe(true);
        expect(navigation.get("li.ml-auto").element.tagName).toBe("LI");
    });
});

// The stories' plays check the Report, Export and Debug tabs and the Cancel Workflow button.
describe("WorkflowInvocationState terminal state with a failed job", () => {
    it("reports an invocation with a failed job as not terminal while another job runs", async () => {
        const { wrapper } = await mountInvocation(stories.JobFailedWhileAnotherRuns);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(false);
    });

    it("reports an invocation with a failed job as terminal once every job has finished", async () => {
        const { wrapper } = await mountInvocation(stories.JobFailed);

        expect(isInvocationAndJobTerminal(wrapper)).toBe(true);
    });
});

describe("WorkflowInvocationState retry state", () => {
    it("shows loading, not 'not found', while a failed fetch waits to retry", async () => {
        const wrapper = await mountWithFakeStore(fakeInvocationStore(), "retrying-invocation");

        const alert = wrapper.findComponent(GAlert);
        expect(alert.props("variant")).toBe("info");
        expect(alert.findComponent(LoadingSpan).props("message")).toBe("Loading invocation");
        expect(alert.text()).not.toContain("Invocation not found.");
    });
});

describe("WorkflowInvocationState notebook reports", () => {
    it("switches notebook report ids through the route without remounting the invocation", async () => {
        const store = fakeInvocationStore();
        store.storeInvocation(invocationData.id, terminalJobsSummary);
        const router = createTestRouter();
        await router.push(`/workflows/invocations/${invocationData.id}/reports`);
        const wrapper = await mountWithFakeStore(store, invocationData.id, router);
        await wrapper.setProps({ tab: "reports" });
        const vm = wrapper.vm;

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
