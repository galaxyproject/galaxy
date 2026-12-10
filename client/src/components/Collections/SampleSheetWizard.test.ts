import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { h } from "vue";

import type { SampleSheetColumnDefinitions } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { ParsedSampleSheetWorkbook } from "@/components/Collections/wizard/types";

import SampleSheetWizard from "./SampleSheetWizard.vue";

vi.mock("./sheet/SampleSheetGrid.vue", () => ({
    default: {
        name: "SampleSheetGrid",
        props: ["initialElements"],
        render: () => h("div"),
    },
}));

const localVue = getLocalVue(true);
const { server, http } = useServerMock();

const BASE = "https://zenodo.org/records/13987631/files";
const SAMPLES = ["SRR5085167", "SRR5085168", "SRR5085169", "SRR5085170"];

function forwardUri(sample: string) {
    return `${BASE}/${sample}_forward.fastqsanger.gz`;
}

function reverseUri(sample: string) {
    return `${BASE}/${sample}_reverse.fastqsanger.gz`;
}

function mountWizard(columnDefinitions: SampleSheetColumnDefinitions = []) {
    const pinia = createTestingPinia({
        createSpy: vi.fn,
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
            collectionType: "sample_sheet:paired",
            fileSourcesConfigured: false,
            extendedCollectionType: { columnDefinitions },
        },
        global: withPlugins(localVue, pinia),
    });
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
    it("fills the sheet with pairs found by custom auto-pairing filters", async () => {
        const wrapper = mountWizard();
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
        const wrapper = mountWizard();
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
        const wrapper = mountWizard(COLUMNS);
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

    it("explains a header whose columns are out of order and does not continue", async () => {
        const wrapper = mountWizard(COLUMNS);
        await pasteWithHeader(wrapper, PASTED_TSV.replace("Condition\tReplicate", "Replicate\tCondition"));

        expect(parseRequests).toHaveLength(0);
        expect(wrapper.find("[data-description='sample sheet paste error']").text()).toContain(
            'Column 4 of the header row is "Replicate", expected "Condition"',
        );
        expect(wrapper.find(".go-next-btn").attributes("disabled")).toBeDefined();
    });
});
