import "@tests/vitest/mockHelpPopovers";
import "@/composables/__mocks__/filter";

import { composeStories } from "@storybook/vue3-vite";
import { getFakeHistorySummary } from "@tests/test-data";
import { dispatchEvent, emittedArg, nth } from "@tests/vitest/helpers";
import { type StoryOf, useStoryMount } from "@tests/vitest/stories";
import { flushPromises } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { h, nextTick, type SetupContext } from "vue";

import type { SampleSheetColumnDefinition } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { type EventData, useEventStore } from "@/stores/eventStore";
import { useHistoryStore } from "@/stores/historyStore";

import * as FormDataStories from "./FormData.stories";

import FormData from "./FormData.vue";
import FormDataSampleSheetSummary from "./FormDataSampleSheetSummary.vue";

vi.mock("@/composables/filter");

const stories = composeStories(FormDataStories);
const mountStory = useStoryMount();
const { server, http } = useServerMock();

const SELECT_OPTIONS = ".multiselect__element";
const SELECTED_VALUE = ".multiselect__option--selected";

/** Mounts a story; returns FormData's wrapper plus a way to change its props as its parent would. */
function mountFormData(
    story: StoryOf<typeof stories>,
    args: Record<string, unknown> = {},
    stubs: Record<string, unknown> = {},
) {
    const root = mountStory(story, {
        props: { vModel: false, ...args },
        stubs: { FontAwesomeIcon: true, ...stubs },
    });
    const parent = root.findComponent(FormDataStories.FormDataWithModel);
    return {
        wrapper: root.findComponent(FormData),
        eventStore: useEventStore(),
        async setProps(props: Record<string, unknown>) {
            (parent.vm as unknown as { setProps: (props: Record<string, unknown>) => void }).setProps(props);
            await nextTick();
        },
    };
}

type FormDataWrapper = ReturnType<typeof mountFormData>["wrapper"];

/** The value FormData emits for these [src, id, map_over_type?] selections. */
function inputValue(selections: Array<[string, string, string?]>, { batch = false, product = false } = {}) {
    return {
        batch,
        product,
        values: selections.map(([src, id, mapOverType = null]) => ({ id, map_over_type: mapOverType, src })),
    };
}

// vue-multiselect only renders its option list (and thus SELECT_OPTIONS /
// SELECTED_VALUE) while its dropdown is open, so tests need to open it
// before reading those. Selecting a new value in single-select mode closes
// the dropdown again, so callers re-open as needed between assertions.
async function openMultiselect(wrapper: FormDataWrapper) {
    if (!wrapper.find(".multiselect__content-wrapper").exists()) {
        await wrapper.find(".multiselect__select").trigger("mousedown");
    }
}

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
    const { wrapper, eventStore } = mountFormData(stories.SingleDataset, {
        modelValue: null,
        options: { hdca: [] },
        type: "data_collection",
        collectionTypes,
        ...props,
    });
    await nextTick();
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

async function selectedTexts(wrapper: FormDataWrapper) {
    await nextTick();
    await openMultiselect(wrapper);
    return wrapper.findAll(SELECTED_VALUE).map((selected) => selected.text());
}

describe("FormData", () => {
    it("regular data", async () => {
        const { wrapper, setProps } = mountFormData(stories.SingleDataset);
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(4);
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(nth(options, 0).attributes("title")).toBe("Single dataset");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(inputValue([["dce", "dce4"]]));
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("dceName4 (as dataset)");
        await setProps({ modelValue: inputValue([["dce", "dce4"]]) });
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await setProps({ modelValue: { values: [{ id: "hda2", src: "hda" }] } });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("2: hdaName2");
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        const elements_0 = wrapper.findAll(SELECT_OPTIONS);
        expect(elements_0.length).toEqual(6);
        await nth(elements_0, 2).find("span").trigger("click");
        expect(wrapper.emitted("update:modelValue")).toHaveLength(2);
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(inputValue([["hda", "hda1"]]));
        await setProps({ modelValue: inputValue([["hda", "hda4"]]) });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toContain("4: hdaName4");
    });

    it("optional dataset", async () => {
        const { wrapper } = mountFormData(stories.OptionalDataset);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(null);
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toEqual("Nothing selected");
        expect(wrapper.findAll(SELECT_OPTIONS).length).toBe(7);
    });

    it("lets a required input with a default file start empty", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            modelValue: null,
            optional: false,
            defaultLocation: "https://example.org/reference.tsv",
        });
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toEqual("Use default file");
    });

    it("names the collection type in the no-options alert", () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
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
        const { wrapper } = mountFormData(stories.NoDatasetsInWorkflowRun);
        const alert = wrapper.find(".form-data-no-options-alert");
        expect(alert.exists()).toBe(true);
        expect(alert.text()).toBe("No datasets available");

        // The alert keeps the aligned styling outside of workflow runs too.
        const toolForm = mountFormData(stories.NoDatasetsInWorkflowRun, { workflowRun: false });
        expect(toolForm.wrapper.find(".form-data-no-options-alert").exists()).toBe(true);
    });

    it("puts the buttons of a workflow run column select in a toolbar above the list", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            type: "data",
            multiple: true,
            modelValue: null,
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
        const { wrapper: toolForm } = mountFormData(stories.SingleDataset, {
            type: "data",
            multiple: true,
            modelValue: null,
        });
        await flushPromises();
        await toolForm.find(".select-preference-switch").trigger("click");
        expect(toolForm.find(".form-data-field-toolbar").exists()).toBe(false);
        expect(toolForm.find(".form-data-context-toolbar").exists()).toBe(false);

        const { wrapper: simpleSelect } = mountFormData(stories.SingleDataset, {
            type: "data",
            modelValue: null,
            workflowRun: true,
        });
        await simpleSelect.vm.$nextTick();
        expect(simpleSelect.find(".form-data-field-toolbar").exists()).toBe(false);
        expect(simpleSelect.find(".form-data-context-toolbar").exists()).toBe(false);
    });

    it("multiple datasets", async () => {
        const { wrapper, setProps } = mountFormData(stories.MultipleDatasets);
        const bothSelected = inputValue([
            ["hda", "hda2"],
            ["hda", "hda3"],
        ]);
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(3);
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(nth(options, 0).attributes("title")).toBe("Multiple datasets");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(bothSelected);
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.length).toBe(2);
        expect(nth(selectedValues, 0).text()).toContain("2: hdaName2");
        expect(nth(selectedValues, 1).text()).toContain("3: hdaName3");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(bothSelected);
        await nth(selectedValues, 0).trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(inputValue([["hda", "hda3"]]));
        await setProps({ modelValue: inputValue([["hda", "hda3"]]) });
        await nth(selectedValues, 1).trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(inputValue([["hda", "hda3"]]));
        await setProps({ modelValue: inputValue([["hda", "hda3"]]) });
        expect(wrapper.emitted("update:modelValue")).toHaveLength(3);
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(null);
    });

    it("properly sorts multiple datasets", async () => {
        const { wrapper } = mountFormData(stories.MultipleDatasetsSelectedOutOfOrder);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        // the values in the multiselect are sorted by hid ASC
        expect(selectedValues.map((selected) => selected.text())).toEqual([
            expect.stringContaining("1: hdaName1"),
            expect.stringContaining("2: hdaName2"),
            expect.stringContaining("3: hdaName3"),
        ]);
        await nth(selectedValues, 0).trigger("click");
        // the values in the emitted input are sorted by hid ASC
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(
            inputValue([
                ["hda", "hda2"],
                ["hda", "hda3"],
            ]),
        );
    });

    it("sorts mixed dces and hdas", async () => {
        const { wrapper } = mountFormData(stories.MultipleDatasetsAndElementsIntermixed);
        await openMultiselect(wrapper);
        const selectedValues = wrapper.findAll(SELECTED_VALUE);
        expect(selectedValues.map((selected) => selected.text())).toEqual([
            expect.stringContaining("dceName4 (as dataset)"),
            expect.stringContaining("dceName3 (as dataset)"),
            expect.stringContaining("dceName2 (as dataset)"),
            expect.stringContaining("1: hdaName1"),
            expect.stringContaining("2: hdaName2"),
        ]);
        await nth(selectedValues, 0).trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(
            inputValue([
                ["hda", "hda1"],
                ["dce", "dce2"],
                ["hda", "hda2"],
                ["dce", "dce3"],
            ]),
        );
    });

    it("dataset collection as hda", async () => {
        const { wrapper } = mountFormData(stories.CollectionElementThatIsADataset);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(inputValue([["dce", "dce1"]]));
        expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("dceName1 (as dataset)")]);
    });

    it("dataset collection element as hdca without map_over_type", async () => {
        const { wrapper } = mountFormData(stories.CollectionElementThatIsACollection);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(inputValue([["dce", "dce2"]], { batch: true }));
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("dceName2 (as dataset collection)")]);
    });

    it("dataset collection element as hdca mapped to batch field", async () => {
        const { wrapper } = mountFormData(stories.CollectionElementMappedOver);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(
            inputValue([["dce", "dce3", "mapOverType"]], { batch: true }),
        );
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("dceName3 (as dataset collection)")]);
    });

    it("dataset collection element as hdca mapped to non-batch field", async () => {
        const { wrapper } = mountFormData(stories.CollectionElementMappedOverOnCollectionInput);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(
            inputValue([["dce", "dce3", "mapOverType"]], { batch: true }),
        );
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("dceName3 (as dataset collection)")]);
    });

    it("dataset collection mapped to non-batch field", async () => {
        const { wrapper } = mountFormData(stories.CollectionOnCollectionInput);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(inputValue([["hdca", "hdca5"]]));
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("5: hdcaName5")]);
    });

    it("multiple dataset collection elements (as hdas)", async () => {
        const { wrapper } = mountFormData(stories.TwoCollectionElementsThatAreDatasets);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(
            inputValue(
                [
                    ["dce", "dce1"],
                    ["dce", "dce4"],
                ],
                { batch: true },
            ),
        );
    });

    it("dropping values", async () => {
        const { wrapper, eventStore } = mountFormData(stories.SingleDataset);
        eventStore.setDragData({ id: "hdca4", history_content_type: "dataset_collection" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(inputValue([["hdca", "hdca4"]], { batch: true }));
        eventStore.setDragData({ id: "hda2", history_content_type: "dataset" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(inputValue([["hda", "hda2"]]));
    });

    it("rejects hda on collection input", async () => {
        const { wrapper, eventStore } = mountFormData(stories.EmptyCollectionInput);
        eventStore.setDragData({ id: "whatever", history_content_type: "dataset" });
        dispatchEvent(wrapper, "dragenter");
        dispatchEvent(wrapper, "drop");
        expect(emittedArg(wrapper, "alert")).toEqual("dataset is not a valid input for dataset collection parameter.");
    });

    it("rejects paired collection on list collection input", async () => {
        const { wrapper, eventStore } = mountFormData(stories.EmptyListCollectionInput);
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
        const { wrapper, eventStore } = mountFormData(stories.EmptyListCollectionInput);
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
            const { wrapper, eventStore, setProps } = mountFormData(stories.SingleDataset, {
                modelValue: null,
                options: { hdca: [] },
                type: "data_collection",
                collectionTypes: ["list"],
            });
            await nextTick();
            eventStore.setDragData(droppedCollectionElement("list:list"));
            dispatchEvent(wrapper, "dragenter");
            dispatchEvent(wrapper, "drop");
            const dropped = emittedArg(wrapper, "update:modelValue", -1);
            // the server lists the selected element without its map-over type
            await setProps({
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
        const { wrapper, setProps } = mountFormData(stories.InWorkflowEditor);
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(inputValue([["dce", "dce4"]]));
        expect(wrapper.find("input[type='checkbox']").exists()).toBeFalsy();
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual(null);
        await openMultiselect(wrapper);
        const elements_0 = wrapper.findAll(SELECT_OPTIONS);
        expect(elements_0.length).toEqual(6);
        await nth(elements_0, 3).find("span").trigger("click");
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(inputValue([["hda", "hda2"]], { batch: true }));
        await setProps({ modelValue: inputValue([["hda", "hda2"]], { batch: true }) });
        await nth(elements_0, 0).find("span").trigger("click");
        const linked = inputValue(
            [
                ["hda", "hda2"],
                ["dce", "dce4"],
            ],
            { batch: true },
        );
        expect(emittedArg(wrapper, "update:modelValue", 3)).toEqual(linked);
        await setProps({ modelValue: linked });
        const checkLinked = wrapper.find("input[type='checkbox']");
        expect(wrapper.find(".g-switch .g-checkbox-label").text()).toBe(
            "Linked:Datasets will be run in matched order with other datasets.",
        );
        expect((checkLinked.element as HTMLInputElement).checked).toBeTruthy();
        await checkLinked.setValue(false);
        expect(wrapper.find(".g-switch .g-checkbox-label").text()).toBe(
            "Unlinked:Dataset will be run against *all* other datasets.",
        );
        expect(emittedArg(wrapper, "update:modelValue", 4)).toEqual({ ...linked, product: true });
    });

    it("match dataset collection on initial value", async () => {
        const { wrapper } = mountFormData(stories.CollectionOnMultipleDatasetsInput);
        await nextTick();
        const options = wrapper.find(".g-button-group").findAll("button");
        expect(options.length).toBe(3);
        expect(nth(options, 1).classes()).toContain("g-pressed");
        expect(nth(options, 1).attributes("title")).toBe("Dataset collection");
        for (const i of [0, 1]) {
            expect(emittedArg(wrapper, "update:modelValue", i)).toEqual(inputValue([["hdca", "hdca5"]]));
        }
        expect(wrapper.emitted("update:modelValue")).toHaveLength(2);
        expect(await selectedTexts(wrapper)).toEqual(["5: hdcaName5"]);
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(nth(options, 0).classes()).toContain("g-pressed");
        expect(emittedArg(wrapper, "update:modelValue", 2)).toEqual(null);
    });

    it("renders pinned entries alongside paged options", async () => {
        // Pinned entries are forced-include items the server returned because
        // they're selected but landed outside the current page window. The
        // dropdown must show them so the user can see what's pre-selected.
        const { wrapper } = mountFormData(stories.PinnedSelectionOutsideCurrentPage);
        expect(await selectedTexts(wrapper)).toEqual([expect.stringContaining("999: OldDataset")]);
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
            const { wrapper, setProps } = mountFormData(stories.SingleDataset, {
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(directValue);
            await nextTick();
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
            await setProps({ modelValue: mapOverValue });
            await openMultiselect(wrapper);
            const reselected = wrapper.findAll(SELECTED_VALUE);
            expect(reselected.length).toBe(1);
            expect(nth(reselected, 0).text()).toContain("9: nested (one job per list)");
            expect(wrapper.emitted("update:modelValue")!.length).toEqual(2);
        });

        it("shows only the map-over entry selected for a map-over value", async () => {
            const { wrapper } = mountFormData(stories.SingleDataset, {
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "list" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(mapOverValue);
            await nextTick();
            await openMultiselect(wrapper);
            const selectedValues = wrapper.findAll(SELECTED_VALUE);
            expect(selectedValues.length).toBe(1);
            expect(nth(selectedValues, 0).text()).toContain("9: nested (one job per list)");
        });

        it("resolves a value with an unlisted map-over type to the direct entry", async () => {
            const { wrapper } = mountFormData(stories.SingleDataset, {
                type: "data_collection",
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "paired" }] },
                options: nestedOptions,
            });
            expect(emittedArg(wrapper, "update:modelValue", 0)).toEqual(directValue);
            await nextTick();
            await openMultiselect(wrapper);
            const selectedValues = wrapper.findAll(SELECTED_VALUE);
            expect(selectedValues.length).toBe(1);
            expect(nth(selectedValues, 0).text()).toBe("9: nested");
        });

        it("leaves collections on a dataset input unlabelled", async () => {
            const { wrapper } = mountFormData(stories.SingleDataset, {
                modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: "list" }] },
                options: { hdca: [{ ...nested, map_over_type: "list" }] },
            });
            await nextTick();
            await openMultiselect(wrapper);
            expect(wrapper.find(SELECTED_VALUE).text()).toBe("9: nested");
        });

        it("names what each mapped-over job receives", async () => {
            const pairs = { id: "hdca10", hid: 10, name: "pairs", src: "hdca", map_over_type: "paired" };
            const { wrapper } = mountFormData(stories.SingleDataset, {
                type: "data_collection",
                modelValue: null,
                optional: true,
                options: { hdca: [nested, { ...nested, map_over_type: "single_datasets" }, pairs] },
            });
            await nextTick();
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

        function dragCollection(wrapper: FormDataWrapper, collectionType: string, event: string) {
            useEventStore().setDragData({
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
                const { wrapper, setProps } = mountFormData(stories.SingleDataset, {
                    ...targetProps,
                    modelValue: null,
                    options: { hdca: [] },
                });
                dragCollection(wrapper, collectionType, "dragenter");
                dragCollection(wrapper, collectionType, "drop");
                await setProps({ modelValue: emittedArg(wrapper, "update:modelValue", -1) });
                await setProps({ options: { hdca: [{ ...dropped, map_over_type: mapOverType }] } });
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
            const { wrapper, setProps } = mountFormData(stories.SingleDataset, {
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
            await setProps({ modelValue: value });
            dragCollection(wrapper, "list:list", "dragenter");
            expect(emittedArg(wrapper, "alert", -1)).toBe("dropped is already selected.");
        });
    });

    it.each([
        ["tag1", ["1: hdaName1", "2: hdaName2"]],
        ["tag2", ["2: hdaName2", "3: hdaName3"]],
        ["tag3", ["3: hdaName3"]],
    ])("tagging filter %s", async (tag, taggedDatasets) => {
        const { wrapper } = mountFormData(stories.FilteredByTag, { tag });
        await openMultiselect(wrapper);
        const options = wrapper.findAll(SELECT_OPTIONS);
        expect(options.length).toBe(2 + taggedDatasets.length);
        taggedDatasets.forEach((name, i) => expect(nth(options, 2 + i).text()).toContain(name));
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
        const { wrapper, setProps } = mountFormData(
            stories.SingleDataset,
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
        await setProps({ modelValue: selected });

        await wrapper.find(".stub-failed").trigger("click");

        expect(emittedArg(wrapper, "update:modelValue", -1)).toEqual(null);
        await setProps({ modelValue: null });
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

    function batchInfoText(wrapper: FormDataWrapper) {
        const info = wrapper.find(BATCH_INFO);
        expect(info.exists()).toBe(true);
        return info.text().replace(/\s+/g, " ");
    }

    it("shows mapped over info for a collection selected on a data input", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            modelValue: { values: [{ id: "hdca5", src: "hdca" }] },
            options: FormDataStories.default.args.options,
        });
        await nextTick();
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_DATASET);
    });

    it("shows no batch info for a single dataset on a data input", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            modelValue: { values: [{ id: "hda1", src: "hda" }] },
            options: FormDataStories.default.args.options,
        });
        await nextTick();
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows batch mode info for multiple datasets on a data input", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            modelValue: null,
            options: FormDataStories.default.args.options,
        });
        await wrapper.find("[title='Multiple datasets']").trigger("click");
        expect(wrapper.find(BATCH_INFO).text()).toBe(
            "This is a batch mode input field. Individual jobs will be triggered for each dataset.",
        );
    });

    it("shows no batch info for a collection directly selected on a collection input", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            type: "data_collection",
            modelValue: { values: [{ id: "hdca5", src: "hdca" }] },
            options: FormDataStories.default.args.options,
        });
        await nextTick();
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
        const { wrapper } = mountFormData(stories.SingleDataset, {
            multiple: true,
            modelValue: { values: [{ id: "hdca8", src: "hdca" }] },
            options: pairedOptions,
        });
        await nextTick();
        expect(wrapper.find(".g-pressed").attributes("title")).toBe("Dataset collection");
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows mapped over info for a nested collection mapped over a collection input", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            type: "data_collection",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca7", src: "hdca" }] },
            options: pairedOptions,
        });
        await nextTick();
        expect((emittedArg(wrapper, "update:modelValue") as { batch: boolean }).batch).toBe(true);
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
        expect(wrapper.find("input[type='checkbox']").exists()).toBeFalsy();
    });

    it("shows no mapped over info for a nested collection in a workflow run form", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            type: "data_collection",
            flavor: "module",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca7", src: "hdca" }] },
            options: pairedOptions,
        });
        await nextTick();
        expect((emittedArg(wrapper, "update:modelValue") as { batch: boolean }).batch).toBe(true);
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("toggles mapped over info when switching collection input selection", async () => {
        const { wrapper, setProps } = mountFormData(stories.SingleDataset, {
            type: "data_collection",
            collectionTypes: ["paired"],
            modelValue: { values: [{ id: "hdca8", src: "hdca" }] },
            options: pairedOptions,
        });
        await nextTick();
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
        await setProps({ modelValue: { values: [{ id: "hdca7", src: "hdca" }] } });
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
        await setProps({ modelValue: { values: [{ id: "hdca8", src: "hdca" }] } });
        expect(wrapper.find(BATCH_INFO).exists()).toBeFalsy();
    });

    it("shows mapped over info for a dropped nested collection on a collection input", async () => {
        const { wrapper, eventStore, setProps } = mountFormData(stories.SingleDataset, {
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
        await setProps({ modelValue: emitted });
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_PAIR);
    });

    it("shows mapped over info when any of multiple selected collections maps over", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
            multiple: true,
            modelValue: {
                values: [
                    { id: "hdca8", src: "hdca" },
                    { id: "hdca7", src: "hdca" },
                ],
            },
            options: pairedOptions,
        });
        await nextTick();
        expect(wrapper.find(".g-pressed").attributes("title")).toBe("Dataset collection");
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER);
    });

    it("names dataset as the job unit for a collection mapped over as single datasets", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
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
        await nextTick();
        expect(batchInfoText(wrapper)).toMatch(MAPPED_OVER_PER_DATASET);
    });

    it("names the raw type as the job unit for a collection type without a label", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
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
        await nextTick();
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
        const { wrapper } = mountFormData(stories.SingleDataset, {
            type: "data_collection",
            modelValue: { values: [{ id: "hdca9", src: "hdca", map_over_type: mapOverType }] },
            options: { hdca: [{ id: "hdca9", hid: 9, name: "samples", src: "hdca", map_over_type: mapOverType }] },
        });
        await nextTick();
        await openMultiselect(wrapper);
        expect(wrapper.find(SELECTED_VALUE).text()).toBe(`9: samples (one job per ${unit})`);
        expect(batchInfoText(wrapper)).toMatch(new RegExp(`mapped over this tool: one job per ${unit}\\.$`));
    });

    it("names no job unit when several selected collections map over", async () => {
        const { wrapper } = mountFormData(stories.SingleDataset, {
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
        await nextTick();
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
        const { wrapper } = mountFormData(stories.SingleDataset, {
            modelValue: { values: [value] },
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
