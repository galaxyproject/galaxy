import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SampleSheetColumnDefinitions } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { ParsedSampleSheetWorkbook } from "@/components/Collections/wizard/types";

import SampleSheetWizard from "./SampleSheetWizard.vue";
import SampleSheetGrid from "./sheet/SampleSheetGrid.vue";
import SourceFromPastedData from "./wizard/SourceFromPastedData.vue";

vi.mock("@/stores/historyStore", async () => {
    const { ref } = await import("vue");
    const currentHistoryId = ref("history-1");
    return { useHistoryStore: () => ({ currentHistoryId }) };
});

const localVue = getLocalVue(true);
const { server, http } = useServerMock();

const COLUMNS: SampleSheetColumnDefinitions = [
    { name: "Condition", type: "string", optional: false },
    { name: "Replicate", type: "int", optional: false },
];

const PARSED_ROWS = [1, 2, 3, 4].map((i) => ({
    url: `https://example.org/s${i}_R1.fastq.gz`,
    url_1: `https://example.org/s${i}_R2.fastq.gz`,
    list_identifiers: `s${i}`,
    Condition: i % 2 ? "treated" : "control",
    Replicate: i,
}));
const PASTED_TSV = [
    "URI 1 (forward)\tURI 2 (reverse)\tElement identifier\tCondition\tReplicate",
    ...PARSED_ROWS.map((row) => [row.url, row.url_1, row.list_identifiers, row.Condition, row.Replicate].join("\t")),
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

async function mountAtPasteStep() {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    const wrapper = mount(SampleSheetWizard as object, {
        props: {
            collectionType: "sample_sheet:paired",
            fileSourcesConfigured: false,
            extendedCollectionType: { columnDefinitions: COLUMNS },
        },
        global: { ...withPlugins(localVue, pinia), stubs: { SampleSheetGrid: true } },
    });
    wrapper.findComponent(SourceFromPastedData).vm.$emit("select", "pasted_table");
    await flushPromises();
    await wrapper.find(".go-next-btn").trigger("click");
    await flushPromises();
    return wrapper;
}

async function paste(wrapper: Awaited<ReturnType<typeof mountAtPasteStep>>, text: string) {
    await wrapper.find("textarea").setValue(text);
    // the parse request is debounced
    await new Promise((resolve) => setTimeout(resolve, 400));
    await flushPromises();
}

describe("SampleSheetWizard pasted table", () => {
    it("fills the grid from a pasted table with a header row", async () => {
        const wrapper = await mountAtPasteStep();
        await paste(wrapper, PASTED_TSV);

        expect(parseRequests).toHaveLength(1);
        expect(parseRequests[0]?.collection_type).toBe("sample_sheet:paired");
        expect(parseRequests[0]?.prefix_columns_type).toBe("URI");
        expect(atob(parseRequests[0]!.content)).toBe(PASTED_TSV);

        await wrapper.find(".go-next-btn").trigger("click");
        await flushPromises();

        const grid = wrapper.findComponent(SampleSheetGrid);
        expect(grid.exists()).toBe(true);
        const initialElements = grid.props("initialElements") as ParsedSampleSheetWorkbook;
        expect(initialElements.rows).toHaveLength(4);
        expect(initialElements.rows.map((row) => row.list_identifiers)).toEqual(["s1", "s2", "s3", "s4"]);
        expect(initialElements.rows[0]).toMatchObject({
            url: "https://example.org/s1_R1.fastq.gz",
            url_1: "https://example.org/s1_R2.fastq.gz",
            Condition: "treated",
            Replicate: 1,
        });
    });

    it("explains a header whose columns are out of order and does not continue", async () => {
        const wrapper = await mountAtPasteStep();
        const swapped = PASTED_TSV.replace("Condition\tReplicate", "Replicate\tCondition");
        await paste(wrapper, swapped);

        expect(parseRequests).toHaveLength(0);
        expect(wrapper.find("[data-description='sample sheet paste error']").text()).toContain(
            'Column 4 of the header row is "Replicate", expected "Condition"',
        );
        expect(wrapper.find(".go-next-btn").attributes("disabled")).toBeDefined();
    });
});
