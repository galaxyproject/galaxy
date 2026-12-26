import { getFakeRegisteredUser } from "@tests/test-data";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { useUserStore } from "@/stores/userStore";

import {
    historyColumnFilter,
    invocationFilterParams,
    invocationSearch,
    invocationsFiltering,
    NAME_MATCH_LIMIT,
    nameSearch,
    RECENT_LIMIT,
    workflowColumnFilter,
} from "./invocationFilters";

const { server, http } = useServerMock();

const workflowQueries = vi.fn();
const historyQueries = vi.fn();
const countRequests = vi.fn();

type Listing = Record<string, Array<Record<string, unknown>>>;

/** Serve each listing keyed by the request's `search` (plus `+hidden` for hidden workflows) */
function mockIndexes(workflows: Listing, histories: Listing) {
    server.use(
        http.get("/api/workflows", ({ request, response }) => {
            const query = Object.fromEntries(new URL(request.url).searchParams);
            workflowQueries(query);
            const search = query.search ?? "";
            const key = query.show_hidden === "true" ? `${search}+hidden` : search;
            const items = workflows[key] ?? [];
            return response.untyped(HttpResponse.json(items, { headers: { total_matches: String(items.length) } }));
        }),
        http.get("/api/histories", ({ request, response }) => {
            const query = Object.fromEntries(new URL(request.url).searchParams);
            historyQueries(query);
            const items = histories[query.search ?? ""] ?? [];
            return response.untyped(HttpResponse.json(items, { headers: { total_matches: String(items.length) } }));
        }),
        http.get("/api/workflows/{workflow_id}/counts", ({ params, response }) => {
            countRequests(params.workflow_id);
            return response(200).json(params.workflow_id === "visible" ? { scheduled: 2 } : { scheduled: 1 });
        }),
    );
}

describe("nameSearch", () => {
    it.each([
        ["rna", "name:rna"],
        ["rna seq", "name:rna name:seq"],
        ["'RNA seq'", "name:'RNA seq'"],
        ["RNA-seq (PE)", "name:RNA-seq name:PE"],
        ["VGP v1.2", "name:VGP name:v1 name:2"],
        ["#1", "name:1"],
        ["++", "name:'++'"],
    ])("turns %j into %j", (value, expected) => {
        expect(nameSearch(value)).toBe(expected);
    });

    it("uses the given key", () => {
        expect(nameSearch("rna seq", "workflow")).toBe("workflow:rna workflow:seq");
        expect(nameSearch("'My data'", "history")).toBe("history:'My data'");
    });
});

describe("invocationFilterParams", () => {
    it.each([
        ["", {}],
        ["state:failed", { state: ["failed"] }],
        ["state:FAILED", { state: ["failed"] }],
        ["status:active", { state: ["new", "requires_materialization", "ready", "scheduled"] }],
        ["status:finished", { state: ["completed"] }],
        ["status:inactive", { state: ["cancelling", "cancelled"] }],
        ["status:INACTIVE", { state: ["cancelling", "cancelled"] }],
        // only the status buttons' own groups, not other keys an object has (`toString` used to throw)
        ["status:toString", {}],
        ["status:bogus", {}],
        ["rna state:completed", { search: "workflow:rna", state: ["completed"] }],
    ])("turns %j into %j", (text, params) => {
        expect(invocationFilterParams(text)).toEqual(params);
    });

    it("uses the status group when a state is also given, as the job list does", () => {
        expect(invocationFilterParams("status:inactive state:failed")).toEqual({ state: ["cancelling", "cancelled"] });
    });
});

describe("invocationsFiltering", () => {
    const invalidKeys = (text: string) => {
        const filters = Object.fromEntries(invocationsFiltering.getFiltersForText(text, true, false));
        return Object.keys(invocationsFiltering.getValidFilters(filters, true).invalidFilters);
    };

    it("flags values the server or the list can't use as invalid filters", () => {
        expect(
            invalidKeys("state:runing status:toString invoked:bogus create_time>yesterday create_time<2026-02-31"),
        ).toEqual(["state", "status", "invoked", "create_time_gt", "create_time_lt"]);
    });

    it("accepts the values it offers", () => {
        expect(invalidKeys("state:FAILED status:active invoked:24h create_time>2026-01-31T12:00")).toEqual([]);
    });
});

describe("invocationFilterParams time range picks", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-11-11T12:00:00.000Z"));
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it.each([
        ["invoked:24h", "2026-11-10T12:00:00.000Z"],
        ["invoked:7d", "2026-11-04T12:00:00.000Z"],
        ["invoked:7D", "2026-11-04T12:00:00.000Z"],
        ["invoked:bogus", undefined],
        ["invoked:toString", undefined],
    ])("starts %j from now", (text, start) => {
        expect(invocationFilterParams(text).date_range_min).toBe(start);
    });

    it.each([
        ["invoked:24h create_time>2026-11-11T08:00:00.000Z", "2026-11-11T08:00:00.000Z"],
        ["invoked:24h create_time<2026-11-11T08:00:00.000Z", undefined],
    ])("lets any typed time replace a pick in %j", (text, start) => {
        expect(invocationFilterParams(text).date_range_min).toBe(start);
    });
});

describe("invocationFilterParams dates", () => {
    // typed dates are the user's own days, as the list shows times, sent as UTC timestamps
    const local = (...parts: [number, number, number, number?, number?, number?, number?]) =>
        new Date(...parts).toISOString();
    const dayStart = local(2026, 0, 31);
    const dayEnd = local(2026, 0, 31, 23, 59, 59, 999);

    it.each([
        ["create_time>2026-01-31", { date_range_min: dayStart }],
        ["create_time<2026-01-31", { date_range_max: dayStart }],
        ["create_time_gt:2026-01-31T12:00", { date_range_min: local(2026, 0, 31, 12) }],
        ["create_time:2026-01-31", { date_range_min: dayStart, date_range_max: dayEnd }],
        [
            "create_time:2026-01-31 create_time>2026-01-31T12:00",
            { date_range_min: local(2026, 0, 31, 12), date_range_max: dayEnd },
        ],
        // a quick pick's cutoff is already UTC
        ["create_time>2026-01-31T12:00:00.000Z", { date_range_min: "2026-01-31T12:00:00.000Z" }],
    ])("turns %j into the user's own times", (text, params) => {
        expect(invocationFilterParams(text)).toMatchObject(params);
    });
});

describe("invocationSearch", () => {
    it.each([
        ["", undefined],
        ["rna", "workflow:rna"],
        ["workflow:rna", "workflow:rna"],
        ["history:'My data'", "history:'My data'"],
        ["workflow:rna history:batch", "workflow:rna history:batch"],
        [
            "workflow_id:f2db41e1fa331b3e workflow_id:a7db2fac67043c7e",
            "workflow_id:f2db41e1fa331b3e workflow_id:a7db2fac67043c7e",
        ],
        ["history_id:1cd8e2f6b131e891", "history_id:1cd8e2f6b131e891"],
        ["workflow_id:f2db41e1fa331b3e workflow:rna", "workflow:rna workflow_id:f2db41e1fa331b3e"],
    ])("turns %j into the search %j", (text, search) => {
        expect(invocationSearch(text)).toBe(search);
    });

    it("keeps a quoted name with a colon in one term", () => {
        expect(invocationSearch("workflow:'Foo bar: baz'")).toBe("workflow:'Foo bar: baz'");
        expect(
            Object.fromEntries(
                invocationsFiltering.getFiltersForText("workflow:'Foo bar: baz' history:x", true, false),
            ),
        ).toEqual({ workflow: "'Foo bar: baz'", history: "x" });
    });
});

describe("column filters", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        useUserStore().currentUser = getFakeRegisteredUser({ username: "me" });
        workflowQueries.mockReset();
        historyQueries.mockReset();
        countRequests.mockReset();
    });

    it("looks up visible, deleted and hidden workflows by name", async () => {
        mockIndexes(
            {
                "name:rna": [{ id: "visible", name: "RNA-seq", owner: "me" }],
                "name:rna is:deleted": [{ id: "deleted", name: "old RNA-seq", owner: "me" }],
                "name:rna+hidden": [
                    { id: "hidden", name: "RNA-seq (hidden)", owner: "me" },
                    { id: "visible", name: "RNA-seq", owner: "me" },
                ],
            },
            {},
        );

        const options = await workflowColumnFilter.search("rna");

        expect(options.map((option) => option.id)).toEqual(["visible", "deleted", "hidden"]);
        expect(workflowQueries).toHaveBeenCalledWith(
            expect.objectContaining({ search: "name:rna", show_published: "true" }),
        );
        expect(workflowQueries).toHaveBeenCalledWith(expect.objectContaining({ search: "name:rna is:deleted" }));
        expect(workflowQueries).toHaveBeenCalledWith(
            expect.objectContaining({ search: "name:rna", show_hidden: "true" }),
        );
    });

    it("keeps the user's own workflows when published ones fill the match limit", async () => {
        const published = Array.from({ length: NAME_MATCH_LIMIT }, (_, index) => ({
            id: `published-${index}`,
            owner: "alice",
        }));
        server.use(
            http.get("/api/workflows", ({ request, response }) => {
                const query = new URL(request.url).searchParams;
                const visible = query.get("search") === "name:rna" && query.get("show_hidden") !== "true";
                const own = [{ id: "own", owner: "me" }];
                const items = !visible ? [] : query.get("show_published") === "true" ? published : own;
                return response.untyped(HttpResponse.json(items, { headers: { total_matches: String(items.length) } }));
            }),
        );

        const options = await workflowColumnFilter.search("rna");

        expect(options.map((option) => option.id)).toContain("own");
    });

    it("looks up active, deleted and purged histories by exact name", async () => {
        mockIndexes(
            {},
            {
                "name:'My data'": [{ id: "active", name: "My data" }],
                "name:'My data' is:purged": [{ id: "purged", name: "My data" }],
            },
        );

        const options = await historyColumnFilter.search("'My data'");

        expect(options.map((option) => option.id)).toEqual(["active", "purged"]);
        expect(historyQueries).toHaveBeenCalledWith(
            expect.objectContaining({ search: "name:'My data'", show_archived: "true", show_own: "true" }),
        );
    });

    it("lists the most recently updated own workflows before anything is typed", async () => {
        mockIndexes({ "": [{ id: "visible", name: "RNA-seq", owner: "me", update_time: "2026-11-01T10:00:00" }] }, {});

        const options = await workflowColumnFilter.search("");

        expect(workflowQueries).toHaveBeenCalledTimes(1);
        expect(workflowQueries).toHaveBeenCalledWith(
            expect.objectContaining({ limit: String(RECENT_LIMIT), sort_by: "update_time", sort_desc: "true" }),
        );
        expect(options.map(({ id, name, updateTime }) => ({ id, name, updateTime }))).toEqual([
            { id: "visible", name: "RNA-seq", updateTime: "2026-11-01T10:00:00" },
        ]);
    });

    it("describes workflows by run count, owner and state", async () => {
        mockIndexes(
            {
                "name:rna": [{ id: "visible", name: "RNA-seq", owner: "me" }],
                "name:rna is:deleted": [{ id: "deleted", name: "RNA-seq", owner: "alice", deleted: true }],
            },
            {},
        );

        const options = await workflowColumnFilter.search("rna");
        options.forEach((option) => option.detail?.());
        await flushPromises();

        expect(options.map((option) => option.detail?.())).toEqual(["2 runs", "by alice · deleted"]);
        expect(countRequests.mock.calls).toEqual([["visible"]]);
    });

    it("describes histories by item count and state", async () => {
        mockIndexes(
            {},
            {
                "name:batch": [{ id: "active", name: "batch 1", count: 3 }],
                "name:batch is:deleted": [{ id: "deleted", name: "batch 2", count: 1, deleted: true }],
            },
        );

        const options = await historyColumnFilter.search("batch");

        expect(options.map((option) => [option.name, option.detail?.()])).toEqual([
            ["batch 1", "3 items"],
            ["batch 2", "1 item · deleted"],
        ]);
    });

    it("marks hidden workflows", async () => {
        mockIndexes({ "name:rna+hidden": [{ id: "hidden", name: "RNA-seq", owner: "alice", hidden: true }] }, {});

        const [option] = await workflowColumnFilter.search("rna");

        expect(option?.detail?.()).toBe("by alice · hidden");
    });

    it("marks a history with its most final state", async () => {
        mockIndexes(
            {},
            {
                "name:batch": [{ id: "archived", name: "batch", count: 1, archived: true }],
                "name:batch is:deleted": [{ id: "deleted", name: "batch", count: 1, deleted: true, archived: true }],
                "name:batch is:purged": [{ id: "purged", name: "batch", count: 1, purged: true, deleted: true }],
            },
        );

        const options = await historyColumnFilter.search("batch");

        expect(options.map((option) => option.detail?.())).toEqual([
            "1 item · archived",
            "1 item · deleted",
            "1 item · purged",
        ]);
    });

    it("lists the most recently updated histories before anything is typed", async () => {
        mockIndexes({}, { "": [{ id: "active", name: "batch", count: 2 }] });

        const options = await historyColumnFilter.search("");

        expect(historyQueries).toHaveBeenCalledTimes(1);
        expect(historyQueries).toHaveBeenCalledWith(
            expect.objectContaining({ limit: String(RECENT_LIMIT), sort_by: "update_time", sort_desc: "true" }),
        );
        expect(options.map((option) => option.id)).toEqual(["active"]);
    });
});
