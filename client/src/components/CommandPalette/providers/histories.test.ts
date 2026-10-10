import { deferred } from "@tests/vitest/deferred";
import { nth } from "@tests/vitest/helpers";
import flushPromises from "flush-promises";
import { createPinia, disposePinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import type { HistorySummary } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { SharedHistory } from "@/api/histories";
import type { RecentPaletteItem } from "@/composables/useRecentPaletteItems";
import { sseMockFactory } from "@/stores/_testing/sseStoreSupport";
import { useHistoryStore } from "@/stores/historyStore";
import { ensureDefined } from "@/utils/assertions";

import { makeCtx, renderedSections, signIn } from "../test-utils";
import { PaletteFetchError } from "./errors";
import { historiesProvider } from "./histories";
import { resetListRefreshTracking } from "./refresh";
import type { ScopeDefinition } from "./scopes";

const sseState = vi.hoisted(() => ({
    onEvent: null as ((event: MessageEvent) => void) | null,
    connect: vi.fn(),
    disconnect: vi.fn(),
}));

vi.mock("@/composables/useNotificationSSE", () => sseMockFactory(sseState));

vi.mock("@/watch/watchHistory", () => ({
    ACTIVE_POLLING_INTERVAL: 3000,
    INACTIVE_POLLING_INTERVAL: 60_000,
    watchHistory: vi.fn().mockResolvedValue(undefined),
    refreshHistoryFromPush: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({ name: "fake-galaxy" }),
}));

const { getSharedHistories, getPublishedHistories, getArchivedHistories } = vi.hoisted(() => ({
    getSharedHistories: vi.fn(),
    getPublishedHistories: vi.fn(),
    getArchivedHistories: vi.fn(),
}));

vi.mock("@/api/histories", () => ({
    getSharedHistories,
    getPublishedHistories,
    getArchivedHistories,
}));

const { getHistoryList, setCurrentHistoryOnServer } = vi.hoisted(() => ({
    getHistoryList: vi.fn(),
    setCurrentHistoryOnServer: vi.fn(),
}));

vi.mock("@/stores/services/history.services", () => ({
    createAndSelectNewHistory: vi.fn(),
    getCurrentHistoryFromServer: vi.fn(),
    getHistoryByIdFromServer: vi.fn(),
    getHistoryList,
    secureHistoryOnServer: vi.fn(),
    setCurrentHistoryOnServer,
    updateHistoryFields: vi.fn(),
}));

const { server, http } = useServerMock();

let recent: RecentPaletteItem[] = [];

vi.mock("@/composables/useRecentPaletteItems", () => ({
    useRecentPaletteItems: () => ({
        recentItems: (type: string) => (type === "history" ? recent : []),
        addRecentItem: vi.fn(),
        clearRecentItems: vi.fn(),
    }),
}));

const OWN_SCOPE: ScopeDefinition = { key: "h", label: "My histories", providerId: "histories" };
const SHARED_SCOPE: ScopeDefinition = {
    key: "hs",
    label: "Shared histories",
    providerId: "histories",
    variant: "shared",
};
const PUBLISHED_SCOPE: ScopeDefinition = {
    key: "hp",
    label: "Public histories",
    providerId: "histories",
    variant: "published",
};
const ARCHIVED_SCOPE: ScopeDefinition = {
    key: "ha",
    label: "Archived histories",
    providerId: "histories",
    variant: "archived",
};

type HistoryFields = Partial<Pick<HistorySummary, "annotation" | "archived" | "count">> &
    Partial<Pick<SharedHistory, "owner" | "username">>;

type SuppliedHistory = Pick<
    HistorySummary,
    "id" | "name" | "model_class" | "update_time" | "annotation" | "count" | "tags" | "archived"
> &
    HistoryFields;

function history(
    id: string,
    name: string,
    updateTime = "2026-08-30T10:00:00",
    extra: HistoryFields = {},
): SuppliedHistory {
    return {
        id,
        name,
        model_class: "History",
        update_time: updateTime,
        annotation: null,
        count: 3,
        tags: [],
        archived: false,
        ...extra,
    };
}

/** Own histories, as `view=summary` serializes them: no `username` field */
const RNA = history("h1", "RNA-seq analysis", "2026-08-30T10:00:00");
const VARIANTS = history("h2", "Variant calling", "2026-08-31T10:00:00", { annotation: "exome trio" });
const REMOTE_ONLY = history("h3", "Zebrafish screen", "2026-08-29T10:00:00");

/** Listed histories always carry the owner's username */
const SHARED = history("h4", "Shared alignment", "2026-08-28T10:00:00", {
    username: "colleague",
    owner: "colleague",
});
const PUBLISHED = history("h5", "Public metagenomics", "2026-08-27T10:00:00", {
    username: "stranger",
    owner: "stranger",
});
const ARCHIVED = history("h6", "Archived assembly", "2026-08-26T10:00:00", { archived: true });

function matching(entries: ReturnType<typeof history>[], search: string) {
    const query = search.trim().toLowerCase();
    return query ? entries.filter((entry) => entry.name.toLowerCase().includes(query)) : entries;
}

function mockHistoriesApi() {
    // `getHistoryList(offset, limit, queryString)` — the palette only ever sends
    // the `name-contains` query string built from the typed text.
    getHistoryList.mockImplementation(async (_offset: number, _limit: number | null, queryString = "") => {
        const search = decodeURIComponent(queryString.split("qv=")[1] ?? "");
        return search ? matching([RNA, VARIANTS, REMOTE_ONLY], search) : [RNA, VARIANTS];
    });
    getSharedHistories.mockImplementation(async ({ search = "" }: { search?: string } = {}) => ({
        data: matching([SHARED], search),
        total: 1,
    }));
    getPublishedHistories.mockImplementation(async ({ search = "" }: { search?: string } = {}) => ({
        data: matching([PUBLISHED], search),
        total: 1,
    }));
    getArchivedHistories.mockImplementation(async ({ search = "" }: { search?: string } = {}) => ({
        data: matching([ARCHIVED], search),
        total: 1,
    }));
}

async function scopedSections(scope: ScopeDefinition, query = "") {
    return renderedSections(await ensureDefined(historiesProvider.searchScoped)(scope, query, makeCtx()));
}

describe("historiesProvider", () => {
    beforeEach(() => {
        const pinia = createPinia();
        setActivePinia(pinia);
        onTestFinished(async () => {
            // Settle background list refreshes before stopping the stores that own them.
            await flushPromises();
            disposePinia(pinia);
            setActivePinia(undefined);
            resetListRefreshTracking();
            sseState.onEvent = null;
            recent = [];
            vi.resetAllMocks();
        });
        recent = [];
        vi.clearAllMocks();
        resetListRefreshTracking();
        mockHistoriesApi();
        signIn();
    });

    it.each(["", "zebrafish"])("preserves pagination while hydrating and searching for '%s'", async (query) => {
        const store = useHistoryStore();
        store.historiesOffset = 30;
        store.totalHistoryCount = 100;
        const pending = deferred<void>();
        onTestFinished(async () => {
            pending.resolve();
            await flushPromises();
        });
        getHistoryList.mockImplementationOnce(async () => {
            await pending.promise;
            return [RNA, VARIANTS];
        });
        const searching = scopedSections(OWN_SCOPE, query);
        await flushPromises();
        const duringFetch = { offset: store.historiesOffset, loading: store.historiesLoading };
        pending.resolve();
        const sections = await searching;

        expect(duringFetch).toEqual({ offset: 30, loading: false });
        expect(store.historiesOffset).toBe(30);
        expect(store.historiesLoading).toBe(false);
        expect(sections.flatMap((section) => section.items).length).toBeGreaterThan(0);
        expect(getHistoryList).toHaveBeenCalledTimes(query ? 2 : 1);
    });

    it("shows recent and latest sections for an empty `h:` query", async () => {
        recent = [{ type: "history", id: "h1", name: "RNA-seq analysis", to: "/histories/view?id=h1" }];
        // the recent row resolves against the store, so it must be hydrated first
        await useHistoryStore().loadHistories(false);

        const sections = await scopedSections(OWN_SCOPE);

        expect(sections.map((s) => s.title)).toEqual(["Recent", "Latest"]);
        expect(nth(sections, 0).items.map((i) => i.title)).toEqual(["RNA-seq analysis"]);
        // latest first, so the newer "Variant calling" leads
        expect(nth(sections, 1).items.map((i) => i.title)).toEqual(["Variant calling", "RNA-seq analysis"]);
    });

    it("hydrates the own histories even when the current history is cached", async () => {
        // a boot that loaded no listing leaves the current history cached alone
        // This partial summary omits deleted, published, purged and URL metadata.
        useHistoryStore().setHistory(RNA as HistorySummary);
        const pending = deferred<void>();
        onTestFinished(async () => {
            pending.resolve();
            await flushPromises();
        });
        getHistoryList.mockImplementationOnce(async () => {
            await pending.promise;
            return [RNA, VARIANTS];
        });

        const searching = scopedSections(OWN_SCOPE);
        await flushPromises();
        pending.resolve();
        const sections = await searching;

        expect(getHistoryList).toHaveBeenCalledTimes(1);
        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Variant calling", "RNA-seq analysis"]);
    });

    it("does not take a partial boot page for the own listing, so `h:` finds an older history", async () => {
        server.use(http.get("/api/histories/count", ({ response }) => response(200).json(13)));
        const newest = ["12", "01", "09", "08", "07", "06", "05", "04", "11", "10"].map((n) =>
            history(`h${n}`, `Alpha history ${n}`, `2026-08-${n}T10:00:00`),
        );
        const older = [history("h02", "Alpha history 02", "2026-07-02T10:00:00")];
        const pending = deferred<void>();
        onTestFinished(async () => {
            pending.resolve();
            await flushPromises();
        });
        getHistoryList.mockImplementation(async (_offset: number, limit: number | null, queryString = "") => {
            if (queryString) {
                return matching([...newest, ...older], decodeURIComponent(queryString.split("qv=")[1] ?? ""));
            }
            if (limit === 10) {
                return newest;
            }
            await pending.promise;
            return [...newest, ...older];
        });
        // boot pages the own histories through the scroll list
        await useHistoryStore().loadHistories(true);

        const searching = scopedSections(OWN_SCOPE, "history 02");
        await flushPromises();
        pending.resolve();
        const titles = (await searching).flatMap((section) => section.items.map((item) => item.title));

        expect(titles).toContain("Alpha history 02");
    });

    it("opens the history view on enter and offers set-as-current for own histories", async () => {
        const item = nth(nth(await scopedSections(OWN_SCOPE), -1).items, 0);

        expect(item.to).toBe("/histories/view?id=h2");
        expect(item.secondaryAction?.label).toBe("Set as current");
        // the annotation wins over the bare item count
        expect(item.subtitle).toContain("exome trio");
        expect(item.subtitle).toContain("updated");
        expect(item.subtitle).not.toContain("by ");
    });

    it("falls back to the item count when a history has no annotation", async () => {
        const sections = await scopedSections(OWN_SCOPE, "rna");

        expect(nth(nth(sections, -1).items, 0).subtitle).toContain("3 items");
    });

    it("switches the current history through the store on shift+enter", async () => {
        setCurrentHistoryOnServer.mockResolvedValue({ id: "h2", name: "Variant calling", model_class: "History" });
        const item = nth(nth(await scopedSections(OWN_SCOPE), -1).items, 0);

        await ensureDefined(ensureDefined(item.secondaryAction).run)(makeCtx());

        expect(setCurrentHistoryOnServer).toHaveBeenCalledWith("h2");
    });

    it("marks the current history and drops its set-as-current action", async () => {
        const historyStore = useHistoryStore();
        await historyStore.loadHistories(false);
        historyStore.setCurrentHistoryId("h2");

        const item = nth(nth(await scopedSections(OWN_SCOPE), -1).items, 0);

        expect(item.subtitle).toContain("(current)");
        expect(item.secondaryAction).toBeUndefined();
    });

    it("names the owner and hides set-as-current for histories of other users", async () => {
        const sections = await scopedSections(PUBLISHED_SCOPE);
        const item = nth(nth(sections, -1).items, 0);

        expect(sections.map((s) => s.title)).toEqual(["Latest"]);
        expect(item.title).toBe("Public metagenomics");
        expect(item.subtitle).toContain("by stranger");
        expect(item.secondaryAction).toBeUndefined();
    });

    it("keeps set-as-current for a listed history the current user owns", async () => {
        signIn("colleague");

        const item = nth(nth(await scopedSections(SHARED_SCOPE), -1).items, 0);

        expect(item.secondaryAction?.label).toBe("Set as current");
        expect(item.subtitle).not.toContain("by colleague");
    });

    it("reads the shared listing for the `hs:` scope", async () => {
        const sections = await scopedSections(SHARED_SCOPE, "alignment");

        expect(sections.map((s) => s.title)).toEqual(["Shared histories"]);
        expect(nth(sections, 0).items.map((i) => i.title)).toEqual(["Shared alignment"]);
        expect(getSharedHistories).toHaveBeenCalled();
        expect(getPublishedHistories).not.toHaveBeenCalled();
    });

    it("reads the archived listing for `ha:`, which is owned by definition", async () => {
        const sections = await scopedSections(ARCHIVED_SCOPE);
        const item = nth(nth(sections, -1).items, 0);

        expect(sections.map((s) => s.title)).toEqual(["Latest"]);
        expect(getArchivedHistories).toHaveBeenCalled();
        expect(item.title).toBe("Archived assembly");
        expect(item.secondaryAction?.label).toBe("Set as current");
    });

    it("hides set-as-current for a foreign listing entry that happens to be cached", async () => {
        // no `username` on the entry, but the user opened it before, so it sits
        // in `storedHistories` alongside their own histories
        const foreign = history("h7", "Public assembly", "2026-08-25T10:00:00");
        getPublishedHistories.mockResolvedValue({ data: [foreign], total: 1 });
        // Preserve the ownerless partial summary, including its omitted metadata.
        useHistoryStore().setHistory(foreign as HistorySummary);

        const item = nth(nth(await scopedSections(PUBLISHED_SCOPE), -1).items, 0);

        expect(item.title).toBe("Public assembly");
        expect(item.secondaryAction).toBeUndefined();
    });

    it("waits for the own-history fetch a keystroke arrives during", async () => {
        // both calls start while nothing is cached: the second must await the
        // first request instead of rendering the still empty cache
        const [, searched] = await Promise.all([scopedSections(OWN_SCOPE), scopedSections(OWN_SCOPE, "variant")]);

        expect(nth(searched, -1).items.map((i) => i.title)).toEqual(["Variant calling"]);
        expect(getHistoryList).toHaveBeenCalledTimes(1);
    });

    it("waits for the listing fetch a keystroke arrives during", async () => {
        const [, searched] = await Promise.all([
            scopedSections(SHARED_SCOPE),
            scopedSections(SHARED_SCOPE, "alignment"),
        ]);

        expect(nth(searched, -1).items.map((i) => i.title)).toEqual(["Shared alignment"]);
        expect(getSharedHistories).toHaveBeenCalledTimes(1);
    });

    it("refreshes a hydrated list in the background once the palette reopens later", async () => {
        await scopedSections(OWN_SCOPE);
        const callsAfterHydration = getHistoryList.mock.calls.length;

        // a later palette session, past the refresh interval
        resetListRefreshTracking();
        const sections = await scopedSections(OWN_SCOPE);

        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Variant calling", "RNA-seq analysis"]);
        expect(getHistoryList.mock.calls.length).toBe(callsAfterHydration + 1);
    });

    it("filters the hydrated cache locally, without another backend request", async () => {
        await scopedSections(OWN_SCOPE);
        const callsAfterHydration = getHistoryList.mock.calls.length;

        const sections = await scopedSections(OWN_SCOPE, "variant");

        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Variant calling"]);
        // "Histories" replaces "Latest" once a query narrows the section
        expect(nth(sections, -1).title).toBe("Histories");
        expect(getHistoryList.mock.calls.length).toBe(callsAfterHydration);
    });

    it("caps the own-history fetch, like every other scope", async () => {
        await scopedSections(OWN_SCOPE);
        // `getHistoryList(offset, limit, queryString)` — an unbounded own list
        // would pull every history the user ever created to render eight rows
        expect(getHistoryList).toHaveBeenCalledWith(0, 25, undefined);

        // the cache is a short page, so a query only reaches the backend once
        // the store knows there is more to fetch
        useHistoryStore().totalHistoryCount = 42;
        await scopedSections(OWN_SCOPE, "zebrafish");

        expect(getHistoryList.mock.calls.every(([, limit]) => limit === 25)).toBe(true);
    });

    it("stays local for a single character", async () => {
        await scopedSections(OWN_SCOPE);
        const callsAfterHydration = getHistoryList.mock.calls.length;

        await scopedSections(OWN_SCOPE, "z");

        expect(getHistoryList.mock.calls.length).toBe(callsAfterHydration);
    });

    it("queries the backend and merges the matches an incomplete cache is missing", async () => {
        const historyStore = useHistoryStore();
        await historyStore.loadHistories(false);
        // the app paginated the own list itself, so the cache is a partial page
        historyStore.totalHistoryCount = 42;

        const sections = await scopedSections(OWN_SCOPE, "zebrafish");

        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Zebrafish screen"]);
        expect(getHistoryList.mock.calls.some(([, , queryString]) => queryString?.includes("zebrafish"))).toBe(true);
    });

    it("hands the cached sections over before the backend search of `h:` starts", async () => {
        const historyStore = useHistoryStore();
        await historyStore.loadHistories(false);
        historyStore.totalHistoryCount = 42;
        const searchedEarly: boolean[] = [];
        const early: string[][] = [];

        const sections = renderedSections(
            await historiesProvider.searchScoped?.(OWN_SCOPE, "rna", makeCtx(), {
                onLocal: (local) => {
                    searchedEarly.push(getHistoryList.mock.calls.some(([, , query]) => query?.includes("rna")));
                    early.push(renderedSections(local).flatMap((section) => section.items.map((i) => i.title)));
                },
                signal: new AbortController().signal,
            }),
        );

        expect(searchedEarly).toEqual([false]);
        expect(early).toEqual([["RNA-seq analysis"]]);
        expect(sections.at(-1)?.items.map((i) => i.title)).toEqual(["RNA-seq analysis"]);
        expect(getHistoryList.mock.calls.some(([, , query]) => query?.includes("rna"))).toBe(true);
    });

    it("queries a listing whose cache is a full page", async () => {
        const page = Array.from({ length: 25 }, (_, index) =>
            history(`filler-${index}`, `Filler ${index}`, "2026-08-01T10:00:00", { username: "colleague" }),
        );
        getSharedHistories.mockImplementation(async ({ search = "" }: { search?: string } = {}) => ({
            data: search ? [SHARED] : page,
            total: 26,
        }));

        const sections = await scopedSections(SHARED_SCOPE, "alignment");

        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Shared alignment"]);
        expect(getSharedHistories.mock.calls.some(([options]) => options?.search === "alignment")).toBe(true);
    });

    it("keeps rendering the cache when a fetch fails", async () => {
        const historyStore = useHistoryStore();
        await historyStore.loadHistories(false);
        historyStore.totalHistoryCount = 42;
        getHistoryList.mockRejectedValue(new Error("boom"));

        const sections = await scopedSections(OWN_SCOPE, "variant");

        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Variant calling"]);
    });

    it("falls back to the remembered name for histories missing from the store", async () => {
        recent = [{ type: "history", id: "h9", name: "Forgotten history" }];

        const item = nth(ensureDefined((await scopedSections(OWN_SCOPE)).find((s) => s.id === "recent")).items, 0);

        expect(item.title).toBe("Forgotten history");
        expect(item.to).toBe("/histories/view?id=h9");
        expect(item.secondaryAction).toBeUndefined();
    });

    it("keeps the palette recents out of the shared, public and archived scopes", async () => {
        // the MRU is one list per entity type, so a private (and unarchived)
        // history opened through `h:` must not leak into the other scopes
        recent = [{ type: "history", id: "h1", name: "RNA-seq analysis" }];

        for (const scope of [SHARED_SCOPE, PUBLISHED_SCOPE, ARCHIVED_SCOPE]) {
            const sections = await scopedSections(scope);
            expect(sections.map((s) => s.id)).not.toContain("recent");
            expect(sections.flatMap((s) => s.items.map((i) => i.title))).not.toContain("RNA-seq analysis");
        }
        // the base scope still offers them
        expect((await scopedSections(OWN_SCOPE)).map((s) => s.id)).toContain("recent");
    });

    it("reports a scope whose very first fetch failed", async () => {
        getHistoryList.mockRejectedValue(new Error("boom"));

        // nothing is cached, so "no results" would be a lie
        await expect(scopedSections(OWN_SCOPE)).rejects.toBeInstanceOf(PaletteFetchError);
    });

    it("keeps the same history addressable in several sections", async () => {
        recent = [{ type: "history", id: "h2", name: "Variant calling" }];

        const sections = await scopedSections(OWN_SCOPE);
        const ids = sections.flatMap((s) => s.items.map((i) => i.id));

        expect(new Set(ids).size).toBe(ids.length);
        expect(ids).toContain("histories:recent:h2");
        expect(ids).toContain("histories:my:h2");
    });

    it("stays out of the unscoped fan-out for short queries", async () => {
        expect(await historiesProvider.search("v", makeCtx())).toEqual([]);
        expect(await historiesProvider.search("v", makeCtx({ isAnonymous: true }))).toEqual([]);
        expect(getHistoryList).not.toHaveBeenCalled();
        expect(getSharedHistories).not.toHaveBeenCalled();
        expect(getPublishedHistories).not.toHaveBeenCalled();
    });

    it("hydrates the own histories once for the fan-out, then filters the cache", async () => {
        // a first-ever root search still finds own rows
        const first = await historiesProvider.search("variant", makeCtx());
        expect(first.map((i) => i.title)).toEqual(["Variant calling"]);
        const callsAfterHydration = getHistoryList.mock.calls.length;

        const items = await historiesProvider.search("variant", makeCtx());

        expect(items.map((i) => i.title)).toEqual(["Variant calling"]);
        // only the unfiltered listing is fetched; searching the own list is the `h:` scope's job
        expect(getHistoryList.mock.calls.length).toBe(callsAfterHydration);
        expect(getHistoryList.mock.calls.every(([, , queryString]) => !queryString)).toBe(true);
    });

    it("merges the shared and public matches into the unscoped fan-out", async () => {
        await useHistoryStore().loadHistories(false);
        const sharedRna = history("h8", "RNA-seq alignment", "2026-08-20T10:00:00", {
            username: "colleague",
            owner: "colleague",
        });
        const publicRna = history("h9", "RNA-seq metagenomics", "2026-08-19T10:00:00", {
            username: "stranger",
            owner: "stranger",
        });
        getSharedHistories.mockResolvedValue({ data: [sharedRna], total: 1 });
        getPublishedHistories.mockResolvedValue({ data: [publicRna], total: 1 });

        const items = await historiesProvider.search("rna", makeCtx());

        expect(items.map((i) => i.title).sort()).toEqual([
            "RNA-seq alignment",
            "RNA-seq analysis",
            "RNA-seq metagenomics",
        ]);
        // one page per listing, which the client then ranks and caps itself
        expect(getSharedHistories).toHaveBeenCalledWith(expect.objectContaining({ search: "rna", limit: 25 }));
        expect(getPublishedHistories).toHaveBeenCalledWith(expect.objectContaining({ search: "rna", limit: 25 }));
    });

    it("keeps the fan-out's listing hits out of the cached listing", async () => {
        await useHistoryStore().loadHistories(false);

        await historiesProvider.search("metagenomics", makeCtx());

        const historyStore = useHistoryStore();
        // the hits answered one query, so the listing itself is still unfetched
        expect(historyStore.hasLoadedHistoryList("published")).toBe(false);
        expect(historyStore.publishedHistories).toEqual([]);

        const sections = await scopedSections(PUBLISHED_SCOPE);

        // …and `hp:` hydrates it with a full, unfiltered page of its own
        expect(getPublishedHistories).toHaveBeenLastCalledWith(expect.objectContaining({ search: "", limit: 25 }));
        expect(nth(sections, -1).items.map((i) => i.title)).toEqual(["Public metagenomics"]);
    });

    it("pages a listing in the fan-out, so a match below the newest rows survives", async () => {
        await useHistoryStore().loadHistories(false);
        // the backend orders by update time and matches loosely, so the rows it
        // answers with first need not match the query at all
        const loose = Array.from({ length: 20 }, (_, index) =>
            history(`loose-${index}`, `Assembly ${index}`, "2026-08-21T10:00:00", {
                username: "stranger",
                owner: "stranger",
            }),
        );
        const publicRna = history("h9", "RNA-seq metagenomics", "2026-08-19T10:00:00", {
            username: "stranger",
            owner: "stranger",
        });
        getSharedHistories.mockResolvedValue({ data: [], total: 0 });
        // the backend honors the requested limit, so asking for a handful of
        // rows only ever sees the newest few
        getPublishedHistories.mockImplementation(async ({ limit }: { limit?: number } = {}) => {
            const data = [...loose, publicRna];
            return { data: data.slice(0, limit), total: data.length };
        });

        const items = await historiesProvider.search("rna", makeCtx());

        expect(items.map((i) => i.title)).toContain("RNA-seq metagenomics");
        // the whole page is asked for, so the ranking has the match to find
        expect(getPublishedHistories).toHaveBeenCalledWith(expect.objectContaining({ search: "rna", limit: 25 }));
        // the section itself stays capped at the handful of rows it renders
        expect(items.filter((i) => i.id.startsWith("histories:published:")).length).toBeLessThanOrEqual(3);
    });

    it("keeps one row per history in the fan-out, preferring the user's own", async () => {
        await useHistoryStore().loadHistories(false);
        // the published listing answers with a history the user owns
        getSharedHistories.mockResolvedValue({ data: [], total: 0 });
        getPublishedHistories.mockResolvedValue({ data: [{ ...VARIANTS, username: "me", owner: "me" }], total: 1 });

        const items = await historiesProvider.search("variant", makeCtx());

        expect(items.map((i) => i.id)).toEqual(["histories:my:h2"]);
        expect(nth(items, 0).secondaryAction?.label).toBe("Set as current");
    });

    it("searches the public listing alone for an anonymous root query", async () => {
        const items = await historiesProvider.search("metagenomics", makeCtx({ isAnonymous: true }));

        expect(items.map((i) => i.title)).toEqual(["Public metagenomics"]);
        expect(getPublishedHistories).toHaveBeenCalledWith(expect.objectContaining({ search: "metagenomics" }));
        expect(getSharedHistories).not.toHaveBeenCalled();
        expect(getHistoryList).not.toHaveBeenCalled();
    });

    it("keeps the cached own rows in the fan-out when a listing search fails", async () => {
        await useHistoryStore().loadHistories(false);
        getSharedHistories.mockRejectedValue(new Error("boom"));
        getPublishedHistories.mockRejectedValue(new Error("boom"));

        const items = await historiesProvider.search("variant", makeCtx());

        expect(items.map((i) => i.title)).toEqual(["Variant calling"]);
    });

    it("lists remembered histories for an empty root query", async () => {
        recent = [{ type: "history", id: "h1", name: "RNA-seq analysis" }];

        expect(ensureDefined(historiesProvider.emptyQueryItems)(makeCtx()).map((i) => i.title)).toEqual([
            "RNA-seq analysis",
        ]);
        expect(ensureDefined(historiesProvider.emptyQueryItems)(makeCtx({ isAnonymous: true }))).toEqual([]);
    });
});
