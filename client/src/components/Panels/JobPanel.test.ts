import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type { ShowFullJobResponse } from "@/api/jobs";
import { MAX_CACHED_JOBS, useJobStore } from "@/stores/jobStore";
import { type Tool, useToolStore } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";

import JobPanel from "./JobPanel.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import JobStatusFilter from "@/components/Jobs/JobStatusFilter.vue";
import JobTimeRangeFilter from "@/components/Jobs/JobTimeRangeFilter.vue";

const { server, http } = useServerMock();

const router = injectTestRouter(getLocalVue());

// Default handler for tests that don't care about pagination; the scroll-cap test below
// overrides it with its own, since the most recently registered handler wins.
server.use(
    http.get("/api/jobs", ({ response }) => {
        return response(200).json([]);
    }),
);

/** The infinite scroll callback `ScrollList` registers on mount, captured so tests can
 * trigger additional pages without a real scroll event (same technique as ScrollList.test.ts). */
let loadMore: (() => void) | null = null;

vi.mock("@vueuse/core", async () => ({
    ...(await vi.importActual("@vueuse/core")),
    useInfiniteScroll: vi.fn((_element, callback) => {
        loadMore = callback;
        return {};
    }),
}));

/** Mocks a single scroll-to-bottom event that triggers `ScrollList` to load its next page. */
async function scrollOnce() {
    loadMore?.();
    await flushPromises();
}

function buildJob(overrides: Partial<ShowFullJobResponse> = {}): ShowFullJobResponse {
    return {
        id: "job1",
        state: "ok",
        model_class: "Job",
        create_time: "2024-01-01T00:00:00",
        update_time: "2024-01-01T00:00:00",
        inputs: {},
        outputs: {},
        output_collections: {},
        params: {},
        tool_id: "cat1",
        ...overrides,
    } as ShowFullJobResponse;
}

describe("JobPanel", () => {
    /** Created to ensure each wrapper is properly unmounted after each test. */
    let activeWrapper: VueWrapper | null = null;

    afterEach(() => {
        activeWrapper?.unmount();
        activeWrapper = null;
    });

    /** Mounts `JobPanel` against a fresh store/user, so each test gets its own isolated state
     * instead of sharing one `beforeEach`-mounted instance. `getLocalVue()` creates and activates
     * its own Pinia instance, so it must run before `useUserStore()` below -- otherwise the store
     * it sets state on isn't the one `mount()` ends up using. */
    function mountJobPanel({ showToolNames = false } = {}): VueWrapper {
        const localVue = getLocalVue();
        const userStore = useUserStore();
        userStore.currentUser = getFakeRegisteredUser({ id: "fakeUser", email: "fake_user_email" });
        userStore.showToolNamesInJobPanel = showToolNames;
        activeWrapper = mount(JobPanel as object, { localVue, router });
        return activeWrapper;
    }

    it("shows a job that lands in jobStore via another view while no filter is active", async () => {
        const wrapper = mountJobPanel();
        await flushPromises();

        const jobStore = useJobStore();
        jobStore.updateJob("job1", buildJob());
        await flushPromises();

        expect(wrapper.text()).toContain("cat1");
    });

    it("does not show a job belonging to another user (by user_id)", async () => {
        const wrapper = mountJobPanel();
        await flushPromises();

        const jobStore = useJobStore();
        jobStore.updateJob("job1", buildJob({ user_id: "otherUser" }));
        await flushPromises();

        expect(wrapper.text()).not.toContain("cat1");
    });

    it("does not show a job belonging to another user (by user_email)", async () => {
        const wrapper = mountJobPanel();
        await flushPromises();

        const jobStore = useJobStore();
        jobStore.updateJob("job1", buildJob({ user_email: "someone_else@example.com" }));
        await flushPromises();

        expect(wrapper.text()).not.toContain("cat1");
    });

    it("shows a job with no owner information (the common, non-admin case)", async () => {
        const wrapper = mountJobPanel();
        await flushPromises();

        const jobStore = useJobStore();
        jobStore.updateJob("job1", buildJob({ user_id: null, user_email: null }));
        await flushPromises();

        expect(wrapper.text()).toContain("cat1");
    });

    it.each(["running", "finishing"] as const)(
        "updates the state of a listed %s job via the periodic refresh",
        async (state) => {
            vi.useFakeTimers();
            try {
                let resolved = false;
                server.use(
                    http.get("/api/jobs", ({ response }) => {
                        return response(200).json([buildJob({ id: "activeJob", state: resolved ? "ok" : state })], {
                            headers: { total_matches: "1" },
                        });
                    }),
                );

                const wrapper = mountJobPanel();
                await flushPromises();
                await scrollOnce();

                expect(wrapper.find("#g-card-job-activeJob .job-state-badge").text()).toContain(state);

                resolved = true;
                await vi.advanceTimersByTimeAsync(3000);
                await flushPromises();

                expect(wrapper.find("#g-card-job-activeJob .job-state-badge").text()).toContain("ok");
            } finally {
                vi.useRealTimers();
            }
        },
    );

    it("refreshes new and changed jobs in a single request instead of a per-job poll", async () => {
        vi.useFakeTimers();
        try {
            const singleJobRequests: string[] = [];
            const jobsRequests: URLSearchParams[] = [];
            server.use(
                http.get("/api/jobs/{job_id}", ({ params, response }) => {
                    singleJobRequests.push(params.job_id as string);
                    return response(200).json(buildJob({ id: params.job_id as string, state: "ok" }));
                }),
                http.get("/api/jobs", ({ request, response }) => {
                    jobsRequests.push(new URL(request.url).searchParams);
                    return response(200).json(
                        [buildJob({ id: "job1", state: "running" }), buildJob({ id: "job2", state: "running" })],
                        { headers: { total_matches: "2" } },
                    );
                }),
            );

            mountJobPanel();
            await flushPromises();
            await scrollOnce();
            await vi.advanceTimersByTimeAsync(3000); // let a periodic refresh tick actually run
            await flushPromises();

            // No individual job requests: state updates ride the same cursor-bounded list request.
            expect(singleJobRequests).toEqual([]);
            expect(jobsRequests.length).toBeGreaterThan(1);
            // The refresh tick's own request: bounded by date_range_min, not scoped by state.
            const refreshRequest = jobsRequests.at(-1);
            expect(refreshRequest?.has("date_range_min")).toBe(true);
            expect(refreshRequest?.has("state")).toBe(false);
        } finally {
            vi.useRealTimers();
        }
    });

    it("anchors the refresh cursor to the server's clock, not a skewed browser clock", async () => {
        vi.useFakeTimers();
        try {
            // Browser clock runs a minute ahead of the server's.
            vi.setSystemTime(new Date("2024-01-01T12:01:00.000Z"));
            const serverNow = () => Date.now() - 60_000;
            const naive = (ms: number) => new Date(ms).toISOString().slice(0, -1);

            let job = buildJob({ id: "activeJob", state: "running", update_time: naive(serverNow() - 60_000) });
            server.use(
                http.get("/api/jobs", ({ request, response }) => {
                    // Mimic the server's date_range_min filter against the job's (naive, UTC) update_time.
                    const min = new URL(request.url).searchParams.get("date_range_min");
                    const matches = !min || Date.parse(`${job.update_time}Z`) >= Date.parse(min);
                    return response(200).json(matches ? [job] : [], {
                        headers: { total_matches: matches ? "1" : "0", date: new Date(serverNow()).toUTCString() },
                    });
                }),
            );

            const wrapper = mountJobPanel();
            await flushPromises();
            await scrollOnce();
            expect(wrapper.find("#g-card-job-activeJob .job-state-badge").text()).toContain("running");

            job = { ...job, state: "ok", update_time: naive(serverNow()) };
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();

            expect(wrapper.find("#g-card-job-activeJob .job-state-badge").text()).toContain("ok");
        } finally {
            vi.useRealTimers();
        }
    });

    it("refetches in name mode when the name toggle flips with filter text present", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                requests.push(new URL(request.url).searchParams);
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        useToolStore().saveAllTools([{ id: "cat1", name: "Concatenate datasets" }] as unknown as Tool[]);
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "concat");
        await flushPromises();
        await scrollOnce();
        expect(requests.at(-1)?.get("search")).toBe("tool:concat");

        useUserStore().showToolNamesInJobPanel = true;
        await flushPromises();
        await scrollOnce();

        expect(requests.at(-1)?.getAll("tool_id")).toEqual(["cat1"]);
    });

    it("pages by update_time and excludes hidden-tool jobs server-side", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                requests.push(new URL(request.url).searchParams);
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        mountJobPanel();
        await flushPromises();
        await scrollOnce();

        // `update_time`: a cursor on update_time means a job that changes state mid-scroll just
        // moves to the top instead of being skipped, unlike offset paging.
        expect(requests.at(-1)?.get("order_by")).toBe("update_time");
        // `exclude_tool_id`: hidden-tool jobs are excluded server-side, not fetched and dropped.
        expect(requests.at(-1)?.getAll("exclude_tool_id")).toEqual(["__DATA_FETCH__", "upload1"]);
    });

    it("pages older jobs via a date_range_max cursor instead of an offset", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                const url = new URL(request.url);
                requests.push(url.searchParams);
                const offset = requests.length === 1 ? 0 : 20;
                const jobs = Array.from({ length: 20 }, (_, i) =>
                    buildJob({
                        id: `job${offset + i}`,
                        update_time: new Date(Date.UTC(2024, 0, 1) - (offset + i) * 60_000).toISOString(),
                    }),
                );
                return response(200).json(jobs, { headers: { total_matches: "40" } });
            }),
        );

        mountJobPanel();
        await flushPromises();
        await scrollOnce(); // first page
        await scrollOnce(); // second page, should use the cursor from the first

        expect(requests).toHaveLength(2);
        expect(requests[0]?.has("date_range_max")).toBe(false);
        // The cursor is the oldest update_time loaded so far (job19's), not an offset.
        expect(requests[1]?.get("date_range_max")).toBe(new Date(Date.UTC(2024, 0, 1) - 19 * 60_000).toISOString());
        // offset always stays 0; paging further back is driven by the cursor, not an incrementing offset.
        expect(requests[1]?.get("offset")).toBe("0");
    });

    it("sets and clears the status quick-filter via JobStatusFilter", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                requests.push(new URL(request.url).searchParams);
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();

        wrapper.findComponent(JobStatusFilter).vm.$emit("update:active-group", "problem");
        await flushPromises();
        await scrollOnce();

        expect(requests.at(-1)?.getAll("state")).toEqual(["error", "failed"]);

        // Clicking the same group again toggles it off.
        wrapper.findComponent(JobStatusFilter).vm.$emit("update:active-group", undefined);
        await flushPromises();
        await scrollOnce();

        expect(requests.at(-1)?.has("state")).toBe(false);
    });

    it("clears a manually-picked state's stale text when a quick-filter group is toggled on", async () => {
        server.use(
            http.get("/api/jobs", ({ response }) => {
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "state:ok");
        await flushPromises();

        expect(wrapper.findComponent(FilterMenu).props("filterText")).toBe("state:ok");

        wrapper.findComponent(JobStatusFilter).vm.$emit("update:active-group", "active");
        await flushPromises();

        // The stale `state:ok` text is removed, not just overridden -- jobsFilterParams already
        // prefers status over state regardless, so this is about the visible text, not params.
        const filterText = wrapper.findComponent(FilterMenu).props("filterText") as string;
        expect(filterText).not.toContain("state:ok");
        expect(filterText).toContain("status:active");
    });

    it("sets and clears the time-range quick-filter via JobTimeRangeFilter", async () => {
        vi.useFakeTimers();
        try {
            vi.setSystemTime(new Date("2024-01-01T12:00:00.000Z"));
            const requests: URLSearchParams[] = [];
            server.use(
                http.get("/api/jobs", ({ request, response }) => {
                    requests.push(new URL(request.url).searchParams);
                    return response(200).json([], { headers: { total_matches: "0" } });
                }),
            );

            const wrapper = mountJobPanel();
            await flushPromises();

            wrapper.findComponent(JobTimeRangeFilter).vm.$emit("update:active-range", "1h");
            await flushPromises();
            await scrollOnce();

            expect(requests.at(-1)?.get("date_range_min")).toBe("2024-01-01T11:00:00.000Z");

            wrapper.findComponent(JobTimeRangeFilter).vm.$emit("update:active-range", undefined);
            await flushPromises();
            await scrollOnce();

            expect(requests.at(-1)?.has("date_range_min")).toBe(false);
        } finally {
            vi.useRealTimers();
        }
    });

    it("shows a manually-entered update_time filter as the 'custom' range, not a quick-pick one", async () => {
        server.use(
            http.get("/api/jobs", ({ response }) => {
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();

        expect(wrapper.findComponent(JobTimeRangeFilter).props("activeRange")).toBeUndefined();

        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "update_time>2024-01-01T00:00:00");
        await flushPromises();

        expect(wrapper.findComponent(JobTimeRangeFilter).props("activeRange")).toBe("custom");
    });

    it("stops retrying once an exhausted page is entirely rejected by the client matcher", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                requests.push(new URL(request.url).searchParams);
                // The server claims 3 jobs match `state:ok` but actually returns jobs in a
                // different state (e.g. a server/client filter disagreement). The client
                // matcher correctly rejects all of them.
                const jobs = [
                    buildJob({ id: "job1", state: "error" }),
                    buildJob({ id: "job2", state: "error" }),
                    buildJob({ id: "job3", state: "error" }),
                ];
                return response(200).json(jobs, { headers: { total_matches: "3" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "state:ok");
        await flushPromises();
        await scrollOnce();
        await flushPromises();

        expect(wrapper.text()).toContain("No jobs found");

        const requestCountAfterSettling = requests.length;
        await scrollOnce();
        await flushPromises();

        // The page has been exhausted and all jobs were rejected by the client matcher,
        // so no further requests should be made for this page.
        expect(requests.length).toBe(requestCountAfterSettling);
    });

    it("only requests the total count on the first page, keeping it stable on later pages", async () => {
        /** Tracks the values of the `include_total_count` query parameter for each request. */
        const includeTotalCountValues: (string | null)[] = [];
        const PAGE_SIZE = 20;
        const TOTAL_JOBS = PAGE_SIZE + 1;
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                const url = new URL(request.url);
                includeTotalCountValues.push(url.searchParams.get("include_total_count"));
                const cursor = url.searchParams.get("date_range_max");
                const isFirstPage = cursor === null;
                const count = isFirstPage ? PAGE_SIZE : TOTAL_JOBS - PAGE_SIZE;
                const jobs = Array.from({ length: count }, (_, i) =>
                    buildJob({
                        id: `job${i}`,
                        update_time: new Date(Date.UTC(2024, 0, 1) - i * 60_000).toISOString(),
                    }),
                );
                return response(200).json(jobs, isFirstPage ? { headers: { total_matches: `${TOTAL_JOBS}` } } : {});
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        await scrollOnce(); // completes the first page
        await scrollOnce(); // triggers and completes the second, shorter page

        expect(includeTotalCountValues).toEqual(["true", "false"]);
        expect(wrapper.text()).toContain("All jobs loaded");
    });

    it("includes upload jobs once the Include Uploads toggle is switched on", async () => {
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                const excludesUploads = new URL(request.url).searchParams.getAll("exclude_tool_id").length > 0;
                const jobs = excludesUploads ? [] : [buildJob({ id: "uploadJob", tool_id: "__DATA_FETCH__" })];
                return response(200).json(jobs, { headers: { total_matches: `${jobs.length}` } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        await scrollOnce();

        expect(wrapper.find("#g-card-job-uploadJob").exists()).toBe(false);

        await wrapper.find('[data-test-id="job-panel-include-uploads-toggle"]').setValue(true);
        await flushPromises();
        await scrollOnce();

        expect(wrapper.find("#g-card-job-uploadJob").exists()).toBe(true);
    });

    it("loads the tool store to search and title jobs by tool name", async () => {
        const requests: URLSearchParams[] = [];
        server.use(
            http.untyped.get("/api/tools", () => {
                return HttpResponse.json([{ id: "cat1", name: "Concatenate datasets" }]);
            }),
            http.get("/api/jobs", ({ request, response }) => {
                requests.push(new URL(request.url).searchParams);
                return response(200).json(
                    [buildJob({ id: "catJob" }), buildJob({ id: "goneJob", tool_id: "uninstalled_tool" })],
                    { headers: { total_matches: "2" } },
                );
            }),
        );

        const wrapper = mountJobPanel({ showToolNames: true });
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "concat");
        await flushPromises();
        await scrollOnce();

        expect(requests.at(-1)?.getAll("tool_id")).toEqual(["cat1"]);
        expect(wrapper.find("#g-card-job-catJob .job-card-title-text").text()).toBe("Concatenate datasets");
        expect(wrapper.find("#g-card-job-goneJob .job-card-title-text").text()).toBe("uninstalled_tool");
    });

    it("hides a job once a live update takes it out of the active filter's criteria", async () => {
        server.use(
            http.get("/api/jobs", ({ response }) => {
                return response(200).json([buildJob({ id: "job1", state: "queued" })], {
                    headers: { total_matches: "1" },
                });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "state:queued");
        await flushPromises();
        await scrollOnce();

        expect(wrapper.find("#g-card-job-job1").exists()).toBe(true);

        // Simulate the job reaching a terminal state while the panel is still showing it
        // (e.g. via JobState's own polling), same as a real state change would.
        useJobStore().updateJob("job1", buildJob({ id: "job1", state: "ok" }));
        await flushPromises();

        expect(wrapper.find("#g-card-job-job1").exists()).toBe(false);
    });

    it("picks up a new job matching the active filter via periodic refresh", async () => {
        vi.useFakeTimers();
        try {
            let newJobVisible = false;
            server.use(
                http.get("/api/jobs", ({ response }) => {
                    const jobs = newJobVisible ? [buildJob({ id: "newJob", state: "queued" })] : [];
                    return response(200).json(jobs, { headers: { total_matches: `${jobs.length}` } });
                }),
            );

            const wrapper = mountJobPanel();
            await flushPromises();
            wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "state:queued");
            await flushPromises();
            await scrollOnce();

            expect(wrapper.find("#g-card-job-newJob").exists()).toBe(false);

            // The job starts matching the filter sometime after the panel's initial fetch.
            newJobVisible = true;
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();

            expect(wrapper.find("#g-card-job-newJob").exists()).toBe(true);
        } finally {
            vi.useRealTimers();
        }
    });

    it("doesn't reset-loop the refresh under a status filter nothing currently matches", async () => {
        vi.useFakeTimers();
        try {
            vi.setSystemTime(new Date("2024-01-01T12:00:00.000Z"));
            const refreshRequests: URLSearchParams[] = [];
            server.use(
                http.get("/api/jobs", ({ request, response }) => {
                    const params = new URL(request.url).searchParams;
                    if (params.has("state")) {
                        // The filtered load: nothing is actually queued.
                        return response(200).json([], { headers: { total_matches: "0" } });
                    }
                    // The refresh query (state is intentionally left out of it). A server with 100
                    // jobs in other states, last updated well before "now", should only come back
                    // empty once the refresh cursor is a recent bound, not a missing or stale one.
                    refreshRequests.push(params);
                    const dateRangeMin = params.get("date_range_min");
                    const isRecentBound = dateRangeMin !== null && Date.parse(dateRangeMin) >= Date.now() - 60_000;
                    const jobs = isRecentBound
                        ? []
                        : Array.from({ length: 100 }, (_, i) => buildJob({ id: `other${i}`, state: "ok" }));
                    return response(200).json(jobs, { headers: { total_matches: `${jobs.length}` } });
                }),
            );

            const wrapper = mountJobPanel();
            await flushPromises();
            wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "state:queued");
            await flushPromises();
            await scrollOnce();

            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();

            // Each refresh carried a recent date_range_min, so the mock server-with-other-jobs
            // never matched and the list never had reason to reset.
            expect(refreshRequests.length).toBeGreaterThan(0);
            for (const params of refreshRequests) {
                expect(params.has("date_range_min")).toBe(true);
            }
            expect(wrapper.text()).not.toContain("other0");
        } finally {
            vi.useRealTimers();
        }
    });

    it("shows an invalid filter error with a clear-search hint", async () => {
        const wrapper = mountJobPanel();
        await flushPromises();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "xx:ss");
        await flushPromises();
        await scrollOnce();

        const alert = wrapper.find(".alert-danger");
        expect(alert.text()).toContain("Invalid filter(s) in query: xx");
        expect(alert.text()).toContain("Clear your search or click the button at the bottom of the list to retry.");
    });

    it("doesn't re-warn on every periodic re-check tick while the filter stays invalid", async () => {
        vi.useFakeTimers();
        try {
            const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => {});
            const wrapper = mountJobPanel();
            await flushPromises();
            wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "xx:ss");
            await flushPromises();
            warnSpy.mockClear(); // only care about warnings from the periodic re-check below, not the initial load

            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();

            expect(warnSpy).not.toHaveBeenCalled();
        } finally {
            vi.useRealTimers();
        }
    });

    it("drops a page that resolves after the filter changed", async () => {
        let releaseStalePage: () => void = () => {};
        const stalePage = new Promise<void>((resolve) => {
            releaseStalePage = resolve;
        });
        server.use(
            http.get("/api/jobs", async ({ request, response }) => {
                if (new URL(request.url).searchParams.get("search") === "tool:cat1") {
                    return response(200).json([], { headers: { total_matches: "0" } });
                }
                await stalePage;
                return response(200).json([buildJob({ id: "staleJob", tool_id: "random_lines1" })], {
                    headers: { total_matches: "1" },
                });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        loadMore?.();
        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "tool_id:cat1");
        await flushPromises();
        await scrollOnce();
        releaseStalePage();
        await flushPromises();

        expect(wrapper.find("#g-card-job-staleJob").exists()).toBe(false);
    });

    it("keeps the spinner on for a still-in-flight request even if an older, discarded one resolves first", async () => {
        let resolveOld: (() => void) | undefined;
        let resolveNew: (() => void) | undefined;
        server.use(
            http.get("/api/jobs", async ({ request, response }) => {
                const isNewFilter = new URL(request.url).searchParams.get("search") === "tool:cat1";
                await new Promise<void>((resolve) => {
                    if (isNewFilter) {
                        resolveNew = resolve;
                    } else {
                        resolveOld = resolve;
                    }
                });
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        loadMore?.();
        await flushPromises();
        // The initial (soon-to-be-discarded) fetch is now in flight.

        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "tool_id:cat1");
        await flushPromises();
        loadMore?.(); // now bound to the remounted ScrollList for the new filter
        await flushPromises();
        // The new filter's own fetch is now also in flight; both requests are pending.

        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(true);

        resolveOld?.();
        await flushPromises();

        // The old, discarded request resolving must not clear the spinner for the still-pending new one.
        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(true);

        resolveNew?.();
        await flushPromises();

        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(false);
    });

    it("doesn't leave the spinner stuck if typing an invalid filter fails before a prior request resolves", async () => {
        let resolveOld: (() => void) | undefined;
        server.use(
            http.get("/api/jobs", async ({ response }) => {
                await new Promise<void>((resolve) => {
                    resolveOld = resolve;
                });
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();
        loadMore?.();
        await flushPromises();

        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(true);

        wrapper.findComponent(FilterMenu).vm.$emit("update:filter-text", "xx:ss");
        await flushPromises();
        loadMore?.(); // now bound to the remounted ScrollList for the invalid filter
        await flushPromises();

        resolveOld?.();
        await flushPromises();

        expect(wrapper.findComponent(FilterMenu).props("loading")).toBe(false);
    });

    it("keeps showing more jobs once scrolling has loaded past jobStore's cache cap", async () => {
        // Pages through a pool larger than MAX_CACHED_JOBS, so later pages' `updateJob` calls
        // would evict earlier pages' jobs from the store if the panel didn't retain them
        // (see `addCurrentJob`). Each job has a distinct update_time, one minute apart, and the
        // mock filters by date_range_max the way a real cursor-bounded backend would (inclusive,
        // so the cursor job itself repeats on the next page and is deduped client-side).
        const PAGE_SIZE = 20;
        const TOTAL_JOBS = MAX_CACHED_JOBS + PAGE_SIZE;
        const updateTimeFor = (i: number) => new Date(Date.UTC(2024, 0, 1) - i * 60_000).toISOString();
        server.use(
            http.get("/api/jobs", ({ request, response }) => {
                const url = new URL(request.url);
                const limit = Number(url.searchParams.get("limit") ?? `${PAGE_SIZE}`);
                const cursor = url.searchParams.get("date_range_max");
                const startIndex =
                    cursor === null ? 0 : Math.round((Date.UTC(2024, 0, 1) - Date.parse(cursor)) / 60_000);
                const jobs = Array.from({ length: Math.min(limit, TOTAL_JOBS - startIndex) }, (_, i) =>
                    buildJob({ id: `job${startIndex + i}`, update_time: updateTimeFor(startIndex + i) }),
                );
                return response(200).json(jobs, { headers: { total_matches: `${TOTAL_JOBS}` } });
            }),
        );

        const wrapper = mountJobPanel();
        await flushPromises();

        // Each page after the first renders one duplicate (the inclusive cursor boundary) before
        // ScrollList's own dedup via item-key settles it, so scroll generously past the exact count.
        for (let i = 0; i < Math.ceil(TOTAL_JOBS / (PAGE_SIZE - 1)) + 1; i++) {
            await scrollOnce();
        }

        expect(wrapper.text()).toContain("All jobs loaded");
        const cardIds = wrapper.findAll(".g-card").map((card) => card.attributes("id"));
        expect(cardIds.length).toBe(TOTAL_JOBS);
        expect(cardIds[0]).toBe("g-card-job-job0");
        expect(cardIds.at(-1)).toBe(`g-card-job-job${TOTAL_JOBS - 1}`);
    });
});
