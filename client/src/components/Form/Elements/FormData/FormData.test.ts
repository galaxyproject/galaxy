import "@tests/vitest/mockHelpPopovers";
import "@/composables/__mocks__/filter";

import { createTestingPinia } from "@pinia/testing";
import { getFakeHistorySummary } from "@tests/test-data";
import { dispatchEvent, emittedArg, getLocalVue, nth } from "@tests/vitest/helpers";
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { h, type SetupContext } from "vue";

import type { SampleSheetColumnDefinition } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { testDatatypesMapper, typesAndMappingResponse } from "@/components/Datatypes/test_fixtures";
import { useDatatypesMapperStore } from "@/stores/datatypesMapperStore";
import { type EventData, useEventStore } from "@/stores/eventStore";
import { useHistoryStore } from "@/stores/historyStore";

import MountTarget from "./FormData.vue";
import FormDataSampleSheetSummary from "./FormDataSampleSheetSummary.vue";

vi.mock("@/composables/filter");

const { server, http } = useServerMock();

// FormData resolves its datatypes mapper on mount; stub the request so the tests
// never hit a real fetch that gets aborted at teardown and surfaces as an
// unhandled error that fails the run.
server.use(
    http.get("/api/datatypes/types_and_mapping", ({ response }) => {
        return response(200).json(typesAndMappingResponse);
    }),
);

const localVue = getLocalVue();

let eventStore: ReturnType<typeof useEventStore>;

function createTarget(propsData: Record<string, any>, stubs: Record<string, unknown> = {}) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    eventStore = useEventStore();
    const datatypesStore = useDatatypesMapperStore();
    datatypesStore.datatypesMapper = testDatatypesMapper;
    return mount(MountTarget as any, {
        global: localVue,
        props: propsData,
        pinia,
        stubs: {
            FontAwesomeIcon: true,
            ...stubs,
        },
    });
}

const defaultOptions = {
    dce: [
        { id: "dce1", name: "dceName1", src: "dce", is_dataset: true },
        { id: "dce2", name: "dceName2", src: "dce" },
        { id: "dce3", name: "dceName3", src: "dce", map_over_type: "mapOverType" },
        { id: "dce4", name: "dceName4", src: "dce", is_dataset: true },
    ],
    hda: [
        { id: "hda1", hid: 1, name: "hdaName1", src: "hda", tags: ["tag1"] },
        { id: "hda2", hid: 2, name: "hdaName2", src: "hda", tags: ["tag1", "tag2"] },
        { id: "hda3", hid: 3, name: "hdaName3", src: "hda", tags: ["tag2", "tag3"] },
        { id: "hda4", hid: 4, name: "hdaName4", src: "hda" },
    ],
    hdca: [
        { id: "hdca5", hid: 5, name: "hdcaName5", src: "hdca" },
        { id: "hdca6", hid: 6, name: "hdcaName6", src: "hdca" },
    ],
};

function droppedHdca(collectionType: string, columnDefinitions?: SampleSheetColumnDefinition[]): EventData {
    return {
        id: "dropped",
        hid: 9,
        name: "dropped",
        history_content_type: "dataset_collection",
        collection_type: collectionType,
        column_definitions: columnDefinitions,
    };
}

function droppedCollectionElement(collectionType: string): EventData {
    return {
        id: "dropped",
        element_identifier: "inner",
        element_type: "dataset_collection",
        object: { id: "child", collection_type: collectionType },
    };
}

/** Drops an item on an empty collection input; returns the emitted value, or the alert if refused. */
async function dropOnCollectionInput(
    collectionTypes: string[] | null,
    item: EventData,
    props: Record<string, unknown> = {},
) {
    const wrapper = createTarget({
        modelValue: null,
        options: { hdca: [] },
        type: "data_collection",
        collectionTypes,
        ...props,
    });
    await wrapper.vm.$nextTick();
    const before = wrapper.emitted("update:modelValue")?.length ?? 0;
    eventStore.setDragData(item);
    dispatchEvent(wrapper, "dragenter");
    dispatchEvent(wrapper, "drop");
    const inputs = wrapper.emitted("update:modelValue")?.slice(before) ?? [];
    const alerts = wrapper.emitted("alert") ?? [];
    if (alerts.length) {
        expect(inputs).toHaveLength(0);
        return { alert: alerts[0]![0] };
    }
    expect(inputs).toHaveLength(1);
    return inputs[0]![0];
}

const SELECT_OPTIONS = ".multiselect__element";
const SELECTED_VALUE = ".multiselect__option--selected";

// vue-multiselect only renders its option list (and thus SELECT_OPTIONS /
// SELECTED_VALUE) while its dropdown is open, so tests need to open it
// before reading those. Selecting a new value in single-select mode closes
// the dropdown again, so callers re-open as needed between assertions.
async function openMultiselect(wrapper: ReturnType<typeof createTarget>) {
    if (!wrapper.find(".multiselect__content-wrapper").exists()) {
        await wrapper.find(".multiselect__select").trigger("mousedown");
    }
}

describe("FormData", () => {
    it("regular data", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
        });
        const value_0 = {
            batch: false,
            product: false,
            values: [{ id: "dce4", src: "dce", map_over_type: null }],
        };
        const value_1 = {
            batch: false,
            product: false,
            values: [{ id: "hda1", src: "hda", map_over_type: null }],
        };
        const value_2 = {
            batch: false,
            product: false,
            values: [{ id: "hda4", src: "hda", map_over_type: null }],
        };
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(4);
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(nth(options, 0).attributes("title")).toBe("Single dataset");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("dceName4 (as dataset)");
        await wrapper.setProps({ modelValue: value_0 });
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await wrapper.setProps({ modelValue: { values: [{ id: "hda2", src: "hda" }] } });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("2: hdaName2");
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        const elements_0 = wrapper.findAll(SELECT_OPTIONS);
        expect(elements_0.length).toEqual(6);
        await nth(elements_0, 2).find("span").trigger("click");
        expect(wrapper.emitted("update:modelValue")).toHaveLength(2);
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(value_1);
        await wrapper.setProps({ modelValue: value_2 });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("4: hdaName4");
    });

    it("optional dataset", async () => {
        const wrapper = createTarget({
            modelValue: null,
            optional: true,
            options: defaultOptions,
        });
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(null);
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toEqual("Nothing selected");
        expect(wrapper.findAll(SELECT_OPTIONS).length).toBe(7);
    });

    it("lets a required input with a default file start empty", async () => {
        const wrapper = createTarget({
            modelValue: null,
            optional: false,
            defaultLocation: "https://example.org/reference.tsv",
            options: defaultOptions,
        });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toEqual("Use default file");
    });

    it("names the collection type in the no-options alert", () => {
        const wrapper = createTarget({
            type: "data_collection",
            modelValue: null,
            options: {},
            collectionTypes: ["sample_sheet:paired"],
        });
        expect(wrapper.find(".form-data-no-options-alert").text()).toBe(
            "No sample sheet of pairs dataset collections available",
        );
    });

    it("styles the no-options alert to match the control height in both run and tool forms", async () => {
        const wrapper = createTarget({
            type: "data",
            modelValue: null,
            options: {},
            workflowRun: true,
        });
        const alert = wrapper.find(".form-data-no-options-alert");
        expect(alert.exists()).toBe(true);
        expect(alert.text()).toBe("No datasets available");

        // The alert keeps the aligned styling outside of workflow runs too.
        await wrapper.setProps({ workflowRun: false });
        expect(wrapper.find(".form-data-no-options-alert").exists()).toBe(true);
    });

    it("puts the buttons of a workflow run column select in a toolbar above the list", async () => {
        const wrapper = createTarget({
            type: "data",
            multiple: true,
            modelValue: null,
            options: defaultOptions,
            workflowRun: true,
        });
        await flushPromises();
        expect(wrapper.find(".form-data-field-toolbar").exists()).toBe(false);
        await wrapper.find(".select-preference-switch").trigger("click");
        const toolbar = wrapper.find(".form-data-field-toolbar");
        expect(toolbar.exists()).toBe(true);
        const contextButtons = toolbar.find(".form-data-context");
        expect(contextButtons.classes()).toContain("form-data-context-toolbar");
        expect(toolbar.element.firstElementChild).toBe(contextButtons.element);
        expect(contextButtons.find("[data-description='upload']").exists()).toBe(true);
    });

    it("keeps the buttons beside the field in a tool form and for a simple select", async () => {
        const toolForm = createTarget({ type: "data", multiple: true, modelValue: null, options: defaultOptions });
        await flushPromises();
        await toolForm.find(".select-preference-switch").trigger("click");
        expect(toolForm.find(".form-data-field-toolbar").exists()).toBe(false);
        expect(toolForm.find(".form-data-context-toolbar").exists()).toBe(false);

        const simpleSelect = createTarget({
            type: "data",
            modelValue: null,
            options: defaultOptions,
            workflowRun: true,
        });
        await simpleSelect.vm.$nextTick();
        expect(simpleSelect.find(".form-data-field-toolbar").exists()).toBe(false);
        expect(simpleSelect.find(".form-data-context-toolbar").exists()).toBe(false);
    });

    it("multiple datasets", async () => {
        const wrapper = createTarget({
            modelValue: {
                values: [
                    { id: "hda2", src: "hda" },
                    { id: "hda3", src: "hda" },
                ],
            },
            multiple: true,
            optional: true,
            options: defaultOptions,
        });
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(3);
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(nth(options, 0).attributes("title")).toBe("Multiple datasets");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual({
            batch: false,
            product: false,
            values: [
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "hda3", map_over_type: null, src: "hda" },
            ],
        });
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(2);
        expect(nth(selectedValues, 0).text()).toContain("2: hdaName2");
        expect(nth(selectedValues, 1).text()).toContain("3: hdaName3");
        const value_0 = {
            batch: false,
            product: false,
            values: [
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "hda3", map_over_type: null, src: "hda" },
            ],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await nth(selectedValues, 0).trigger("click");
        const value_1 = {
            batch: false,
            product: false,
            values: [{ id: "hda3", map_over_type: null, src: "hda" }],
        };
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(value_1);
        await wrapper.setProps({ modelValue: value_1 });
        await nth(selectedValues, 1).trigger("click");
        const value_2 = {
            batch: false,
            product: false,
            values: [{ id: "hda3", map_over_type: null, src: "hda" }],
        };
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(value_2);
        await wrapper.setProps({ modelValue: value_2 });
        expect(wrapper.emitted("update:modelValue")).toHaveLength(3);
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(null);
    });

    it("properly sorts multiple datasets", async () => {
        const wrapper = createTarget({
            modelValue: {
                // the order of values does matter here
                values: [
                    { id: "hda2", src: "hda" },
                    { id: "hda3", src: "hda" },
                    { id: "hda1", src: "hda" },
                ],
            },
            multiple: true,
            optional: true,
            options: defaultOptions,
        });
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(3);
        // the values in the multiselect are sorted by hid ASC
        expect(nth(selectedValues, 0).text()).toContain("1: hdaName1");
        expect(nth(selectedValues, 1).text()).toContain("2: hdaName2");
        expect(nth(selectedValues, 2).text()).toContain("3: hdaName3");
        await nth(selectedValues, 0).trigger("click");
        const value_sorted = {
            batch: false,
            product: false,
            values: [
                // the values in the emitted input are sorted by hid ASC
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "hda3", map_over_type: null, src: "hda" },
            ],
        };
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(value_sorted);
    });

    it("sorts mixed dces and hdas", async () => {
        const sortOptions = {
            hda: [
                { id: "hda1", hid: 1, name: "hdaName1", src: "hda", tags: ["tag1"] },
                { id: "hda2", hid: 2, name: "hdaName2", src: "hda", tags: ["tag1", "tag2"] },
                { id: "hda3", hid: 3, name: "hdaName3", src: "hda", tags: ["tag2", "tag3"] },
                { id: "hda4", hid: 4, name: "hdaName4", src: "hda" },
            ],
            dce: [
                { id: "dce1", name: "dceName1", src: "dce", is_dataset: true },
                { id: "dce2", name: "dceName2", src: "dce", is_dataset: true },
                { id: "dce3", name: "dceName3", src: "dce", is_dataset: true },
                { id: "dce4", name: "dceName4", src: "dce", is_dataset: true },
            ],
        };
        const wrapper = createTarget({
            //intermix hdas and dces in the selected options
            modelValue: {
                values: [
                    { id: "hda1", src: "hda" },
                    { id: "dce4", src: "dce" },
                    { id: "dce2", src: "dce" },
                    { id: "hda2", src: "hda" },
                    { id: "dce3", src: "dce" },
                ],
            },
            multiple: true,
            optional: true,
            options: sortOptions,
        });
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(5);
        expect(nth(selectedValues, 0).text()).toContain("dceName4 (as dataset)");
        expect(nth(selectedValues, 1).text()).toContain("dceName3 (as dataset)");
        expect(nth(selectedValues, 2).text()).toContain("dceName2 (as dataset)");
        expect(nth(selectedValues, 3).text()).toContain("1: hdaName1");
        expect(nth(selectedValues, 4).text()).toContain("2: hdaName2");
        await nth(selectedValues, 0).trigger("click");
        const value_sorted = {
            batch: false,
            product: false,
            values: [
                { id: "hda1", map_over_type: null, src: "hda" },
                { id: "dce2", map_over_type: null, src: "dce" },
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "dce3", map_over_type: null, src: "dce" },
            ],
        };
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(value_sorted);
    });

    it("dataset collection as hda", async () => {
        const wrapper = createTarget({
            modelValue: { values: [{ id: "dce1", src: "dce" }] },
            options: defaultOptions,
        });
        const value_0 = {
            batch: false,
            product: false,
            values: [{ id: "dce1", map_over_type: null, src: "dce" }],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("dceName1 (as dataset)");
    });

    it("dataset collection element as hdca without map_over_type", async () => {
        const wrapper = createTarget({
            modelValue: { values: [{ id: "dce2", src: "dce" }] },
            options: defaultOptions,
        });
        const value_0 = { batch: true, product: false, values: [{ id: "dce2", map_over_type: null, src: "dce" }] };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("dceName2 (as dataset collection)");
    });

    it("dataset collection element as hdca mapped to batch field", async () => {
        const wrapper = createTarget({
            modelValue: { values: [{ id: "dce3", src: "dce" }] },
            options: defaultOptions,
        });
        const value_0 = {
            batch: true,
            product: false,
            values: [{ id: "dce3", map_over_type: "mapOverType", src: "dce" }],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("dceName3 (as dataset collection)");
    });

    it("dataset collection element as hdca mapped to non-batch field", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            modelValue: { values: [{ id: "dce3", src: "dce" }] },
            options: defaultOptions,
        });
        const value_0 = {
            batch: true,
            product: false,
            values: [{ id: "dce3", map_over_type: "mapOverType", src: "dce" }],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("dceName3 (as dataset collection)");
    });

    it("dataset collection mapped to non-batch field", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            modelValue: { values: [{ id: "hdca5", src: "hdca" }] },
            options: defaultOptions,
        });
        const value_0 = {
            batch: false,
            product: false,
            values: [{ id: "hdca5", map_over_type: null, src: "hdca" }],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("5: hdcaName5");
    });

    it("multiple dataset collection elements (as hdas)", async () => {
        const wrapper = createTarget({
            modelValue: {
                values: [
                    { id: "dce1", src: "dce" },
                    { id: "dce4", src: "dce" },
                ],
            },
            options: defaultOptions,
        });
        const value_0 = {
            batch: true,
            product: false,
            values: [
                { id: "dce1", map_over_type: null, src: "dce" },
                { id: "dce4", map_over_type: null, src: "dce" },
            ],
        };
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(value_0);
    });

    it("dropping values", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
        });
        eventStore.setDragData({ id: "hdca4", history_content_type: "dataset_collection" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual({
            batch: true,
            product: false,
            values: [{ id: "hdca4", map_over_type: null, src: "hdca" }],
        });
        eventStore.setDragData({ id: "hda2", history_content_type: "dataset" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual({
            batch: false,
            product: false,
            values: [{ id: "hda2", map_over_type: null, src: "hda" }],
        });
    });

    it("rejects hda on collection input", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
            type: "data_collection",
        });
        eventStore.setDragData({ id: "whatever", history_content_type: "dataset" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "alert")).toEqual("dataset is not a valid input for dataset collection parameter.");
    });

    it("rejects paired collection on list collection input", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
            type: "data_collection",
            collectionTypes: ["list"],
        });
        eventStore.setDragData({
            id: "whatever",
            history_content_type: "dataset_collection",
            collection_type: "paired",
        });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "alert")).toEqual(
            "dataset pair dataset collection is not a valid input for list type dataset collection parameter.",
        );
    });

    it("accepts list:list collection on list collection input", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
            type: "data_collection",
            collectionTypes: ["list"],
        });
        eventStore.setDragData({
            id: "whatever",
            history_content_type: "dataset_collection",
            collection_type: "list:list",
        });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(wrapper.emitted("alert")).toBeUndefined();
    });

    describe("dropped collections are matched to collection inputs like the server lists them", () => {
        it.each([
            ["list:list", ["list"], "list"],
            ["list", null, null],
            ["list:list", ["list", "list:list"], null],
            ["sample_sheet:paired", ["paired"], "paired"],
            ["list", [], null],
            ["paired", ["paired_or_unpaired"], null],
            ["list", ["list:paired_or_unpaired"], null],
            ["list:paired", ["list:paired_or_unpaired"], null],
            ["sample_sheet", ["list"], null],
            ["list", ["paired_or_unpaired"], "single_datasets"],
            ["list:paired", ["paired_or_unpaired"], "paired"],
            ["list:list:list", ["list", "list:list"], "list:list"],
            ["list:list", ["paired_or_unpaired"], "single_datasets"],
            ["list:list:paired", ["paired_or_unpaired"], "paired"],
            ["list:list", ["list:paired_or_unpaired"], "list"],
            ["list:list:paired", ["list:paired_or_unpaired"], "list:paired"],
            ["list:list:list", ["list:paired_or_unpaired"], "list"],
            ["list:list:paired_or_unpaired", ["list:paired_or_unpaired"], "list:paired_or_unpaired"],
            ["list:list", ["list:paired_or_unpaired", "paired_or_unpaired"], "list"],
            ["list:list", ["sample_sheet", "list"], "list"],
        ])(
            "uses a dropped %s on a %j input with map_over_type %s",
            async (collectionType, collectionTypes, mapOverType) => {
                const value = await dropOnCollectionInput(collectionTypes, droppedHdca(collectionType));
                expect(value).toEqual({
                    batch: mapOverType !== null,
                    product: false,
                    values: [{ id: "dropped", map_over_type: mapOverType, src: "hdca" }],
                });
            },
        );

        it.each([
            ["paired", ["list:paired_or_unpaired"]],
            ["list:paired_or_unpaired", ["paired"]],
            ["paired_or_unpaired", ["paired"]],
            ["list:list", ["sample_sheet"]],
            ["list:list", ["sample_sheet", "sample_sheet:paired_or_unpaired"]],
        ])("refuses a dropped %s on a %j input", async (collectionType, collectionTypes) => {
            const value = await dropOnCollectionInput(collectionTypes, droppedHdca(collectionType));
            expect(value).toEqual({
                alert: expect.stringContaining("dataset collection is not a valid input for"),
            });
        });

        it.each([
            ["list", ["list"], null],
            ["list:list", ["list", "list:list"], null],
            ["list:list", ["list"], "list"],
            ["list", ["paired_or_unpaired"], "single_datasets"],
            ["list:list", ["list:paired_or_unpaired"], "list"],
        ])(
            "uses a dropped element holding a %s on a %j input with map_over_type %s",
            async (collectionType, collectionTypes, mapOverType) => {
                const value = await dropOnCollectionInput(collectionTypes, droppedCollectionElement(collectionType));
                expect(value).toEqual({
                    batch: mapOverType !== null,
                    product: false,
                    values: [{ id: "dropped", map_over_type: mapOverType, src: "dce" }],
                });
            },
        );

        it.each([
            ["paired", ["list"]],
            ["paired_or_unpaired", ["paired"]],
            ["list:list", ["sample_sheet"]],
        ])("refuses a dropped element holding a %s on a %j input", async (collectionType, collectionTypes) => {
            const value = await dropOnCollectionInput(collectionTypes, droppedCollectionElement(collectionType));
            expect(value).toEqual({
                alert: expect.stringContaining("dataset collection is not a valid input for"),
            });
        });

        it("keeps a dropped element mapped over after the form refreshes its options", async () => {
            const wrapper = createTarget({
                modelValue: null,
                options: { hdca: [] },
                type: "data_collection",
                collectionTypes: ["list"],
            });
            await wrapper.vm.$nextTick();
            eventStore.setDragData(droppedCollectionElement("list:list"));
            dispatchEvent(wrapper, "dragenter");
            dispatchEvent(wrapper, "drop");
            const dropped = emittedArg(wrapper, "update:modelValue", -1);
            // the server lists the selected element without its map-over type
            await wrapper.setProps({
                modelValue: dropped,
                options: { hdca: [], dce: [{ id: "dropped", hid: -1, name: "inner", src: "dce", tags: [] }] },
            });
            expect(emittedArg(wrapper, "update:modelValue", -1)).toEqual({
                batch: true,
                product: false,
                values: [{ id: "dropped", map_over_type: "list", src: "dce" }],
            });
        });

        describe("on a sample_sheet input with column definitions", () => {
            const columnDefinitions: SampleSheetColumnDefinition[] = [
                { name: "condition", type: "string", optional: false },
            ];
            const props = { extendedCollectionType: { columnDefinitions } };

            it("uses a dropped sample_sheet with the same column definitions", async () => {
                const value = await dropOnCollectionInput(
                    ["sample_sheet"],
                    droppedHdca("sample_sheet", columnDefinitions),
                    props,
                );
                expect(value).toEqual({
                    batch: false,
                    product: false,
                    values: [{ id: "dropped", map_over_type: null, src: "hdca" }],
                });
            });

            it("refuses a dropped sample_sheet with other column definitions", async () => {
                const otherColumns: SampleSheetColumnDefinition[] = [
                    { name: "other", type: "string", optional: false },
                ];
                const value = await dropOnCollectionInput(
                    ["sample_sheet"],
                    droppedHdca("sample_sheet", otherColumns),
                    props,
                );
                expect(value).toEqual({
                    alert: "dataset collection has incompatible column definitions for this parameter.",
                });
            });

            it("maps a dropped list:list over a list type without checking column definitions, like the server", async () => {
                const value = await dropOnCollectionInput(["list", "sample_sheet"], droppedHdca("list:list"), props);
                expect(value).toEqual({
                    batch: true,
                    product: false,
                    values: [{ id: "dropped", map_over_type: "list", src: "hdca" }],
                });
            });
        });
    });

    it("linked and unlinked batch mode handling", async () => {
        const wrapper = createTarget({
            modelValue: null,
            flavor: "module",
            options: defaultOptions,
        });
        expect(emittedArg(wrapper, "update:modelValue")).toEqual({
            batch: false,
            product: false,
            values: [{ id: "dce4", map_over_type: null, src: "dce" }],
        });
        const noCheckLinked = wrapper.find("input[type='checkbox']");
        expect(noCheckLinked.exists()).toBeFalsy();
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(null);
        await openMultiselect(wrapper);
        const elements_0 = wrapper.findAll(SELECT_OPTIONS);
        expect(elements_0.length).toEqual(6);
        await nth(elements_0, 3).find("span").trigger("click");
        const value_0 = {
            batch: true,
            product: false,
            values: [{ id: "hda2", map_over_type: null, src: "hda" }],
        };
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(value_0);
        await wrapper.setProps({ modelValue: value_0 });
        await nth(elements_0, 0).find("span").trigger("click");
        const value_1 = {
            batch: true,
            product: false,
            values: [
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "dce4", map_over_type: null, src: "dce" },
            ],
        };
        expect(emittedArg(wrapper, "update:modelValue", 3)).toEqual(value_1);
        await wrapper.setProps({ modelValue: value_1 });
        const checkLinked = wrapper.find("input[type='checkbox']");
        expect(wrapper.find(".g-switch .g-checkbox-label").text()).toBe(
            "Linked:Datasets will be run in matched order with other datasets.",
        );
        expect((checkLinked.element as HTMLInputElement).checked).toBeTruthy();
        await checkLinked.setValue(false);
        expect(wrapper.find(".g-switch .g-checkbox-label").text()).toBe(
            "Unlinked:Dataset will be run against *all* other datasets.",
        );
        expect(emittedArg(wrapper, "update:modelValue", 4)).toEqual({
            batch: true,
            product: true,
            values: [
                { id: "hda2", map_over_type: null, src: "hda" },
                { id: "dce4", map_over_type: null, src: "dce" },
            ],
        });
    });

    it("match dataset collection on initial value", async () => {
        const wrapper = createTarget({
            modelValue: {
                values: [{ id: "hdca5", src: "hdca" }],
            },
            multiple: true,
            options: defaultOptions,
        });
        await wrapper.vm.$nextTick();
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(3);
        expect(nth(options, 1).classes()).toContain("g-pressed");
        expect(nth(options, 1).attributes("title")).toBe("Dataset collection");
        for (const i of [0, 1]) {
            expect(emittedArg(wrapper, "update:modelValue", i)).toEqual({
                batch: false,
                product: false,
                values: [{ id: "hdca5", map_over_type: null, src: "hdca" }],
            });
        }
        expect(wrapper.emitted("update:modelValue")).toHaveLength(2);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toBe("5: hdcaName5");
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(null);
    });

    it("renders pinned entries alongside paged options", async () => {
        // Pinned entries are forced-include items the server returned because
        // they're selected but landed outside the current page window. The
        // dropdown must show them so the user can see what's pre-selected.
        const wrapper = createTarget({
            modelValue: { values: [{ id: "hdaPinned", src: "hda" }] },
            options: { hda: defaultOptions.hda },
            pinned: {
                hda: [{ id: "hdaPinned", hid: 999, name: "OldDataset", src: "hda", keep: true, tags: [] }],
            },
        });
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(1);
        expect(nth(selectedValues, 0).text()).toContain("999: OldDataset");
    });

    describe("collection listed directly and mapped over", () => {
        // An input accepting list and list:list lists a list:list collection twice.
        const nested = { id: "hdca9", hid: 9, name: "nested", src: "hdca", tags: [] };
        const nestedOptions = { hdca: [nested, { ...nested, map_over_type: "list" }] };
        const directValue = {
            batch: false,
            product: false,
            values: [{ id: "hdca9", map_over_type: null, src: "hdca" }],
        };
        const mapOverValue = {
            batch: true,
            product: false,
            values: [{ id: "hdca9", map_over_type: "list", src: "hdca" }],
        };

        it("selecting the map-over entry emits it", async () => {
            const wrapper = createTarget({
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(directValue);
            await wrapper.vm.$nextTick();
            await openMultiselect(wrapper);
            const selectedValues = wrapper.findAll(SELECTED_VALUE);
            expect(selectedValues.length).toBe(1);
            expect(nth(selectedValues, 0).text()).toBe("9: nested");
            await openMultiselect(wrapper);
            const elements = wrapper.findAll(SELECT_OPTIONS);
            expect(elements.length).toBe(2);
            expect(nth(elements, 1).text()).toContain("9: nested (one job per list)");
            await nth(elements, 1).find("span").trigger("click");
            expect(wrapper.emitted("update:modelValue")!.length).toEqual(2);
            expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(mapOverValue);
            await wrapper.setProps({ modelValue: mapOverValue });
            await openMultiselect(wrapper);
            const reselected = wrapper.findAll(SELECTED_VALUE);
            expect(reselected.length).toBe(1);
            expect(nth(reselected, 0).text()).toContain("9: nested (one job per list)");
            expect(wrapper.emitted("update:modelValue")!.length).toEqual(2);
        });

        it("shows only the map-over entry selected for a map-over value", async () => {
            const wrapper = createTarget({
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "list" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(mapOverValue);
            await wrapper.vm.$nextTick();
            await openMultiselect(wrapper);
            const selectedValues = wrapper.findAll(SELECTED_VALUE);
            expect(selectedValues.length).toBe(1);
            expect(nth(selectedValues, 0).text()).toContain("9: nested (one job per list)");
        });

        it("resolves a value with an unlisted map-over type to the direct entry", async () => {
            const wrapper = createTarget({
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "paired" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(directValue);
            await wrapper.vm.$nextTick();
            await openMultiselect(wrapper);
            const selectedValues = wrapper.findAll(SELECTED_VALUE);
            expect(selectedValues.length).toBe(1);
            expect(nth(selectedValues, 0).text()).toBe("9: nested");
        });

        it("leaves collections on a dataset input unlabelled", async () => {
            const wrapper = createTarget({
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "list" }] },
                options: { hdca: [{ ...nested, map_over_type: "list" }] },
            });
            await wrapper.vm.$nextTick();
            await openMultiselect(wrapper);
            expect(wrapper.find(SELECTED_VALUE).text()).toBe("9: nested");
        });

        it("names what each mapped-over job receives", async () => {
            const pairs = { id: "hdca10", hid: 10, name: "pairs", src: "hdca", map_over_type: "paired" };
            const wrapper = createTarget({
                type: "data_collection",
                modelValue: null,
                optional: true,
                options: { hdca: [nested, { ...nested, map_over_type: "single_datasets" }, pairs] },
            });
            await wrapper.vm.$nextTick();
            await openMultiselect(wrapper);
            const labels = wrapper.findAll(SELECT_OPTIONS).map((element) => element.text());
            expect(labels).toEqual([
                "Nothing selected",
                "9: nested",
                "9: nested (one job per dataset)",
                "10: pairs (one job per dataset pair)",
            ]);
        });
    });

    describe("dropped collection mapped over by the server", () => {
        const dropped = { id: "hdca7", hid: 7, name: "dropped", src: "hdca", tags: [] };

        function dragCollection(wrapper: ReturnType<typeof createTarget>, collectionType: string, event: string) {
            eventStore.setDragData({
                id: "hdca7",
                hid: 7,
                name: "dropped",
                history_content_type: "dataset_collection",
                collection_type: collectionType,
            });
            dispatchEvent(wrapper, event);
        }

        it.each([
            ["a multiple dataset input", { multiple: true }, "list:list", "list", "7: dropped"],
            [
                "a collection input",
                { type: "data_collection", collectionTypes: ["list", "list:list"] },
                "list:list:list",
                "list:list",
                "7: dropped (one job per nested list)",
            ],
        ])(
            "appears once on %s after the server lists it",
            async (_, targetProps, collectionType, mapOverType, label) => {
                const wrapper = createTarget({ ...targetProps, modelValue: null, options: { hdca: [] } });
                dragCollection(wrapper, collectionType, "dragenter");
                dragCollection(wrapper, collectionType, "drop");
                await wrapper.setProps({ modelValue: emittedArg(wrapper, "update:modelValue", -1) });
                await wrapper.setProps({ options: { hdca: [{ ...dropped, map_over_type: mapOverType }] } });
                await openMultiselect(wrapper);
                const labels = wrapper.findAll(SELECT_OPTIONS).map((element) => element.text());
                expect(labels).toEqual([label]);
                expect(emittedArg(wrapper, "update:modelValue", -1)).toEqual({
                    batch: true,
                    product: false,
                    values: [{ id: "hdca7", src: "hdca", map_over_type: mapOverType }],
                });
            },
        );

        it("selects the listed entry on drop and warns when it is dragged again", async () => {
            const wrapper = createTarget({
                modelValue: null,
                multiple: true,
                options: { hdca: [{ ...dropped, map_over_type: "list" }] },
            });
            dragCollection(wrapper, "list:list", "dragenter");
            dragCollection(wrapper, "list:list", "drop");
            const value = emittedArg(wrapper, "update:modelValue", -1);
            expect(value).toEqual({
                batch: true,
                product: false,
                values: [{ id: "hdca7", src: "hdca", map_over_type: "list" }],
            });
            await wrapper.setProps({ modelValue: value });
            dragCollection(wrapper, "list:list", "dragenter");
            expect(emittedArg(wrapper, "alert", -1)).toBe("dropped is already selected.");
        });
    });

    it("lists keep-options latest first and replaces page entries with the same id", async () => {
        const keep = (id: string, hid: number, name: string) => ({ id, hid, name, src: "hda", keep: true, tags: [] });
        const wrapper = createTarget({
            modelValue: {
                values: [
                    { id: "pinned1", src: "hda" },
                    { id: "hidden1", src: "hda" },
                    { id: "hidden2", src: "hda" },
                ],
            },
            multiple: true,
            options: {
                hda: [
                    ...[1, 2, 3, 4].map((hid) => ({ id: `hda${hid}`, hid, name: `hdaName${hid}`, src: "hda" })),
                    keep("hidden1", 7, "(hidden) hiddenName1"),
                    keep("hda2", 2, "(hidden) hdaName2"),
                    keep("hidden2", 8, "(hidden) hiddenName2"),
                ],
            },
            pinned: { hda: [keep("pinned1", 900, "PinnedName")] },
        });
        await openMultiselect(wrapper);
        const labels = wrapper.findAll(SELECT_OPTIONS).map((option) => option.text());
        expect(labels).toEqual([
            "8: (hidden) hiddenName2",
            "7: (hidden) hiddenName1",
            "900: PinnedName",
            "1: hdaName1",
            "2: (hidden) hdaName2",
            "3: hdaName3",
            "4: hdaName4",
        ]);
        const selectedValues = wrapper.findAll(SELECTED_VALUE).map((option) => option.text());
        expect(selectedValues).toEqual(["8: (hidden) hiddenName2", "7: (hidden) hiddenName1", "900: PinnedName"]);
    });

    it("tagging filter", async () => {
        const wrapper_0 = createTarget({
            tag: "tag1",
            options: defaultOptions,
        });
        await openMultiselect(wrapper_0);
        const select_0 = wrapper_0.findAll(SELECT_OPTIONS);
        expect(select_0.length).toBe(4);
        expect(nth(select_0, 2).text()).toContain("1: hdaName1");
        expect(nth(select_0, 3).text()).toContain("2: hdaName2");
        const wrapper_1 = createTarget({
            tag: "tag2",
            options: defaultOptions,
        });
        await openMultiselect(wrapper_1);
        const select_1 = wrapper_1.findAll(SELECT_OPTIONS);
        expect(select_1.length).toBe(4);
        expect(nth(select_1, 2).text()).toContain("2: hdaName2");
        expect(nth(select_1, 3).text()).toContain("3: hdaName3");
        const wrapper_2 = createTarget({
            tag: "tag3",
            options: defaultOptions,
        });
        await openMultiselect(wrapper_2);
        const select_2 = wrapper_2.findAll(SELECT_OPTIONS);
        expect(select_2.length).toBe(3);
        expect(nth(select_2, 2).text()).toContain("3: hdaName3");
    });

    it("drops a created collection from the selection and options once its import fails", async () => {
        const CollectionCreatorIndexStub = {
            emits: ["created-collection", "failed-collection"],
            setup(_props: unknown, { emit, expose }: SetupContext) {
                expose({ redrawCreator: () => {} });
                return () =>
                    h("div", [
                        h("button", {
                            class: "stub-created",
                            onClick: () => emit("created-collection", { id: "importing", name: "my sheet" }),
                        }),
                        h("button", { class: "stub-failed", onClick: () => emit("failed-collection", "importing") }),
                    ]);
            },
        };
        const wrapper = createTarget(
            {
                modelValue: null,
                optional: true,
                options: { hdca: [{ id: "hdca5", hid: 5, name: "hdcaName5", src: "hdca" }] },
                type: "data_collection",
                collectionTypes: ["sample_sheet"],
                workflowRun: true,
            },
            { CollectionCreatorIndex: CollectionCreatorIndexStub },
        );
        useHistoryStore().setHistory(getFakeHistorySummary({ id: "history-1" }));
        await wrapper.find('[data-description="upload"]').trigger("click");

        await wrapper.find(".stub-created").trigger("click");
        const selected = emittedArg(wrapper, "update:modelValue", -1);
        expect(selected).toEqual({
            batch: false,
            product: false,
            values: [expect.objectContaining({ id: "importing" })],
        });
        await wrapper.setProps({ modelValue: selected });

        await wrapper.find(".stub-failed").trigger("click");

        expect(emittedArg(wrapper, "update:modelValue", -1)).toEqual(null);
        await wrapper.setProps({ modelValue: null });
        await openMultiselect(wrapper);
        const optionTexts = wrapper.findAll(SELECT_OPTIONS).map((option) => option.text());
        expect(optionTexts).toEqual(["Nothing selected", "5: hdcaName5"]);
    });
});

describe("FormData batch hint", () => {
    const BATCH_INFO = ".info.text-info";
    const MAPPED_OVER = /^The supplied input will be .*mapped over this tool\.$/;
    const MAPPED_OVER_PER_DATASET = /^The supplied input will be .*mapped over this tool: one job per dataset\.$/;
    const MAPPED_OVER_PER_PAIR = /^The supplied input will be .*mapped over this tool: one job per dataset pair\.$/;

    function batchInfoText(wrapper: ReturnType<typeof createTarget>) {
        const info = wrapper.find(BATCH_INFO);
        expect(info.exists()).toBe(true);
        return info.text().replace(/\s+/g, " ");
    }

    it("shows mapped over info for a collection selected on a data input", async () => {
        const wrapper = createTarget({
            modelValue: { values: [{ id: "hdca5", src: "hdca" }] },
            options: defaultOptions,
        });
        await wrapper.vm.$nextTick();
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_DATASET);
    });

    it("shows no batch info for a single dataset on a data input", async () => {
        const wrapper = createTarget({
            modelValue: { values: [{ id: "hda1", src: "hda" }] },
            options: defaultOptions,
        });
        await wrapper.vm.$nextTick();
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows batch mode info for multiple datasets on a data input", async () => {
        const wrapper = createTarget({
            modelValue: null,
            options: defaultOptions,
        });
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(wrapper.find(BATCH_INFO).text()).toBe(
            "This is a batch mode input field. Individual jobs will be triggered for each dataset.",
        );
    });

    it("shows no batch info for a collection directly selected on a collection input", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            modelValue: { values: [{ id: "hdca5", src: "hdca" }] },
            options: defaultOptions,
        });
        await wrapper.vm.$nextTick();
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    const pairedOptions = {
        hdca: [
            {
                id: "hdca7",
                hid: 7,
                name: "listPaired",
                src: "hdca",
                collection_type: "list:paired",
                map_over_type: "paired",
            },
            { id: "hdca8", hid: 8, name: "pair", src: "hdca", collection_type: "paired" },
        ],
    };

    it("shows no batch info for multiple directly selected collections", async () => {
        const wrapper = createTarget({
            multiple: true,
            modelValue: { values: [{ id: "hdca8", src: "hdca" }] },
            options: pairedOptions,
        });
        await wrapper.vm.$nextTick();
        expect(wrapper.find(".g-pressed").attributes("title")).toBe("Dataset collection");
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows mapped over info for a nested collection mapped over a collection input", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca7", src: "hdca" }] },
            options: pairedOptions,
        });
        await wrapper.vm.$nextTick();
        expect((emittedArg(wrapper, "update:modelValue") as { batch: boolean }).batch).toBe(true);
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
        expect(wrapper.find("input[type='checkbox']").exists()).toBeFalsy();
    });

    it("shows no mapped over info for a nested collection in a workflow run form", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            flavor: "module",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca7", src: "hdca" }] },
            options: pairedOptions,
        });
        await wrapper.vm.$nextTick();
        expect((emittedArg(wrapper, "update:modelValue") as { batch: boolean }).batch).toBe(true);
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("toggles mapped over info when switching collection input selection", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca8", src: "hdca" }] },
            options: pairedOptions,
        });
        await wrapper.vm.$nextTick();
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
        await wrapper.setProps({ modelValue: { values: [{ id: "hdca7", src: "hdca" }] } });
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
        await wrapper.setProps({ modelValue: { values: [{ id: "hdca8", src: "hdca" }] } });
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows mapped over info for a dropped nested collection on a collection input", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            collectionTypes: ["paired"],
            modelValue: null,
            optional: true,
            options: pairedOptions,
        });
        eventStore.setDragData({
            id: "hdca9",
            hid: 9,
            name: "droppedListPaired",
            history_content_type: "dataset_collection",
            collection_type: "list:paired",
        });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        const emitted = emittedArg(wrapper, "update:modelValue", -1);
        expect(emitted).toEqual({
            batch: true,
            product: false,
            values: [{ id: "hdca9", map_over_type: "paired", src: "hdca" }],
        });
        await wrapper.setProps({ modelValue: emitted });
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
    });

    it("shows mapped over info when any of multiple selected collections maps over", async () => {
        const wrapper = createTarget({
            multiple: true,
            modelValue: {
                values: [
                    { id: "hdca8", src: "hdca" },
                    { id: "hdca7", src: "hdca" },
                ],
            },
            options: pairedOptions,
        });
        await wrapper.vm.$nextTick();
        expect(wrapper.find(".g-pressed").attributes("title")).toBe("Dataset collection");
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER);
    });

    it("names dataset as the job unit for a collection mapped over as single datasets", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            collectionTypes: ["paired_or_unpaired"],
            modelValue: { values: [{ id: "hdca10", src: "hdca" }] },
            options: {
                hdca: [
                    {
                        id: "hdca10",
                        hid: 10,
                        name: "list",
                        src: "hdca",
                        collection_type: "list",
                        map_over_type: "single_datasets",
                    },
                ],
            },
        });
        await wrapper.vm.$nextTick();
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_DATASET);
    });

    it("names the raw type as the job unit for a collection type without a label", async () => {
        const wrapper = createTarget({
            type: "data_collection",
            collectionTypes: ["paired_or_unpaired"],
            modelValue: { values: [{ id: "hdca12", src: "hdca" }] },
            options: {
                hdca: [
                    {
                        id: "hdca12",
                        hid: 12,
                        name: "mixedList",
                        src: "hdca",
                        collection_type: "list:paired_or_unpaired",
                        map_over_type: "paired_or_unpaired",
                    },
                ],
            },
        });
        await wrapper.vm.$nextTick();
        expect(batchInfoText(wrapper)).toMatch(
            /^The supplied input will be .*mapped over this tool: one job per paired_or_unpaired collection\.$/,
        );
        expect(wrapper.find(`${BATCH_INFO} code`).text()).toBe("paired_or_unpaired");
    });

    it.each([
        ["single_datasets", "dataset"],
        ["paired", "dataset pair"],
        ["list:list", "nested list"],
    ])("names the same job unit in the selected %s row and the hint", async (mapOverType, unit) => {
        const wrapper = createTarget({
            type: "data_collection",
            modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: mapOverType }] },
            options: { hdca: [{ id: "hdca9", hid: 9, name: "samples", src: "hdca", map_over_type: mapOverType }] },
        });
        await wrapper.vm.$nextTick();
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toBe(`9: samples (one job per ${unit})`);
        expect(batchInfoText(wrapper)).toMatch(new RegExp(`mapped over this tool: one job per ${unit}\\.$`));
    });

    it("names no job unit when several selected collections map over", async () => {
        const wrapper = createTarget({
            multiple: true,
            modelValue: {
                values: [
                    { id: "hdca7", src: "hdca" },
                    { id: "hdca11", src: "hdca" },
                ],
            },
            options: {
                hdca: [
                    ...pairedOptions.hdca,
                    {
                        id: "hdca11",
                        hid: 11,
                        name: "listPaired2",
                        src: "hdca",
                        collection_type: "list:paired",
                        map_over_type: "paired",
                    },
                ],
            },
        });
        await wrapper.vm.$nextTick();
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER);
    });
});

describe("FormData sample sheet column summary", () => {
    beforeEach(() => {
        server.use(
            http.get("/api/dataset_collections/{hdca_id}", ({ response }) => {
                return response(200).json({} as never);
            }),
        );
    });

    const sampleSheetOption = { id: "hdca1", hid: 1, name: "samples", src: "hdca", tags: [] };

    function summaryFor(collectionTypes: string[], value: Record<string, unknown>) {
        const wrapper = createTarget({
            value: { values: [value] },
            options: { hdca: [{ ...sampleSheetOption, map_over_type: value.map_over_type }] },
            type: "data_collection",
            collectionTypes,
        });
        return wrapper.findComponent(FormDataSampleSheetSummary);
    }

    it("summarizes a sample sheet selected for a sample sheet input", () => {
        const summary = summaryFor(["sample_sheet:paired"], { id: "hdca1", src: "hdca" });
        expect(summary.exists()).toBe(true);
        expect(summary.props("collectionId")).toBe("hdca1");
    });

    it("leaves out a collection mapped over a sample sheet input", () => {
        const summary = summaryFor(["sample_sheet"], { id: "hdca1", src: "hdca", map_over_type: "list" });
        expect(summary.exists()).toBe(false);
    });

    it("leaves out collections selected for other inputs", () => {
        const summary = summaryFor(["list:paired"], { id: "hdca1", src: "hdca" });
        expect(summary.exists()).toBe(false);
    });
});
