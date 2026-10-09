import { getFakeTool } from "@tests/test-data/tools";
import axios from "axios";
import { http as rawHttp } from "msw";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import { type Tool, useToolStore } from "./toolStore";

vi.mock("axios", () => ({
    default: {
        get: vi.fn(),
    },
}));

vi.mock("@/components/ToolsList/utilities", () => ({
    parseHelpForSummary: vi.fn(() => ""),
}));

const { server, http } = useServerMock();

const FASTQC = getFakeTool({ id: "fastqc", name: "FastQC" });
/** A version the bulk tool list leaves out, because it only has the latest one */
const OLDER_FASTQC = getFakeTool({ id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" });

/** Serve `tools` from the tool entries endpoint, recording the ids each request asks for */
function mockToolEntries(tools: Tool[]) {
    const requestedToolIds: string[][] = [];
    server.use(
        http.get("/api/tools/entries", ({ request, response }) => {
            const toolIds = new URL(request.url).searchParams.getAll("tool_ids");
            requestedToolIds.push(toolIds);
            return response(200).json(tools.filter((tool) => toolIds.includes(tool.id)).map((tool) => ({ ...tool })));
        }),
    );
    return requestedToolIds;
}

describe("toolStore", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        vi.mocked(axios.get).mockReset();
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("retains the tag catalog when fetched before tools and attaches tags when tools arrive", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        const store = useToolStore();

        await store.fetchToolTagsMapping();
        expect(store.toolTagsById).toEqual({ fastqc: ["Quality Control"] });

        store.saveAllTools([FASTQC]);
        expect(store.toolsById.fastqc?.tool_tags).toEqual(["Quality Control"]);
    });

    it("removes deleted categories from decorated tools and tag names on refresh", async () => {
        vi.mocked(axios.get)
            .mockResolvedValueOnce({ data: { fastqc: ["Old category"] } })
            .mockResolvedValueOnce({ data: {} });
        const store = useToolStore();
        store.saveAllTools([FASTQC]);
        await store.fetchToolTagsMapping();
        expect(store.toolTagNames).toEqual(["Old category"]);

        await store.fetchToolTagsMapping(true);

        expect(store.toolTagsById).toEqual({});
        expect(store.toolsById.fastqc?.tool_tags).toEqual([]);
        expect(store.getToolForId("fastqc")?.tool_tags).toEqual([]);
        expect(store.toolTagNames).toEqual([]);
    });

    it("shares pending mapping requests and preserves the catalog when tools load later", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        const store = useToolStore();

        await Promise.all([store.fetchToolTagsMapping(), store.fetchToolTagsMapping()]);
        expect(axios.get).toHaveBeenCalledTimes(1);

        store.saveAllTools([FASTQC]);
        store.saveToolForId("fastqc", { ...FASTQC, name: "Updated FastQC" });
        await store.fetchToolTagsMapping();

        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(store.toolTagsLoaded).toBe(true);
        expect(store.toolsById.fastqc?.tool_tags).toEqual(["Quality Control"]);
        expect(store.toolsById.fastqc?.name).toBe("Updated FastQC");
    });

    it("keeps decorated tools stable when an unrelated tool is saved", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        const store = useToolStore();
        store.saveAllTools([FASTQC, getFakeTool({ id: "cat1", name: "Concatenate" })]);
        await store.fetchToolTagsMapping();
        const { fastqc, cat1 } = store.toolsById;

        store.saveToolForId("cat1", getFakeTool({ id: "cat1", name: "Concatenate datasets" }));

        expect(store.toolsById.fastqc).toBe(fastqc);
        expect(store.toolsById.cat1).not.toBe(cat1);
        expect(store.toolsById.cat1?.name).toBe("Concatenate datasets");
        expect(store.toolsById.cat1?.tool_tags).toEqual([]);
    });

    it("caches tool help format from the build response", async () => {
        vi.mocked(axios.get).mockResolvedValue({
            data: {
                help: "**Important** tool help",
                help_format: "markdown",
            },
        });
        const store = useToolStore();

        await store.fetchHelpForId("test-tool");

        expect(store.helpDataCached["test-tool"]).toMatchObject({
            help: "**Important** tool help",
            helpFormat: "markdown",
        });
    });

    it("settles a failed help request and retries it later", async () => {
        const error = new Error("request failed");
        const logError = vi.spyOn(console, "error").mockImplementation(() => {});
        vi.mocked(axios.get)
            .mockRejectedValueOnce(error)
            .mockResolvedValueOnce({ data: { help: "Recovered help", help_format: "markdown" } });
        const store = useToolStore();

        await store.fetchHelpForId("test-tool");
        expect(store.helpDataCached["test-tool"]).toEqual({ help: "", failed: true });
        expect(logError).toHaveBeenCalledExactlyOnceWith("Error fetching help:", error);

        await store.fetchHelpForId("test-tool");
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(store.helpDataCached["test-tool"]).toMatchObject({ help: "Recovered help", helpFormat: "markdown" });
    });

    it("does not resolve an uncached query through the prototype chain", () => {
        const store = useToolStore();
        store.saveToolForId("fastqc", FASTQC);

        expect(store.getToolsById("constructor")).toEqual({});
    });

    it("fetches the full tool list once even when a single tool was loaded first", async () => {
        const igv = getFakeTool({ id: "igv", name: "IGV", model_class: "InteractiveTool" });
        vi.mocked(axios.get)
            .mockResolvedValueOnce({ data: FASTQC })
            .mockResolvedValueOnce({ data: [FASTQC, igv] });
        const store = useToolStore();

        await store.fetchToolForId("fastqc");
        await store.fetchTools();
        await store.fetchTools();

        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(axios.get).toHaveBeenLastCalledWith(expect.stringContaining("api/tools"), {
            params: { in_panel: false, latest_only: true },
        });
        expect(Object.keys(store.toolsById)).toEqual(["fastqc", "igv"]);
        expect(store.getInteractiveTools()).toEqual([igv]);
    });

    it("does not request missing tool versions before the bulk list arrives", async () => {
        const requestedToolIds = mockToolEntries([OLDER_FASTQC]);

        // Until then every id would look missing.
        await useToolStore().fetchMissingTools([OLDER_FASTQC.id]);

        expect(requestedToolIds).toEqual([]);
    });

    it("loads tool versions the bulk list leaves out in one request, once each", async () => {
        const latest = getFakeTool({ id: "toolshed/repos/owner/fastqc/fastqc/0.2", name: "FastQC" });
        const requestedToolIds = mockToolEntries([OLDER_FASTQC]);
        vi.mocked(axios.get).mockResolvedValueOnce({ data: [latest] });
        const store = useToolStore();
        await store.fetchTools();

        await store.fetchMissingTools([latest.id, OLDER_FASTQC.id, "uninstalled"]);
        await store.fetchMissingTools([OLDER_FASTQC.id, "uninstalled"]);

        expect(requestedToolIds).toEqual([[OLDER_FASTQC.id, "uninstalled"]]);
        expect(store.getToolForId(OLDER_FASTQC.id)).toEqual(OLDER_FASTQC);
        expect(store.getToolForId(latest.id)).toEqual(latest);
    });

    it("requests tool versions again after a network failure", async () => {
        let requests = 0;
        server.use(
            rawHttp.get("/api/tools/entries", () => {
                requests += 1;
                return requests === 1 ? HttpResponse.error() : HttpResponse.json([OLDER_FASTQC]);
            }),
        );
        const store = useToolStore();
        store.saveAllTools([]);

        await store.fetchMissingTools([OLDER_FASTQC.id]);
        expect(store.getToolForId(OLDER_FASTQC.id)).toBeUndefined();

        await store.fetchMissingTools([OLDER_FASTQC.id]);
        expect(requests).toBe(2);
        expect(store.getToolForId(OLDER_FASTQC.id)).toEqual(OLDER_FASTQC);
    });

    it("loads the names of tool versions the bulk list leaves out in one request", async () => {
        const bwa = getFakeTool({ id: "toolshed/repos/owner/bwa/bwa/0.1", name: "BWA" });
        const requestedToolIds = mockToolEntries([OLDER_FASTQC, bwa]);
        const store = useToolStore();
        store.saveAllTools([]);

        expect(store.getToolNameById(OLDER_FASTQC.id)).toBe("...");
        expect(store.getToolNameById(bwa.id, "Job Details")).toBe("Job Details");
        expect(store.getToolNameById(OLDER_FASTQC.id)).toBe("...");

        await vi.waitFor(() => expect(store.getToolNameById(bwa.id)).toBe("BWA"));
        expect(store.getToolNameById(OLDER_FASTQC.id)).toBe("FastQC");
        expect(requestedToolIds).toEqual([[OLDER_FASTQC.id, bwa.id]]);
    });

    it("loads a tool version the bulk list leaves out when it is looked up", async () => {
        mockToolEntries([OLDER_FASTQC]);
        const store = useToolStore();
        store.saveAllTools([]);

        expect(store.getToolForId(OLDER_FASTQC.id)).toBeUndefined();

        await vi.waitFor(() => expect(store.getToolForId(OLDER_FASTQC.id)).toEqual(OLDER_FASTQC));
    });

    it("waits for a request another caller started for the same tool version", async () => {
        const requestedToolIds = mockToolEntries([OLDER_FASTQC]);
        const store = useToolStore();
        store.saveAllTools([]);
        const pending = store.fetchMissingTools([OLDER_FASTQC.id]);

        await store.fetchMissingTools([OLDER_FASTQC.id]);

        expect(store.getToolForId(OLDER_FASTQC.id)).toEqual(OLDER_FASTQC);
        expect(requestedToolIds).toHaveLength(1);
        await pending;
    });

    it("shares one bulk tool request between concurrent callers", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: [FASTQC] });
        const store = useToolStore();

        await Promise.all([store.fetchTools(), store.fetchTools()]);

        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(store.getToolForId("fastqc")).toEqual(FASTQC);
        expect(store.loading).toBe(false);
    });

    it("rejects every concurrent caller and retries after a failed bulk load", async () => {
        vi.mocked(axios.get)
            .mockRejectedValueOnce(new Error("Toolbox unavailable"))
            .mockResolvedValueOnce({ data: [FASTQC] });
        const store = useToolStore();

        const results = await Promise.allSettled([store.fetchTools(), store.fetchTools()]);
        expect(results.map((result) => result.status)).toEqual(["rejected", "rejected"]);
        expect(axios.get).toHaveBeenCalledTimes(1);

        await store.fetchTools();
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(store.getToolForId("fastqc")).toEqual(FASTQC);
    });

    it("keeps a single tool missing from the bulk list after the bulk load", async () => {
        const converter = getFakeTool({
            id: "CONVERTER_bam_to_bigwig_0",
            name: "Convert BAM to BigWig",
            hidden: true,
        });
        vi.mocked(axios.get)
            .mockResolvedValueOnce({ data: converter })
            .mockResolvedValueOnce({ data: [FASTQC] });
        const store = useToolStore();

        await store.fetchToolForId(converter.id);
        await store.fetchTools();

        expect(store.getToolForId(converter.id)).toEqual(converter);
        expect(store.getToolForId("fastqc")).toEqual(FASTQC);
    });
});
