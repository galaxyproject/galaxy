import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { h, onMounted, type SetupContext } from "vue";

import type { SampleSheetColumnDefinitions } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { ParsedSampleSheetWorkbook } from "@/components/Collections/wizard/types";

import SampleSheetWizard from "./SampleSheetWizard.vue";

vi.mock("./sheet/SampleSheetGrid.vue", () => ({
    default: {
        name: "SampleSheetGrid",
        props: ["initialElements"],
        emits: ["on-fetch-target", "on-collection-create-payload"],
        setup(_props: unknown, { emit }: SetupContext) {
            return () =>
                h("div", [
                    h("button", { class: "grid-import", onClick: () => emit("on-fetch-target", FETCH_TARGET) }),
                    h("button", {
                        class: "grid-create",
                        onClick: () => emit("on-collection-create-payload", { name: "my sheet" }),
                    }),
                ]);
        },
    },
}));

const localVue = getLocalVue(true);

const FETCH_TARGET = {
    destination: { type: "hdca" },
    collection_type: "sample_sheet",
    name: "my sheet",
    elements: [{ src: "url", url: "https://example.org/sample1.fastq", name: "sample1" }],
};

const BASE = "https://zenodo.org/records/13987631/files";
const SAMPLES = ["SRR5085167", "SRR5085168", "SRR5085169", "SRR5085170"];

function forwardUri(sample: string) {
    return `${BASE}/${sample}_forward.fastqsanger.gz`;
}

function reverseUri(sample: string) {
    return `${BASE}/${sample}_reverse.fastqsanger.gz`;
}

const PasteDataStub = {
    emits: ["onChange"],
    setup(_props: unknown, { emit }: SetupContext) {
        onMounted(() => emit("onChange", [["https://example.org/sample1.fastq"]]));
        return () => h("div");
    },
};

const { server, http } = useServerMock();

/** Serves one fetch per import: import N creates `hdca-N` with a job `job-N` that ends in `jobStates[N - 1]`. */
function serveFetchJobs(...jobStates: string[]) {
    let fetchCount = 0;
    server.use(
        http.post("/api/tools/fetch", ({ response }) => {
            fetchCount++;
            return response.untyped(
                Response.json({
                    jobs: [{ id: `job-${fetchCount}` }],
                    outputs: [],
                    output_collections: [{ id: `hdca-${fetchCount}`, name: "my sheet", hid: 3, output_name: "output" }],
                }),
            );
        }),
        http.get("/api/jobs/{job_id}", ({ params, response }) => {
            const jobNumber = Number(params.job_id.replace("job-", ""));
            return response.untyped(Response.json({ id: params.job_id, state: jobStates[jobNumber - 1], stderr: "" }));
        }),
    );
}

interface MountOptions {
    columnDefinitions?: SampleSheetColumnDefinitions;
    stubs?: Record<string, object>;
}

function mountWizard(collectionType: string, { columnDefinitions = [], stubs = {} }: MountOptions = {}) {
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        stubActions: false,
        initialState: {
            historyStore: {
                storedCurrentHistoryId: "history-1",
                storedHistories: { "history-1": { id: "history-1" } },
            },
        },
    });
    setActivePinia(pinia);
    return mount(SampleSheetWizard as object, {
        props: {
            collectionType,
            fileSourcesConfigured: false,
            extendedCollectionType: { columnDefinitions },
        },
        global: { ...withPlugins(localVue, pinia), stubs },
    });
}

async function mountAtFillGrid() {
    const wrapper = mountWizard("sample_sheet", { stubs: { PasteData: PasteDataStub } });
    await wrapper.find('[data-import-source-from="pasted_table"]').trigger("click");
    await wrapper.find(".go-next-btn").trigger("click");
    await flushPromises();
    await wrapper.find(".go-next-btn").trigger("click");
    await flushPromises();
    return wrapper;
}

async function clickNext(wrapper: VueWrapper) {
    await wrapper.find(".go-next-btn").trigger("click");
}

async function pasteTable(wrapper: VueWrapper, content: string) {
    await wrapper.find("[data-import-source-from='pasted_table']").trigger("click");
    await clickNext(wrapper);
    await wrapper.find(".paste-data textarea").setValue(content);
    await clickNext(wrapper);
}

function gridInitialElements(wrapper: VueWrapper) {
    const grid = wrapper.findComponent({ name: "SampleSheetGrid" });
    expect(grid.exists()).toBe(true);
    return grid.props("initialElements");
}

describe("SampleSheetWizard", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it("emits the fetched collection while its import job is still running", async () => {
        serveFetchJobs("running");
        const wrapper = await mountAtFillGrid();

        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();

        expect(wrapper.emitted("created-collection")).toEqual([[expect.objectContaining({ id: "hdca-1" })]]);
        expect(wrapper.find('[data-description="collection importing"]').exists()).toBe(true);
        expect(wrapper.find('[data-description="collection created"]').exists()).toBe(false);
        expect(wrapper.emitted("failed-collection")).toBeUndefined();
    });

    it("reports the collection as failed when its import job fails", async () => {
        serveFetchJobs("error");
        const wrapper = await mountAtFillGrid();

        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();

        expect(wrapper.emitted("created-collection")).toEqual([[expect.objectContaining({ id: "hdca-1" })]]);
        expect(wrapper.emitted("failed-collection")).toEqual([["hdca-1"]]);
        expect(wrapper.find('[data-description="collection importing"]').exists()).toBe(false);
        expect(wrapper.text()).toContain("Failed to create sample sheet collection");
    });

    it("keeps the importing collection when one status poll of its job fails", async () => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        try {
            serveFetchJobs("error");
            let jobPolls = 0;
            server.use(
                http.get("/api/jobs/{job_id}", ({ params, response }) =>
                    ++jobPolls === 1
                        ? response.untyped(Response.json({ err_msg: "Bad Gateway", err_code: 0 }, { status: 502 }))
                        : response.untyped(Response.json({ id: params.job_id, state: "error", stderr: "" })),
                ),
            );
            const wrapper = await mountAtFillGrid();

            await wrapper.find(".grid-import").trigger("click");
            await flushPromises();

            expect(jobPolls).toBe(1);
            expect(wrapper.find('[data-description="collection importing"]').exists()).toBe(true);
            expect(wrapper.emitted("failed-collection")).toBeUndefined();

            // The watcher polls again and the job has now failed for good.
            await vi.advanceTimersByTimeAsync(3000);
            await flushPromises();

            expect(jobPolls).toBe(2);
            expect(wrapper.emitted("failed-collection")).toEqual([["hdca-1"]]);
            expect(wrapper.find('[data-description="collection importing"]').exists()).toBe(false);
        } finally {
            vi.useRealTimers();
        }
    });

    it("reports each failed import when the import is retried with the same error", async () => {
        serveFetchJobs("error", "error");
        const wrapper = await mountAtFillGrid();

        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();
        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();

        expect(wrapper.emitted("failed-collection")).toEqual([["hdca-1"], ["hdca-2"]]);
    });

    it("clears the previous failure when a retried import succeeds", async () => {
        serveFetchJobs("error", "ok");
        const wrapper = await mountAtFillGrid();

        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();
        expect(wrapper.text()).toContain("Failed to create sample sheet collection");
        await wrapper.find(".grid-import").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-description="collection created"]').exists()).toBe(true);
        expect(wrapper.text()).not.toContain("Failed to create sample sheet collection");
    });

    it("clears the previous failure when a retried collection create succeeds", async () => {
        let createCalls = 0;
        server.use(
            http.post("/api/dataset_collections", ({ response }) =>
                ++createCalls === 1
                    ? response.untyped(Response.json({ err_msg: "boom", err_code: 0 }, { status: 500 }))
                    : response.untyped(Response.json({ id: "hdca-1", name: "my sheet" })),
            ),
        );
        const wrapper = await mountAtFillGrid();

        await wrapper.find(".grid-create").trigger("click");
        await flushPromises();
        expect(wrapper.text()).toContain("Failed to create sample sheet collection");
        await wrapper.find(".grid-create").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-description="collection created"]').exists()).toBe(true);
        expect(wrapper.text()).not.toContain("Failed to create sample sheet collection");
    });

    it("fills the sheet with pairs found by custom auto-pairing filters", async () => {
        const wrapper = mountWizard("sample_sheet:paired");
        const uris = SAMPLES.flatMap((sample) => [forwardUri(sample), reverseUri(sample)]);
        await pasteTable(wrapper, uris.join("\n"));

        expect(wrapper.find("[data-description='auto pairing']").exists()).toBe(true);
        const filterInputs = wrapper.findAll("[data-description='auto pairing'] input");
        await filterInputs[0]!.setValue("_forward");
        await filterInputs[1]!.setValue("_reverse");
        expect(wrapper.find(".summary-text").text()).toContain("Auto-matched 4 pair(s)");
        await clickNext(wrapper);

        expect(gridInitialElements(wrapper)).toEqual(
            SAMPLES.map((sample) => [forwardUri(sample), reverseUri(sample), sample]),
        );

        await wrapper.find(".go-back-btn").trigger("click");
        expect(wrapper.find("[data-description='auto pairing']").exists()).toBe(true);
        expect(wrapper.find(".summary-text").text()).toContain("Auto-matched 4 pair(s)");
    });

    it("fills the sheet with a pasted two-column table as is", async () => {
        const wrapper = mountWizard("sample_sheet:paired");
        const rows = SAMPLES.map((sample) => `${forwardUri(sample)}\t${reverseUri(sample)}`);
        await pasteTable(wrapper, rows.join("\n"));

        expect(gridInitialElements(wrapper)).toEqual(SAMPLES.map((sample) => [forwardUri(sample), reverseUri(sample)]));
    });
});

describe("SampleSheetWizard pasted table with a header row", () => {
    const COLUMNS: SampleSheetColumnDefinitions = [
        { name: "Condition", type: "string", optional: false },
        { name: "Replicate", type: "int", optional: false },
    ];

    const PARSED_ROWS = SAMPLES.map((sample, index) => ({
        url: forwardUri(sample),
        url_1: reverseUri(sample),
        list_identifiers: sample,
        Condition: index % 2 ? "control" : "treated",
        Replicate: index + 1,
    }));
    const PASTED_TSV = [
        "URI 1 (forward)\tURI 2 (reverse)\tElement identifier\tCondition\tReplicate",
        ...PARSED_ROWS.map((row) =>
            [row.url, row.url_1, row.list_identifiers, row.Condition, row.Replicate].join("\t"),
        ),
    ].join("\n");

    let parseRequests: { collection_type: string; prefix_columns_type: string; content: string }[] = [];

    beforeEach(() => {
        parseRequests = [];
        server.use(
            http.post("/api/sample_sheet_workbook/parse", async ({ request, response }) => {
                const body = await request.json();
                parseRequests.push(body);
                return response(200).json({ rows: PARSED_ROWS, extra_columns: [], parse_log: [] });
            }),
        );
    });

    async function pasteWithHeader(wrapper: VueWrapper, content: string) {
        await wrapper.find("[data-import-source-from='pasted_table']").trigger("click");
        await clickNext(wrapper);
        await wrapper.find(".paste-data textarea").setValue(content);
        // the parse request is debounced
        await new Promise((resolve) => setTimeout(resolve, 400));
        await flushPromises();
    }

    it("fills the sheet from the parsed table", async () => {
        const wrapper = mountWizard("sample_sheet:paired", { columnDefinitions: COLUMNS });
        await pasteWithHeader(wrapper, PASTED_TSV);

        expect(parseRequests).toHaveLength(1);
        expect(parseRequests[0]?.collection_type).toBe("sample_sheet:paired");
        expect(parseRequests[0]?.prefix_columns_type).toBe("URI");
        expect(atob(parseRequests[0]!.content)).toBe(PASTED_TSV);

        await clickNext(wrapper);
        await flushPromises();

        const initialElements = gridInitialElements(wrapper) as ParsedSampleSheetWorkbook;
        expect(initialElements.rows.map((row) => row.list_identifiers)).toEqual(SAMPLES);
        expect(initialElements.rows[0]).toMatchObject({
            url: forwardUri(SAMPLES[0]!),
            url_1: reverseUri(SAMPLES[0]!),
            Condition: "treated",
            Replicate: 1,
        });
    });

    it("sends blank lines along, so reported row numbers match the pasted text", async () => {
        const wrapper = mountWizard("sample_sheet:paired", { columnDefinitions: COLUMNS });
        const [header, firstRow, ...otherRows] = PASTED_TSV.split("\n");
        const pasted = [header, firstRow, "", "", ...otherRows].join("\n");
        await pasteWithHeader(wrapper, pasted);

        expect(parseRequests.map(({ content }) => atob(content))).toEqual([pasted]);
        expect(wrapper.find(".go-next-btn").attributes("disabled")).toBeUndefined();
    });

    it("explains a header whose columns are out of order and does not continue", async () => {
        const wrapper = mountWizard("sample_sheet:paired", { columnDefinitions: COLUMNS });
        await pasteWithHeader(wrapper, PASTED_TSV.replace("Condition\tReplicate", "Replicate\tCondition"));

        expect(parseRequests).toHaveLength(0);
        expect(wrapper.find("[data-description='sample sheet paste error']").text()).toContain(
            'Column 4 of the header row is "Replicate", expected "Condition"',
        );
        expect(wrapper.find(".go-next-btn").attributes("disabled")).toBeDefined();
    });
});

describe("SampleSheetWizard uploaded workbook", () => {
    const WORKBOOK_CONTENT = btoa("URI\tElement identifier\nhttps://example.org/sample1.fastq\tsample1\n\tsample2\n");
    const PARSE_ERROR =
        'Row 3 has values but nothing in the "URI" column. Fill in that column or clear the other cells.';

    function serveParseError() {
        server.use(
            http.post("/api/sample_sheet_workbook/parse", ({ response }) =>
                response("4XX").json({ err_msg: PARSE_ERROR, err_code: 400008 }, { status: 400 }),
            ),
        );
    }

    async function uploadWorkbook(wrapper: VueWrapper) {
        await wrapper.find("[data-import-source-from='workbook']").trigger("click");
        await clickNext(wrapper);
        wrapper.findComponent({ name: "UploadSampleSheet" }).vm.$emit("workbookContents", WORKBOOK_CONTENT);
        await flushPromises();
    }

    it("shows why a workbook was rejected and stays on the upload step", async () => {
        serveParseError();
        const wrapper = mountWizard("sample_sheet");
        await uploadWorkbook(wrapper);

        expect(wrapper.find("[data-description='sample sheet workbook upload error']").text()).toContain(PARSE_ERROR);
        expect(wrapper.findComponent({ name: "UploadSampleSheet" }).exists()).toBe(true);
        expect(wrapper.findComponent({ name: "SampleSheetGrid" }).exists()).toBe(false);
    });

    it("drops the message of a rejected workbook when another source is picked", async () => {
        serveParseError();
        const wrapper = mountWizard("sample_sheet");
        await uploadWorkbook(wrapper);
        expect(wrapper.find("[data-description='sample sheet workbook upload error']").exists()).toBe(true);

        await wrapper.find(".go-back-btn").trigger("click");
        await wrapper.find("[data-import-source-from='pasted_table']").trigger("click");
        await clickNext(wrapper);

        expect(wrapper.find(".paste-data").exists()).toBe(true);
        expect(wrapper.find("[data-description='sample sheet workbook upload error']").exists()).toBe(false);
    });

    it("fills the sheet from a workbook that parses", async () => {
        const rows = [{ url: "https://example.org/sample1.fastq", list_identifiers: "sample1" }];
        server.use(
            http.post("/api/sample_sheet_workbook/parse", ({ response }) =>
                response(200).json({ rows, extra_columns: [], parse_log: [] }),
            ),
        );
        const wrapper = mountWizard("sample_sheet");
        await uploadWorkbook(wrapper);

        expect(wrapper.find("[data-description='sample sheet workbook upload error']").exists()).toBe(false);
        expect((gridInitialElements(wrapper) as ParsedSampleSheetWorkbook).rows).toEqual(rows);
    });
});
