import axios from "axios";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { type Tool, useToolStore } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";

import { makeCtx } from "../test-utils";
import { PALETTE_SCOPES } from "./scopes";
import { toolsProvider } from "./tools";

vi.mock("axios", () => ({
    default: {
        get: vi.fn(),
    },
}));

vi.mock("@/components/ToolsList/utilities", () => ({
    parseHelpForSummary: vi.fn(() => ""),
}));

const FASTQC = {
    id: "fastqc_id",
    name: "FastQC",
    description: "Read quality reports",
    model_class: "Tool",
    panel_section_name: "FASTQ Quality Control",
};

const BOWTIE = {
    id: "bowtie_id",
    name: "Bowtie2",
    description: "Map reads against a reference genome",
    model_class: "Tool",
    panel_section_name: "Mapping",
};

const ALL_TOOLS = [FASTQC, BOWTIE];

/** A version the bulk list (newest versions only) leaves out */
const OLDER_FASTQC = { ...FASTQC, id: "fastqc_id/0.1" };

const { server, http } = useServerMock();

const TOOLS_SCOPE = PALETTE_SCOPES.find((scope) => scope.key === "t")!;

/** Bulk `/api/tools` returns the toolbox, a `q` search returns matching ids */
function mockToolsApi(searchResult: string[] = [FASTQC.id]) {
    vi.mocked(axios.get).mockImplementation(async (_url, config) => {
        if ((config?.params as { q?: string } | undefined)?.q) {
            return { data: searchResult };
        }
        return { data: ALL_TOOLS };
    });
}

/** Calls carrying a `q` param, i.e. actual backend searches */
function backendSearches() {
    return vi
        .mocked(axios.get)
        .mock.calls.filter(([, config]) => Boolean((config as { params?: Record<string, unknown> })?.params?.q));
}

async function hydrateToolStore() {
    const toolStore = useToolStore();
    await toolStore.fetchTools();
    return toolStore;
}

describe("toolsProvider", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        vi.mocked(axios.get).mockReset();
    });

    it("never searches the backend once a newer search took over", async () => {
        mockToolsApi();
        await hydrateToolStore();
        const controller = new AbortController();
        controller.abort();

        const items = await toolsProvider.search("fastqc", makeCtx(), { signal: controller.signal });

        expect(items).toEqual([]);
        expect(backendSearches()).toHaveLength(0);
    });

    it("searches the backend and maps matches to palette items", async () => {
        mockToolsApi();
        const items = await toolsProvider.search("fastqc", makeCtx());
        const fastqc = items.find((i) => i.id === "tools:fastqc_id");
        expect(fastqc).toBeDefined();
        expect(fastqc?.title).toBe("FastQC");
        expect(fastqc?.subtitle).toContain("Read quality reports");
        expect(fastqc?.to).toBe("/?tool_id=fastqc_id&version=latest");
    });

    it("answers one and two character queries from the store, without a backend search", async () => {
        mockToolsApi();
        await hydrateToolStore();
        vi.mocked(axios.get).mockClear();

        const byName = await toolsProvider.search("bo", makeCtx());
        expect(byName.map((i) => i.id)).toEqual(["tools:bowtie_id"]);

        const byDescription = await toolsProvider.search("ge", makeCtx());
        expect(byDescription.map((i) => i.id)).toEqual(["tools:bowtie_id"]);

        expect(backendSearches()).toEqual([]);
    });

    it("hydrates the store before matching a short query locally", async () => {
        mockToolsApi();
        const items = await toolsProvider.search("fa", makeCtx());
        expect(items.map((i) => i.id)).toEqual(["tools:fastqc_id"]);
        expect(backendSearches()).toEqual([]);
    });

    it("hydrates the toolbox when the store holds only a single tool", async () => {
        mockToolsApi();
        useToolStore().saveToolForId(FASTQC.id, FASTQC as Tool);

        const items = await toolsProvider.search("bowtie", makeCtx(), { localOnly: true });

        expect(items.map((i) => i.id)).toEqual(["tools:bowtie_id"]);
        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(backendSearches()).toEqual([]);
    });

    it("matches a local-only query against the toolbox without a backend search", async () => {
        mockToolsApi();
        await hydrateToolStore();
        vi.mocked(axios.get).mockClear();

        const items = await toolsProvider.search("fastqc", makeCtx(), { localOnly: true });

        expect(items.map((i) => i.id)).toEqual(["tools:fastqc_id"]);
        expect(backendSearches()).toEqual([]);
    });

    it("lists recently used tools for an empty query", async () => {
        mockToolsApi();
        await hydrateToolStore();
        const userStore = useUserStore();
        userStore.recentTools = [FASTQC.id, "not_loaded_tool"];

        const items = toolsProvider.emptyQueryItems?.(makeCtx()) ?? [];
        expect(items.map((i) => i.id)).toEqual(["tools:fastqc_id"]);
    });

    it("loads a recent tool version the bulk list leaves out for the next empty query", async () => {
        mockToolsApi();
        server.use(http.get("/api/tools/entries", ({ response }) => response(200).json([{ ...OLDER_FASTQC }])));
        await hydrateToolStore();
        useUserStore().recentTools = [OLDER_FASTQC.id];

        expect(toolsProvider.emptyQueryItems?.(makeCtx())).toEqual([]);
        await vi.waitFor(() =>
            expect(toolsProvider.emptyQueryItems?.(makeCtx()).map((i) => i.id)).toEqual(["tools:fastqc_id/0.1"]),
        );
    });

    describe("searchScoped", () => {
        beforeEach(() => {
            mockToolsApi();
        });

        it("shows favorite and recent tool versions the bulk list leaves out", async () => {
            const older = { ...BOWTIE, id: "bowtie_id/0.1" };
            server.use(
                http.get("/api/tools/entries", ({ request, response }) => {
                    const toolIds = new URL(request.url).searchParams.getAll("tool_ids");
                    return response(200).json(
                        [OLDER_FASTQC, older].filter((tool) => toolIds.includes(tool.id)).map((tool) => ({ ...tool })),
                    );
                }),
            );
            const userStore = useUserStore();
            userStore.currentPreferences = { favorites: { tools: [OLDER_FASTQC.id] } };
            userStore.recentTools = [older.id];

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "", makeCtx())) ?? [];

            expect(sections.map((s) => s.id)).toEqual(["favorites", "recent"]);
            expect(sections[0]?.items.map((i) => i.id)).toEqual(["tools:fastqc_id/0.1"]);
            expect(sections[1]?.items.map((i) => i.id)).toEqual(["tools:bowtie_id/0.1"]);
        });

        it("shows favorites and recent tools only for an empty query", async () => {
            const userStore = useUserStore();
            userStore.currentPreferences = { favorites: { tools: [FASTQC.id] } };
            userStore.recentTools = [BOWTIE.id];

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "", makeCtx())) ?? [];
            expect(sections.map((s) => s.id)).toEqual(["favorites", "recent"]);
            expect(sections[0]?.items.map((i) => i.id)).toEqual(["tools:fastqc_id"]);
            expect(sections[1]?.items.map((i) => i.id)).toEqual(["tools:bowtie_id"]);
            expect(backendSearches()).toEqual([]);
        });

        it("falls back to the toolbox when nothing is favorited or recent", async () => {
            const userStore = useUserStore();
            userStore.currentPreferences = { favorites: { tools: [] } };
            userStore.recentTools = [];

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "", makeCtx())) ?? [];

            expect(sections.map((s) => s.id)).toEqual(["results"]);
            // alphabetical, so the scope is never blank on a fresh account
            expect(sections[0]?.items.map((i) => i.id)).toEqual(["tools:bowtie_id", "tools:fastqc_id"]);
            expect(backendSearches()).toEqual([]);
        });

        it("keeps a favorite out of the recent section", async () => {
            const userStore = useUserStore();
            userStore.currentPreferences = { favorites: { tools: [FASTQC.id] } };
            userStore.recentTools = [FASTQC.id];

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "", makeCtx())) ?? [];
            expect(sections.map((s) => s.id)).toEqual(["favorites"]);
        });

        it("filters the top sections by the query and appends the remaining results", async () => {
            const userStore = useUserStore();
            userStore.currentPreferences = { favorites: { tools: [FASTQC.id] } };
            userStore.recentTools = [BOWTIE.id];
            mockToolsApi([FASTQC.id, BOWTIE.id]);

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "quality", makeCtx())) ?? [];
            // "quality" matches the favorite but not the recent tool
            expect(sections.map((s) => s.id)).toEqual(["favorites", "results"]);
            expect(sections[0]?.items.map((i) => i.id)).toEqual(["tools:fastqc_id"]);
            // the favorite is not repeated in the results section
            expect(sections[1]?.items.map((i) => i.id)).toEqual(["tools:bowtie_id"]);
        });

        it("matches short queries locally in the results section too", async () => {
            const userStore = useUserStore();
            userStore.recentTools = [];

            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "bo", makeCtx())) ?? [];
            expect(sections.map((s) => s.id)).toEqual(["results"]);
            expect(sections[0]?.items.map((i) => i.id)).toEqual(["tools:bowtie_id"]);
            expect(backendSearches()).toEqual([]);
        });

        it("returns no sections when nothing matches", async () => {
            const sections = (await toolsProvider.searchScoped?.(TOOLS_SCOPE, "zz", makeCtx())) ?? [];
            expect(sections).toEqual([]);
        });
    });
});

describe("prototype-colliding queries", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        vi.mocked(axios.get).mockReset();
    });

    it("fetches and returns results for a query that collides with Object.prototype", async () => {
        mockToolsApi([]);
        const items = await toolsProvider.search("constructor", makeCtx());
        expect(items).toEqual([]);
        // the prototype's `constructor` must not pass as a cached search result
        expect(backendSearches().length).toBe(1);
    });
});
