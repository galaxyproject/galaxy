import { getFakeHistorySummary } from "@tests/test-data";
import flushPromises from "flush-promises";
import { http as rawHttp } from "msw";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { HistorySummary } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { ApiError, MAX_RETRIES } from "@/utils/simple-error";

import { emitSse, sseMockFactory, useVisibilityPatch } from "./_testing/sseStoreSupport";
import { useHistoryStore } from "./historyStore";
import * as userQueries from "./users/queries";
import { useUserStore } from "./userStore";

const RETRY_BACKOFF_BASE_MS = 2000;
const RETRY_BACKOFF_CAP_MS = 30_000;

// ``vi.mock`` is hoisted above module-level ``const`` declarations, so the
// capture-state has to be built via ``vi.hoisted`` to be visible to the factory.
const sseState = vi.hoisted(() => {
    return {
        onEvent: null as ((event: MessageEvent) => void) | null,
        connect: vi.fn(),
        disconnect: vi.fn(),
    };
});

vi.mock("@/composables/useNotificationSSE", () => sseMockFactory(sseState));

// `watchHistory(app)` is the polling handler invoked on the short/long
// interval. We mock it so each invocation is observable without pulling in
// the history-items store, dataset store, and Galaxy app instance.
const mockWatchHistory = vi.fn().mockResolvedValue(undefined);
const mockRefreshHistoryFromPush = vi.fn().mockResolvedValue(undefined);
vi.mock("@/watch/watchHistory", () => ({
    ACTIVE_POLLING_INTERVAL: 3000,
    INACTIVE_POLLING_INTERVAL: 60_000,
    watchHistory: () => mockWatchHistory(),
    refreshHistoryFromPush: () => mockRefreshHistoryFromPush(),
}));

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({ name: "fake-galaxy" }),
}));

const { server, http } = useServerMock();

const CURRENT_USER = { id: "user-1", email: "user@example.org", total_disk_usage: 0, preferences: {} };

function registerDefaultHandlers({ enableSse }: { enableSse: boolean }) {
    server.use(
        rawHttp.get("/api/users/current", () => HttpResponse.json(CURRENT_USER)),
        http.get("/api/configuration", ({ response }) => {
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            return response(200).json({ enable_sse_updates: enableSse } as any);
        }),
    );
}

/** Counts the requests that refresh the current user, which carries the user's disk usage. */
function countCurrentUserRequests() {
    const requests = { count: 0 };
    server.use(
        rawHttp.get("/api/users/current", () => {
            requests.count++;
            return HttpResponse.json(CURRENT_USER);
        }),
    );
    return requests;
}

async function primeStore(startFn: () => void): Promise<void> {
    startFn();
    // Config load is async; let the watch fire and the initial fetch complete.
    await flushPromises();
    await vi.runOnlyPendingTimersAsync();
    await flushPromises();
}

describe("historyStore — config-driven SSE vs polling", () => {
    let visibility: ReturnType<typeof useVisibilityPatch>;

    beforeEach(() => {
        setActivePinia(createPinia());
        sseState.connect.mockClear();
        sseState.disconnect.mockClear();
        sseState.onEvent = null;
        mockWatchHistory.mockClear();
        mockRefreshHistoryFromPush.mockClear();
        vi.useFakeTimers();
        visibility = useVisibilityPatch();
    });

    afterEach(() => {
        visibility.restore();
        vi.useRealTimers();
    });

    describe("when enable_sse_updates is true (SSE scenario)", () => {
        beforeEach(() => {
            registerDefaultHandlers({ enableSse: true });
        });

        it("primes the store with one initial load, connects SSE, and does not keep polling", async () => {
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());

            expect(sseState.connect).toHaveBeenCalledTimes(1);
            // One-shot initial fetch so the history panel isn't empty before
            // the first SSE event arrives.
            expect(mockWatchHistory).toHaveBeenCalledTimes(1);

            // Advance past the short polling interval (3s) several times and
            // confirm the polling handler is not invoked a second time in SSE mode.
            vi.advanceTimersByTime(30_000);
            await flushPromises();
            expect(mockWatchHistory).toHaveBeenCalledTimes(1);
        });

        it("does not start polling when the tab regains visibility", async () => {
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());
            expect(mockWatchHistory).toHaveBeenCalledTimes(1);

            // Simulate a tab hide/show cycle. `useResourceWatcher` registers
            // a `visibilitychange` listener whose handler calls
            // `startWatchingResourceIfNeeded` — in SSE mode that would
            // silently resume polling. Because we never instantiated the
            // watcher, no listener should exist and no poll should fire.
            visibility.set("hidden");
            visibility.set("visible");

            await flushPromises();
            vi.advanceTimersByTime(30_000);
            await flushPromises();
            expect(mockWatchHistory).toHaveBeenCalledTimes(1);
        });

        it("triggers refreshHistoryFromPush when an SSE event names the current history", async () => {
            // This test asserts the store's *decision* to refresh, not the refresh
            // itself — ``refreshHistoryFromPush`` is mocked so we can observe the
            // dispatch. The real refresh is covered end-to-end in the Selenium
            // SSE integration tests (see test/integration_selenium/test_history_sse.py).
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());
            // Drive the store to a known current-history id so the handler has
            // something to match against. ``currentHistoryId`` is a computed
            // that only returns the stored id when the history is present in
            // ``storedHistories``, so the history has to be registered too.
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            store.setHistory({ id: "hist-1" } as any);
            store.setCurrentHistoryId("hist-1");

            mockRefreshHistoryFromPush.mockClear();
            emitSse(sseState, "history_update", { history_ids: ["hist-1", "hist-2"] });
            await flushPromises();

            expect(mockRefreshHistoryFromPush).toHaveBeenCalledTimes(1);
        });

        it("ignores SSE history events that do not include the current history", async () => {
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());
            store.setCurrentHistoryId("hist-1");

            mockRefreshHistoryFromPush.mockClear();
            emitSse(sseState, "history_update", { history_ids: ["hist-2"] });
            await flushPromises();

            expect(mockRefreshHistoryFromPush).not.toHaveBeenCalled();
        });

        it("doesn't refresh the user when another own history changes size", async () => {
            // The server sends ``user_quota_update`` for usage changes, so history sizes don't matter here
            const store = useHistoryStore();
            await useUserStore().loadUser(false);
            await primeStore(() => store.startWatchingHistory());
            store.setHistory(getFakeHistorySummary({ id: "hist-1" }));
            store.setCurrentHistoryId("hist-1");
            store.setHistory({ ...getFakeHistorySummary({ id: "hist-2" }), user_id: CURRENT_USER.id, size: 100 });
            server.use(
                rawHttp.get("/api/histories/:historyId", () => HttpResponse.json({ size: 200, contents_active: {} })),
                rawHttp.get("/api/histories/:historyId/contents", () =>
                    HttpResponse.json({ stats: { total_matches: 0 }, contents: [] }),
                ),
            );
            const userRequests = countCurrentUserRequests();

            emitSse(sseState, "history_update", { history_ids: ["hist-2"] });
            await flushPromises();

            expect(userRequests.count).toBe(0);
        });
    });

    describe("when enable_sse_updates is false (polling scenario)", () => {
        beforeEach(() => {
            registerDefaultHandlers({ enableSse: false });
        });

        it("does not connect SSE and polls on the configured interval", async () => {
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());

            expect(sseState.connect).not.toHaveBeenCalled();

            // The resource watcher invokes the handler immediately on start
            // and then re-schedules after each completion. Advance past the
            // short interval and confirm repeated invocations.
            const initialCalls = mockWatchHistory.mock.calls.length;
            expect(initialCalls).toBeGreaterThanOrEqual(1);

            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();
            expect(mockWatchHistory.mock.calls.length).toBeGreaterThan(initialCalls);
        });

        it("calling startWatchingHistory again is idempotent (no second SSE, polling tick count +1 only)", async () => {
            const store = useHistoryStore();
            await primeStore(() => store.startWatchingHistory());

            const pollsAfterFirst = mockWatchHistory.mock.calls.length;

            store.startWatchingHistory();
            await flushPromises();

            expect(sseState.connect).not.toHaveBeenCalled();
            // Calling again must not schedule a second independent polling loop.
            // Advance past one interval and confirm only one handler tick fires,
            // not two.
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();
            // Exactly one additional poll after the 3000ms advance — anything
            // else means a second independent polling loop was scheduled.
            const deltaAfterSecond = mockWatchHistory.mock.calls.length - pollsAfterFirst;
            expect(deltaAfterSecond).toBe(1);
        });
    });
});

describe("historyStore — deleting histories", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        server.use(
            http.get("/api/histories/count", ({ response }) => response(200).json(0)),
            rawHttp.delete("/api/histories/:historyId", ({ params }) => HttpResponse.json({ id: params.historyId })),
            rawHttp.put("/api/histories/batch/delete", () => HttpResponse.json([{ id: "hist-2" }])),
            rawHttp.post("/api/histories/:historyId/archive", ({ params }) =>
                HttpResponse.json({ id: params.historyId, archived: false }),
            ),
        );
    });

    const deletions = {
        deleteHistory: (purge: boolean) => useHistoryStore().deleteHistory("hist-2", purge),
        deleteHistories: (purge: boolean) => useHistoryStore().deleteHistories(["hist-2"], purge),
        archiveHistoryById: (purge: boolean) => useHistoryStore().archiveHistoryById("hist-2", undefined, purge),
    };

    it.each([
        ["deleteHistory", true],
        ["deleteHistory", false],
        ["deleteHistories", true],
        ["deleteHistories", false],
        ["archiveHistoryById", true],
        ["archiveHistoryById", false],
    ] as const)("%s with purge=%s refreshes the user only when purging", async (operation, purge) => {
        const userRequests = countCurrentUserRequests();

        await deletions[operation](purge);
        await flushPromises();

        expect(userRequests.count).toBe(purge ? 1 : 0);
    });
});

describe("historyStore — createNewHistory", () => {
    let requested: string[];

    beforeEach(() => {
        setActivePinia(createPinia());
        requested = [];
        server.use(
            http.get("/api/histories/count", ({ response }) => response(200).json(4)),
            // the one request that both creates and selects; POSTing /api/histories
            // instead would go unhandled here, which is the point
            rawHttp.get("/history/create_new_current", ({ request }) => {
                const name = new URL(request.url).searchParams.get("name");
                requested.push(`create ${name ?? "default"}`);
                return name
                    ? HttpResponse.json({ id: "named-history", name })
                    : HttpResponse.json({ id: "default-history", name: "Unnamed history" });
            }),
            rawHttp.get("/history/set_as_current", ({ request }) => {
                const id = new URL(request.url).searchParams.get("id");
                requested.push(`select ${id}`);
                return HttpResponse.json({ id, name: "RNA run" });
            }),
        );
    });

    it("creates a history with the server's default name", async () => {
        const store = useHistoryStore();

        await store.createNewHistory();

        expect(requested).toEqual(["create default"]);
        expect(store.currentHistoryId).toBe("default-history");
        expect(store.totalHistoryCount).toBe(4);
    });

    it("creates a named history and switches to it", async () => {
        const store = useHistoryStore();

        await store.createNewHistory("RNA run");

        expect(requested).toEqual(["create RNA run"]);
        expect(store.currentHistoryId).toBe("named-history");
        expect(store.totalHistoryCount).toBe(4);
    });

    it.each([undefined, "RNA run"])("queues creation (%s) behind an in-flight switch", async (name) => {
        let releaseSwitch = () => {};
        const switchPending = new Promise<void>((resolve) => {
            releaseSwitch = resolve;
        });
        server.use(
            rawHttp.get("/history/set_as_current", async ({ request }) => {
                const id = new URL(request.url).searchParams.get("id");
                requested.push(`select ${id}`);
                await switchPending;
                return HttpResponse.json({ id, name: "other" });
            }),
        );
        const store = useHistoryStore();
        const switching = store.setCurrentHistory("other-history");
        await flushPromises();
        const creating = store.createNewHistory(name);
        await flushPromises();
        const beforeRelease = [...requested];
        releaseSwitch();
        await Promise.all([switching, creating]);

        expect(beforeRelease).toEqual(["select other-history"]);
        expect(requested).toEqual(["select other-history", `create ${name ?? "default"}`]);
        expect(store.currentHistoryId).toBe(name ? "named-history" : "default-history");
        expect(store.changingCurrentHistory).toBe(false);
    });

    it.each([undefined, "RNA run"])("queues a switch behind creation (%s)", async (name) => {
        let releaseCreate = () => {};
        const createPending = new Promise<void>((resolve) => {
            releaseCreate = resolve;
        });
        server.use(
            rawHttp.get("/history/create_new_current", async () => {
                requested.push("create");
                await createPending;
                return HttpResponse.json({ id: "new-history", name: name ?? "Unnamed history" });
            }),
        );
        const store = useHistoryStore();
        const creating = store.createNewHistory(name);
        await flushPromises();
        const switching = store.setCurrentHistory("other-history");
        await flushPromises();
        const beforeRelease = [...requested];
        releaseCreate();
        await Promise.all([creating, switching]);

        expect(beforeRelease).toEqual(["create"]);
        expect(requested).toEqual(["create", "select other-history"]);
        expect(store.currentHistoryId).toBe("other-history");
        expect(store.changingCurrentHistory).toBe(false);
    });

    it("continues with creation after a queued switch fails", async () => {
        server.use(
            rawHttp.get("/history/set_as_current", () =>
                HttpResponse.json({ err_msg: "switch failed" }, { status: 500 }),
            ),
        );
        const store = useHistoryStore();
        const switching = store.setCurrentHistory("other-history");
        const rejected = expect(switching).rejects.toThrow("switch failed");
        const creating = store.createNewHistory("RNA run");
        await rejected;
        await creating;

        expect(store.currentHistoryId).toBe("named-history");
        expect(store.changingCurrentHistory).toBe(false);
    });

    it("still switches to a named history when the count refresh fails", async () => {
        server.use(
            http.get("/api/histories/count", ({ response }) =>
                response("5XX").json({ err_msg: "count is down", err_code: 500 }, { status: 500 }),
            ),
        );
        const store = useHistoryStore();

        await expect(store.createNewHistory("RNA run")).resolves.toBeUndefined();

        expect(requested).toEqual(["create RNA run"]);
        expect(store.currentHistoryId).toBe("named-history");
    });
});

describe("historyStore — filling the own-history cache beside the paginated list", () => {
    const summaries = [
        { id: "h1", name: "one", update_time: "2026-01-02T00:00:00" },
        { id: "h2", name: "two", update_time: "2026-01-01T00:00:00" },
    ];
    let requestedLimits: string[];
    let releaseCacheFill: () => void;
    let cacheFillPending: Promise<void>;

    beforeEach(() => {
        setActivePinia(createPinia());
        requestedLimits = [];
        cacheFillPending = new Promise<void>((resolve) => {
            releaseCacheFill = resolve;
        });
        server.use(
            http.get("/api/histories", async ({ request, response }) => {
                const limit = new URL(request.url).searchParams.get("limit");
                requestedLimits.push(String(limit));
                // the cache fill is held open so the paginated load lands while
                // it is still running, which is the case the palette creates
                if (limit === "25") {
                    await cacheFillPending;
                }
                return response(200).json(summaries as never);
            }),
            http.get("/api/histories/count", ({ response }) => response(200).json(40)),
        );
    });

    it("leaves the scroll list's offset where it was", async () => {
        const store = useHistoryStore();
        store.historiesOffset = 10;

        const filling = store.fetchOwnHistories({ limit: 25 });
        releaseCacheFill();
        await filling;

        expect(store.historiesOffset).toBe(10);
        expect(store.histories.map((history) => history.id)).toContain("h1");
    });

    it("does not swallow a paginated load started while it runs", async () => {
        const store = useHistoryStore();

        const filling = store.fetchOwnHistories({ limit: 25 });
        await store.loadHistories(true);
        releaseCacheFill();
        await filling;

        expect(requestedLimits).toContain("10");
    });
    it("counts as the own listing only once an unfiltered page landed", async () => {
        const store = useHistoryStore();
        releaseCacheFill();

        await store.fetchOwnHistories({ search: "name-contains=h1", limit: 25 });
        expect(store.hasLoadedOwnHistories).toBe(false);

        await store.fetchOwnHistories({ limit: 25 });
        expect(store.hasLoadedOwnHistories).toBe(true);
    });

    it("counts a scroll page as the own listing only once it reached the end", async () => {
        const fullPage = Array.from({ length: 10 }, (_, index) => ({
            id: `p${index}`,
            name: `page ${index}`,
            update_time: "2026-01-03T00:00:00",
        }));
        server.use(http.get("/api/histories", ({ response }) => response(200).json(fullPage as never)));
        const store = useHistoryStore();

        await store.loadHistories(true);
        expect(store.hasLoadedOwnHistories).toBe(false);

        server.use(http.get("/api/histories", ({ response }) => response(200).json(summaries as never)));
        await store.loadHistories(true);
        expect(store.hasLoadedOwnHistories).toBe(true);
    });

    it("shares identical concurrent cache fills", async () => {
        const store = useHistoryStore();
        const first = store.fetchOwnHistories({ limit: 25 });
        const second = store.fetchOwnHistories({ limit: 25 });
        releaseCacheFill();
        await Promise.all([first, second]);

        expect(requestedLimits).toEqual(["25"]);
        expect(store.histories.map((history) => history.id)).toEqual(["h1", "h2"]);
    });

    it("retries an identical cache fill after rejection", async () => {
        let attempts = 0;
        server.use(
            http.get("/api/histories", ({ response }) => {
                if (++attempts === 1) {
                    return response("5XX").json({ err_msg: "listing failed", err_code: 500 }, { status: 500 });
                }
                return response(200).json(summaries as never);
            }),
        );
        const store = useHistoryStore();
        await expect(store.fetchOwnHistories({ limit: 25 })).rejects.toThrow("listing failed");
        await store.fetchOwnHistories({ limit: 25 });

        expect(attempts).toBe(2);
        expect(store.histories.map((history) => history.id)).toEqual(["h1", "h2"]);
    });
});

function historySummary(id: string, name: string): HistorySummary {
    return { id, name, archived: false, deleted: false, purged: false, update_time: "2026-01-01" } as HistorySummary;
}

describe("historyStore — content stats", () => {
    const CONTENT_STATS = { size: 10, contents_active: { active: 1 }, update_time: "2026-01-02" };

    beforeEach(() => {
        setActivePinia(createPinia());
    });

    it("does not re-add a deleted history when its content stats arrive late", async () => {
        let releaseStats!: () => void;
        const statsHeld = new Promise<void>((resolve) => {
            releaseStats = resolve;
        });
        server.use(
            rawHttp.get("/api/histories/count", () => HttpResponse.json(1)),
            rawHttp.delete("/api/histories/hist-2", () => HttpResponse.json({ id: "hist-2" })),
            rawHttp.get("/api/histories/hist-2", async () => {
                await statsHeld;
                return HttpResponse.json(CONTENT_STATS);
            }),
        );
        const historyStore = useHistoryStore();
        historyStore.setHistory(historySummary("hist-1", "B"));
        historyStore.setHistory(historySummary("hist-2", "A"));
        historyStore.setCurrentHistoryId("hist-1");

        const statsUpdate = historyStore.updateContentStats("hist-2");
        await historyStore.deleteHistory("hist-2");
        releaseStats();
        await statsUpdate;

        expect(historyStore.getHistoryById("hist-2", false)).toBeNull();
        expect(historyStore.histories.map((h) => h.id)).toEqual(["hist-1"]);
    });

    it("merges late content stats into a history that is still cached", async () => {
        server.use(rawHttp.get("/api/histories/hist-2", () => HttpResponse.json(CONTENT_STATS)));
        const historyStore = useHistoryStore();
        historyStore.setHistory(historySummary("hist-2", "A"));

        await historyStore.updateContentStats("hist-2");

        expect(historyStore.getHistoryById("hist-2", false)).toMatchObject({ name: "A", size: 10 });
    });
});

describe("history loading failures during user initialization", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        vi.spyOn(userQueries, "getCurrentUser").mockResolvedValue(null);
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it.each([1, 2])("allows retry after history count request %i fails", async (failedRequest) => {
        let countRequests = 0;
        const listRequest = vi.fn();
        server.use(
            rawHttp.get("/api/histories/count", () => {
                countRequests++;
                return countRequests === failedRequest ? HttpResponse.error() : HttpResponse.json(1);
            }),
            http.get("/api/histories", () => {
                listRequest();
                return HttpResponse.json([{ id: "history-1", name: "Test history", genome_build: "?" }]);
            }),
        );
        const userStore = useUserStore();
        const historyStore = useHistoryStore();

        // Concurrent callers share the failing initialization request.
        const results = await Promise.allSettled([userStore.loadUser(), userStore.loadUser()]);
        expect(results.map((result) => result.status)).toEqual(["rejected", "rejected"]);
        expect(userQueries.getCurrentUser).toHaveBeenCalledTimes(1);
        expect(countRequests).toBe(failedRequest);
        expect(historyStore.historiesLoading).toBe(false);

        await expect(userStore.loadUser()).resolves.toBeUndefined();
        expect(userQueries.getCurrentUser).toHaveBeenCalledTimes(2);
        expect(historyStore.historiesLoading).toBe(false);
        expect(listRequest).toHaveBeenCalledTimes(1);
        expect(historyStore.totalHistoryCount).toBe(1);

        // Successful initialization remains cached.
        await userStore.loadUser();
        expect(userQueries.getCurrentUser).toHaveBeenCalledTimes(2);
    });

    it("allows user-only initialization after history loading fails", async () => {
        server.use(rawHttp.get("/api/histories/count", () => HttpResponse.error()));
        const userStore = useUserStore();
        await expect(userStore.loadUser()).rejects.toThrow();
        await expect(userStore.loadUser(false)).resolves.toBeUndefined();
        expect(userQueries.getCurrentUser).toHaveBeenCalledTimes(2);
    });
});

describe("loading a single history", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    afterEach(() => {
        vi.restoreAllMocks();
        vi.useRealTimers();
    });

    it("loads the history on a later lookup after a request fails to reach the server", async () => {
        vi.useFakeTimers();
        const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
        server.use(rawHttp.get("/api/histories/:history_id", () => HttpResponse.error()));
        const historyStore = useHistoryStore();

        expect(historyStore.getHistoryById("history-1")).toBeNull();
        await vi.waitFor(() => expect(warn).toHaveBeenCalled());
        await flushPromises();
        // Hidden while a retry is pending.
        expect(historyStore.getHistoryLoadError("history-1")).toBeNull();

        server.use(
            rawHttp.get("/api/histories/:history_id", () =>
                HttpResponse.json({ id: "history-1", name: "Test history" }),
            ),
        );
        await vi.advanceTimersByTimeAsync(RETRY_BACKOFF_CAP_MS);
        historyStore.getHistoryById("history-1");
        await vi.waitFor(() => expect(historyStore.getHistoryById("history-1")?.name).toBe("Test history"));
        expect(historyStore.getHistoryLoadError("history-1")).toBeNull();
    });

    it("stops retrying a history that keeps failing to reach the server", async () => {
        vi.useFakeTimers();
        const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
        let requests = 0;
        server.use(
            rawHttp.get("/api/histories/:history_id", () => {
                requests += 1;
                return HttpResponse.error();
            }),
        );
        const historyStore = useHistoryStore();

        for (let i = 0; i < 10; i++) {
            historyStore.getHistoryById("history-1");
            await flushPromises();
            await vi.waitFor(() => expect(warn).toHaveBeenCalledTimes(Math.min(i + 1, MAX_RETRIES + 1)));
            if (i < MAX_RETRIES) {
                expect(historyStore.getHistoryLoadError("history-1")).toBeNull();
            }
            await vi.advanceTimersByTimeAsync(RETRY_BACKOFF_CAP_MS);
        }
        expect(requests).toBe(MAX_RETRIES + 1);
        expect(historyStore.getHistoryLoadError("history-1")).toBeInstanceOf(Error);
    });

    it("rejects an awaited load that fails to reach the server and backs off", async () => {
        vi.useFakeTimers();
        let requests = 0;
        server.use(
            rawHttp.get("/api/histories/:history_id", () => {
                requests += 1;
                return HttpResponse.error();
            }),
        );
        const historyStore = useHistoryStore();

        await expect(historyStore.loadHistoryById("history-1")).rejects.toThrow();
        expect(historyStore.getHistoryLoadError("history-1")).toBeNull();
        historyStore.getHistoryById("history-1");
        await flushPromises();
        expect(requests).toBe(1);
    });

    it("surfaces a non-retryable error immediately", async () => {
        server.use(
            rawHttp.get("/api/histories/:history_id", () =>
                HttpResponse.json({ err_msg: "History not found" }, { status: 404 }),
            ),
        );
        const historyStore = useHistoryStore();

        historyStore.getHistoryById("history-404");
        await vi.waitFor(() => expect(historyStore.getHistoryLoadError("history-404")).toBeInstanceOf(Error));
    });

    it("returns the error of an awaited load, even while a retry is pending", async () => {
        vi.useFakeTimers();
        server.use(
            rawHttp.get("/api/histories/:history_id", () =>
                HttpResponse.json({ err_msg: "Service Unavailable" }, { status: 503 }),
            ),
        );
        const historyStore = useHistoryStore();

        const error = await historyStore.loadHistoryById("history-503");
        // The mock sends no Galaxy request id, so the error middleware words the message from the status.
        expect(error?.message).toContain("(503)");
        expect(historyStore.getHistoryLoadError("history-503")).toBeNull();
    });

    it("keeps Retry-After on a failed history load", async () => {
        vi.useFakeTimers();
        server.use(
            rawHttp.get("/api/histories/:history_id", () =>
                HttpResponse.json({ err_msg: "Service Unavailable" }, { status: 503, headers: { "Retry-After": "9" } }),
            ),
        );
        const historyStore = useHistoryStore();

        const error = await historyStore.loadHistoryById("history-retry-after");
        expect(error).toBeInstanceOf(ApiError);
        expect((error as ApiError).retryAfterMs).toBe(9000);
    });

    it("waits out a backoff before refetching a history after a retryable error", async () => {
        vi.useFakeTimers();
        // Lowest jitter: the first backoff is RETRY_BACKOFF_BASE_MS / 2.
        vi.spyOn(Math, "random").mockReturnValue(0);
        let requests = 0;
        server.use(
            rawHttp.get("/api/histories/:history_id", () => {
                requests += 1;
                return HttpResponse.json({ err_msg: "Service Unavailable" }, { status: 503 });
            }),
        );
        const historyStore = useHistoryStore();

        historyStore.getHistoryById("history-backoff");
        await flushPromises();
        expect(requests).toBe(1);
        expect(historyStore.getHistoryLoadError("history-backoff")).toBeNull();

        historyStore.getHistoryById("history-backoff");
        historyStore.getHistoryNameById("history-backoff");
        await flushPromises();
        expect(requests).toBe(1);

        await vi.advanceTimersByTimeAsync(RETRY_BACKOFF_BASE_MS / 2);
        historyStore.getHistoryById("history-backoff");
        await flushPromises();
        expect(requests).toBe(2);
    });
});
