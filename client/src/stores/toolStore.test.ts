import axios from "axios";
import { http as rawHttp } from "msw";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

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

describe("toolStore", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
        vi.mocked(axios.get).mockReset();
    });

    it("retains the tag catalog when fetched before tools and attaches tags when tools arrive", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        const store = useToolStore();
        await store.fetchToolTagsMapping();
        expect(store.toolTagsById).toEqual({ fastqc: ["Quality Control"] });
        store.saveAllTools([{ id: "fastqc", name: "FastQC" } as Tool]);
        expect(store.toolsById.fastqc?.tool_tags).toEqual(["Quality Control"]);
    });

    it("removes deleted categories from decorated tools and tag names on refresh", async () => {
        const store = useToolStore();
        store.saveAllTools([{ id: "fastqc", name: "FastQC" } as Tool]);
        vi.mocked(axios.get).mockResolvedValueOnce({ data: { fastqc: ["Old category"] } });
        await store.fetchToolTagsMapping();
        expect(store.toolTagNames).toEqual(["Old category"]);
        vi.mocked(axios.get).mockResolvedValueOnce({ data: {} });
        await store.fetchToolTagsMapping(true);
        expect(store.toolTagsById).toEqual({});
        expect(store.toolsById.fastqc?.tool_tags).toEqual([]);
        expect(store.getToolForId("fastqc")?.tool_tags).toEqual([]);
        expect(store.toolTagNames).toEqual([]);
    });

    it("shares pending mapping requests and preserves the catalog when tools load later", async () => {
        const store = useToolStore();
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        await Promise.all([store.fetchToolTagsMapping(), store.fetchToolTagsMapping()]);
        expect(axios.get).toHaveBeenCalledTimes(1);
        store.saveAllTools([{ id: "fastqc", name: "FastQC" } as Tool]);
        store.saveToolForId("fastqc", { id: "fastqc", name: "Updated FastQC" } as Tool);
        await store.fetchToolTagsMapping();
        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(store.toolTagsLoaded).toBe(true);
        expect(store.toolsById.fastqc?.tool_tags).toEqual(["Quality Control"]);
        expect(store.toolsById.fastqc?.name).toBe("Updated FastQC");
    });

    it("keeps decorated tools stable when an unrelated tool is saved", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { fastqc: ["Quality Control"] } });
        const store = useToolStore();
        store.saveAllTools([{ id: "fastqc", name: "FastQC" } as Tool, { id: "cat1", name: "Concatenate" } as Tool]);
        await store.fetchToolTagsMapping();
        const fastqc = store.toolsById.fastqc;
        const cat1 = store.toolsById.cat1;
        store.saveToolForId("cat1", { id: "cat1", name: "Concatenate datasets" } as Tool);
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
        vi.spyOn(console, "error").mockImplementation(() => {});
        vi.mocked(axios.get)
            .mockRejectedValueOnce(error)
            .mockResolvedValueOnce({ data: { help: "Recovered help", help_format: "markdown" } });
        const store = useToolStore();

        await store.fetchHelpForId("test-tool");
        expect(store.helpDataCached["test-tool"]).toEqual({ help: "", failed: true });

        await store.fetchHelpForId("test-tool");
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(store.helpDataCached["test-tool"]).toMatchObject({ help: "Recovered help" });
    });

    it("shares one in-flight tool request between concurrent callers", async () => {
        vi.mocked(axios.get).mockResolvedValue({ data: { id: "cat1", name: "Concatenate" } });
        const store = useToolStore();

        await Promise.all([store.fetchToolForId("cat1"), store.fetchToolForId("cat1")]);
        await store.fetchToolForId("cat1");

        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(store.getToolForId("cat1")).toMatchObject({ name: "Concatenate" });
    });

    it("rejects every waiting caller on a failed tool request and retries it later", async () => {
        vi.mocked(axios.get)
            .mockRejectedValueOnce(new Error("request failed"))
            .mockResolvedValueOnce({ data: { id: "cat1", name: "Concatenate" } });
        const store = useToolStore();

        const results = await Promise.allSettled([store.fetchToolForId("cat1"), store.fetchToolForId("cat1")]);
        expect(results.map((r) => r.status)).toEqual(["rejected", "rejected"]);

        await store.fetchToolForId("cat1");
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(store.getToolForId("cat1")).toMatchObject({ name: "Concatenate" });
    });

    it("does not resolve an uncached query through the prototype chain", () => {
        const store = useToolStore();
        store.saveToolForId("fastqc", { id: "fastqc", name: "FastQC" } as Tool);

        expect(store.getToolsById("constructor")).toEqual({});
    });

    it("fetches the full tool list once even when a single tool was loaded first", async () => {
        const fastqc = { id: "fastqc", name: "FastQC" } as Tool;
        const igv = { id: "igv", name: "IGV", model_class: "InteractiveTool" } as Tool;
        vi.mocked(axios.get)
            .mockResolvedValueOnce({ data: fastqc })
            .mockResolvedValueOnce({ data: [fastqc, igv] });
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

    it("loads tool versions the bulk list leaves out in one request, once each", async () => {
        const latest = { id: "toolshed/repos/owner/fastqc/fastqc/0.2", name: "FastQC" } as Tool;
        const older = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        const requestedToolIds: string[][] = [];
        server.use(
            http.get("/api/tools/entries", ({ request, response }) => {
                const toolIds = new URL(request.url).searchParams.getAll("tool_ids");
                requestedToolIds.push(toolIds);
                return response(200).json(toolIds.includes(older.id) ? [{ ...older }] : []);
            }),
        );
        const store = useToolStore();

        // Before the bulk list arrives every id would look missing.
        await store.fetchMissingTools([older.id]);
        expect(requestedToolIds).toEqual([]);

        vi.mocked(axios.get).mockResolvedValueOnce({ data: [latest] });
        await store.fetchTools();
        await store.fetchMissingTools([latest.id, older.id, "uninstalled"]);
        await store.fetchMissingTools([older.id, "uninstalled"]);

        expect(requestedToolIds).toEqual([[older.id, "uninstalled"]]);
        expect(store.getToolForId(older.id)).toEqual(older);
        expect(store.getToolForId(latest.id)).toEqual(latest);
    });

    it("requests tool versions again after a network failure", async () => {
        const older = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        let requests = 0;
        server.use(
            rawHttp.get("/api/tools/entries", () => {
                requests += 1;
                return requests === 1 ? HttpResponse.error() : HttpResponse.json([older]);
            }),
        );
        const store = useToolStore();
        store.saveAllTools([]);

        await store.fetchMissingTools([older.id]);
        expect(store.getToolForId(older.id)).toBeUndefined();

        await store.fetchMissingTools([older.id]);
        expect(requests).toBe(2);
        expect(store.getToolForId(older.id)).toEqual(older);
    });

    it("loads the names of tool versions the bulk list leaves out in one request", async () => {
        const fastqc = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        const bwa = { id: "toolshed/repos/owner/bwa/bwa/0.1", name: "BWA" } as Tool;
        const requestedToolIds: string[][] = [];
        server.use(
            http.get("/api/tools/entries", ({ request, response }) => {
                const toolIds = new URL(request.url).searchParams.getAll("tool_ids");
                requestedToolIds.push(toolIds);
                return response(200).json(
                    [fastqc, bwa].filter((tool) => toolIds.includes(tool.id)).map((tool) => ({ ...tool })),
                );
            }),
        );
        const store = useToolStore();
        store.saveAllTools([]);

        expect(store.getToolNameById(fastqc.id)).toBe("...");
        expect(store.getToolNameById(bwa.id, "Job Details")).toBe("Job Details");
        expect(store.getToolNameById(fastqc.id)).toBe("...");

        await vi.waitFor(() => expect(store.getToolNameById(bwa.id)).toBe("BWA"));
        expect(store.getToolNameById(fastqc.id)).toBe("FastQC");
        expect(requestedToolIds).toEqual([[fastqc.id, bwa.id]]);
    });

    it("loads a tool version the bulk list leaves out when it is looked up", async () => {
        const older = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        server.use(http.get("/api/tools/entries", ({ response }) => response(200).json([{ ...older }])));
        const store = useToolStore();
        store.saveAllTools([]);

        expect(store.getToolForId(older.id)).toBeUndefined();

        await vi.waitFor(() => expect(store.getToolForId(older.id)).toEqual(older));
    });

    it("waits for a request another caller started for the same tool version", async () => {
        const older = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        let requests = 0;
        server.use(
            http.get("/api/tools/entries", ({ response }) => {
                requests += 1;
                return response(200).json([{ ...older }]);
            }),
        );
        const store = useToolStore();
        store.saveAllTools([]);
        const pending = store.fetchMissingTools([older.id]);

        await store.fetchMissingTools([older.id]);

        expect(store.getToolForId(older.id)).toEqual(older);
        expect(requests).toBe(1);
        await pending;
    });

    it("shares one bulk tool request between concurrent callers", async () => {
        const fastqc = { id: "fastqc", name: "FastQC" } as Tool;
        vi.mocked(axios.get).mockResolvedValue({ data: [fastqc] });
        const store = useToolStore();

        await Promise.all([store.fetchTools(), store.fetchTools()]);

        expect(axios.get).toHaveBeenCalledTimes(1);
        expect(store.getToolForId("fastqc")).toEqual(fastqc);
        expect(store.loading).toBe(false);
    });

    it("rejects every concurrent caller and retries after a failed bulk load", async () => {
        const fastqc = { id: "fastqc", name: "FastQC" } as Tool;
        vi.mocked(axios.get)
            .mockRejectedValueOnce(new Error("Toolbox unavailable"))
            .mockResolvedValueOnce({ data: [fastqc] });
        const store = useToolStore();

        const results = await Promise.allSettled([store.fetchTools(), store.fetchTools()]);
        expect(results.map((result) => result.status)).toEqual(["rejected", "rejected"]);
        expect(axios.get).toHaveBeenCalledTimes(1);

        await store.fetchTools();
        expect(axios.get).toHaveBeenCalledTimes(2);
        expect(store.getToolForId("fastqc")).toEqual(fastqc);
    });

    it("keeps a single tool missing from the bulk list after the bulk load", async () => {
        const converter = { id: "CONVERTER_bam_to_bigwig_0", name: "Convert BAM to BigWig", hidden: true } as Tool;
        const fastqc = { id: "fastqc", name: "FastQC" } as Tool;
        vi.mocked(axios.get)
            .mockResolvedValueOnce({ data: converter })
            .mockResolvedValueOnce({ data: [fastqc] });
        const store = useToolStore();

        await store.fetchToolForId(converter.id);
        await store.fetchTools();

        expect(store.getToolForId(converter.id)).toEqual(converter);
        expect(store.getToolForId("fastqc")).toEqual(fastqc);
    });

    it("finds tool ids by name, partially by default and exactly (case-insensitive) when `exact` is true", () => {
        const store = useToolStore();
        store.saveAllTools([
            { id: "cut1", name: "Cut" },
            { id: "adv_cut1", name: "Advanced Cut" },
        ] as unknown as Tool[]);

        expect(store.getToolIdsByName("cut").sort()).toEqual(["adv_cut1", "cut1"]);
        expect(store.getToolIdsByName("CUT", true)).toEqual(["cut1"]);
    });
});
