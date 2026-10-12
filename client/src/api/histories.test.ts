import { getFakeHistorySummary } from "@tests/test-data";
import { describe, expect, it } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import {
    getArchivedHistories,
    getHistories,
    getMyHistories,
    getPublishedHistories,
    getSharedHistories,
    type MyHistory,
} from "./histories";

const { server, http } = useServerMock();

function createMyHistory(id: string, name: string): MyHistory {
    return {
        ...getFakeHistorySummary({ id, name, update_time: "2026-01-02T00:00:00" }),
        username: "test-user",
    };
}

/** Captures the query parameters of the intercepted history index requests. */
function interceptIndex(
    path: "/api/histories" | "/api/histories/archived",
    histories: MyHistory[],
    totalMatches = "0",
) {
    const queries: Record<string, string>[] = [];

    server.use(
        http.get(path, ({ request, response }) => {
            const url = new URL(request.url);
            queries.push(Object.fromEntries(url.searchParams.entries()));
            return response(200).json(histories, { headers: { total_matches: totalMatches } });
        }),
    );

    return queries;
}

describe("getMyHistories", () => {
    it("returns the histories and the total matches header", async () => {
        const expected = [createMyHistory("h1", "First"), createMyHistory("h2", "Second")];
        interceptIndex("/api/histories", expected, "42");

        const result = await getMyHistories();

        expect(result.data).toEqual(expected);
        expect(result.total).toBe(42);
    });

    it("never requests published histories, so a user listing cannot leak public ones", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getMyHistories();

        expect(queries).toEqual([
            expect.objectContaining({
                view: "summary",
                keys: "username",
                limit: "24",
                offset: "0",
                search: "",
                sort_by: "update_time",
                sort_desc: "false",
                show_own: "true",
                show_published: "false",
                show_shared: "false",
                show_archived: "false",
            }),
        ]);
    });

    it("forwards pagination, search and sorting options", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getMyHistories({ limit: 5, offset: 10, search: "rna", sortBy: "name", sortDesc: true });

        expect(queries).toEqual([
            expect.objectContaining({
                limit: "5",
                offset: "10",
                search: "rna",
                sort_by: "name",
                sort_desc: "true",
                show_own: "true",
                show_published: "false",
            }),
        ]);
    });

    it("passes the abort signal to the request, so a superseded search is cancelled", async () => {
        const signals: AbortSignal[] = [];
        server.use(
            http.get("/api/histories", ({ request, response }) => {
                signals.push(request.signal);
                return response(200).json([], { headers: { total_matches: "0" } });
            }),
        );
        const controller = new AbortController();

        await getMyHistories({ signal: controller.signal });
        controller.abort();

        expect(signals).toHaveLength(1);
        expect(signals[0]!.aborted).toBe(true);
    });
});

describe("getSharedHistories", () => {
    it("requests only histories shared with the current user", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getSharedHistories({ search: "shared" });

        expect(queries).toEqual([
            expect.objectContaining({
                keys: "username,owner",
                search: "shared",
                show_own: "false",
                show_published: "false",
                show_shared: "true",
                show_archived: "false",
            }),
        ]);
    });
});

describe("getPublishedHistories", () => {
    it("requests only published histories", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getPublishedHistories();

        expect(queries).toEqual([
            expect.objectContaining({
                keys: "username,owner,published",
                show_own: "false",
                show_published: "true",
                show_shared: "false",
                show_archived: "false",
            }),
        ]);
    });
});

describe("getArchivedHistories", () => {
    it("uses the archived endpoint and forwards the listing options", async () => {
        const expected = [createMyHistory("h3", "Archived")];
        const queries = interceptIndex("/api/histories/archived", expected, "3");

        const result = await getArchivedHistories({ limit: 7, search: "old" });

        expect(result.data).toEqual(expected);
        expect(result.total).toBe(3);
        expect(queries).toEqual([
            expect.objectContaining({
                view: "summary",
                limit: "7",
                offset: "0",
                search: "old",
                sort_by: "update_time",
                sort_desc: "false",
            }),
        ]);
    });
});

describe("getHistories", () => {
    it("defaults to the current user's own, non-archived histories", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getHistories();

        expect(queries).toEqual([
            expect.objectContaining({
                show_own: "true",
                show_published: "false",
                show_shared: "false",
                show_archived: "false",
            }),
        ]);
    });

    it("accepts explicit visibility flags", async () => {
        const queries = interceptIndex("/api/histories", []);

        await getHistories({ showOwn: false, showPublished: true, showShared: true, showArchived: true });

        expect(queries).toEqual([
            expect.objectContaining({
                show_own: "false",
                show_published: "true",
                show_shared: "true",
                show_archived: "true",
            }),
        ]);
    });
});
