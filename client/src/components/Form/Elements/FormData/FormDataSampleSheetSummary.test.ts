import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import type { SampleSheetColumnDefinition } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { useDatasetCollectionStore } from "@/stores/datasetCollectionStore";

import MountTarget from "./FormDataSampleSheetSummary.vue";

const { server, http } = useServerMock();

const localVue = getLocalVue();

const COLUMN_DEFINITIONS: SampleSheetColumnDefinition[] = [
    { name: "Condition", type: "string", optional: false, description: "Experimental condition" },
    { name: "Replicate", type: "int", optional: false },
    { name: "Batch_1", type: "string", optional: true },
    { name: "Notes", type: "string", optional: true },
    { name: "Comment", type: "string", optional: true },
] as SampleSheetColumnDefinition[];

const ROWS = [
    ["wt", 1, "b1", null, ""],
    ["wt", 2, "b2", null, ""],
    ["mut", 1, "b1", null, ""],
    ["mut", 2, "b2", null, ""],
];

function sampleSheetCollection(
    rows: unknown[][],
    { collectionType = "sample_sheet:paired", populatedState = "ok" } = {},
) {
    return {
        id: "hdca1",
        name: "samples",
        model_class: "HistoryDatasetCollectionAssociation",
        history_content_type: "dataset_collection",
        collection_type: collectionType,
        column_definitions: collectionType.startsWith("sample_sheet") ? COLUMN_DEFINITIONS : null,
        populated_state: populatedState,
        element_count: populatedState === "ok" ? rows.length : null,
        elements: rows.map((columns, index) => ({
            id: `dce${index}`,
            model_class: "DatasetCollectionElement",
            element_index: index,
            element_identifier: `sample${index}`,
            element_type: "dataset_collection",
            columns: collectionType.startsWith("sample_sheet") ? columns : null,
            object: { id: `dc${index}`, collection_type: "paired", elements: [] },
        })),
    };
}

async function mountSummary(collection: object, props: Record<string, unknown> = {}) {
    server.use(
        http.get("/api/dataset_collections/{hdca_id}", ({ response }) => {
            return response(200).json(collection as never);
        }),
    );
    const wrapper = mount(MountTarget, {
        global: localVue,
        props: { collectionId: "hdca1", ...props },
        pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
    });
    await flushPromises();
    return wrapper;
}

function columnTexts(wrapper: Awaited<ReturnType<typeof mountSummary>>) {
    return wrapper
        .findAll("[data-description='sample sheet column']")
        .map((column) => column.text().replace(/^·\s*/, ""));
}

describe("FormDataSampleSheetSummary", () => {
    it("lists the distinct values of each column and skips empty columns", async () => {
        const wrapper = await mountSummary(sampleSheetCollection(ROWS));

        expect(columnTexts(wrapper)).toEqual(["Condition: wt, mut", "Replicate: 1, 2", "Batch_1: b1, b2"]);
        const condition = wrapper.find("[data-description='sample sheet column']");
        expect(condition.attributes("title")).toBe("Experimental condition");
    });

    it("caps the values shown per column and counts the rest", async () => {
        const rows = ["a", "b", "c", "d", "e"].map((condition, index) => [condition, index % 2, null, null, null]);
        const wrapper = await mountSummary(sampleSheetCollection(rows), { maxValues: 3 });

        expect(columnTexts(wrapper)).toEqual(["Condition: a, b, c, +2 more", "Replicate: 0, 1"]);
    });

    it("lists the column names while the sample sheet is being populated", async () => {
        const wrapper = await mountSummary(sampleSheetCollection([], { populatedState: "new" }));

        const summary = wrapper.find("[data-description='sample sheet column summary']");
        expect(summary.text()).toContain("Condition, Replicate, Batch_1, Notes, Comment");
        expect(wrapper.find("[data-description='sample sheet populating']").exists()).toBe(true);
        expect(columnTexts(wrapper)).toEqual([]);
    });

    it("keeps the summary while a history update refetches the collection", async () => {
        const collection = sampleSheetCollection(ROWS);
        const wrapper = await mountSummary(collection);
        const { elements: _elements, ...summary } = collection;

        useDatasetCollectionStore().saveCollection(summary as never);
        await wrapper.vm.$nextTick();

        expect(columnTexts(wrapper)).toEqual(["Condition: wt, mut", "Replicate: 1, 2", "Batch_1: b1, b2"]);
    });

    it("renders nothing for a collection that is not a sample sheet", async () => {
        const wrapper = await mountSummary(sampleSheetCollection(ROWS, { collectionType: "list:paired" }));

        expect(wrapper.find("[data-description='sample sheet column summary']").exists()).toBe(false);
    });
});
