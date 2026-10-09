import { createTestingPinia } from "@pinia/testing";
import { deferred } from "@tests/vitest/deferred";
import { createTestRouter, emittedArg, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import * as datasetCollectionsApi from "@/api/datasetCollections";
import * as datasetsApi from "@/api/datasets";
import { updateContentFields } from "@/components/History/model/queries";
import { Toast } from "@/composables/toast";

import ContentItem from "./ContentItem.vue";
import ContentOptions from "./ContentOptions.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

vi.mock("@/components/History/model/queries");
vi.mock("@/composables/toast");

const { server, http } = useServerMock();

afterEach(() => vi.restoreAllMocks());
enableAutoUnmount(afterEach);

vi.mock("vue-router", async (importOriginal) => ({
    ...(await importOriginal()),
    useRoute: vi.fn(() => ({})),
    useRouter: vi.fn(() => ({})),
}));

function makeItem(overrides = {}) {
    return {
        id: "item_id",
        history_id: "history_id",
        history_content_type: "dataset",
        some_data: "some_data",
        tags: ["tag1", "tag2", "tag3"],
        deleted: false,
        visible: true,
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(updateContentFields)
        .mockReset()
        .mockImplementation(async (content, fields) => ({ ...content, ...fields }));
});

function mountContentItem(item = makeItem()) {
    const localVue = getLocalVue();
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    const router = createTestRouter();
    server.use(
        http.get("/api/object_stores", ({ response }) => {
            return response(200).json([]);
        }),

        http.get("/api/datasets/{dataset_id}", ({ response }) => {
            // We need to use untyped here because this endpoint is not
            // described in the OpenAPI spec due to its complexity for now.
            return response.untyped(HttpResponse.json(makeItem()));
        }),
    );

    return mount(ContentItem, {
        props: {
            expandDataset: true,
            item,
            id: 1,
            isDataset: item.history_content_type !== "dataset_collection",
            isHistoryItem: true,
            name: "name",
            selected: false,
            selectable: false,
            filterable: true,
            onTagChange: (content, tags) => (content.tags = tags),
        },
        global: withPlugins(localVue, pinia, router),
        stubs: {
            DatasetDetails: { template: '<pre class="dataset-peek">chr1\t100</pre>' },
            vueTagsInput: false,
        },
    });
}

const deletedCollection = {
    ...makeItem({ history_content_type: "dataset_collection" }),
    collection_type: "list",
    element_count: 2,
    elements_datatypes: [],
    elements_states: { ok: 2 },
    elements_deleted: 2,
    elements_purged: 2,
    deleted: true,
};

describe("ContentItem", () => {
    it("renders the history item number, name, and all tags", () => {
        const wrapper = mountContentItem();
        expect(wrapper.attributes("data-hid")).toBe("1");
        expect(wrapper.get(".content-title").text()).toBe("name");
        expect(wrapper.findAll(".stateless-tags .tag").map((tag) => tag.text())).toEqual(["tag1", "tag2", "tag3"]);
    });

    it("names the converted-item count with its action", async () => {
        const wrapper = mountContentItem();
        const item = makeItem();
        await wrapper.setProps({ item: { ...item, sub_items: [{ id: "converted-1" }, { id: "converted-2" }] } });
        const button = wrapper.get("button.display-btn");
        expect(button.attributes("aria-label")).toBe("Show converted items (2)");
        await button.trigger("click");
        await wrapper.setProps({ item: { ...item, sub_items: [{ id: "converted-1" }] } });
        expect(wrapper.get("button.display-btn").attributes("aria-label")).toBe("Show converted items (1)");
    });

    it("shows a collection as purged only when all its elements are purged", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isDataset: false, item: { ...deletedCollection, elements_purged: 1 } });
        expect(wrapper.find(".content-purged").exists()).toBe(false);

        const emptyCounts = { element_count: 0, elements_states: {}, elements_deleted: 0, elements_purged: 0 };
        await wrapper.setProps({ item: { ...deletedCollection, ...emptyCounts } });
        expect(wrapper.find(".content-purged").exists()).toBe(false);

        await wrapper.setProps({ item: deletedCollection });
        expect(wrapper.find(".content-purged").exists()).toBe(true);
        expect(wrapper.findComponent(ContentOptions).exists()).toBe(false);
    });

    it("keeps the options of a non-deleted collection whose elements are all purged", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isDataset: false, item: { ...deletedCollection, deleted: false } });
        expect(wrapper.find(".content-purged").exists()).toBe(true);
        expect(wrapper.findComponent(ContentOptions).exists()).toBe(true);
    });

    it("hides the options of a purged collection element dataset", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isHistoryItem: false, item: { id: "item_id", purged: true } });
        expect(wrapper.find(".content-purged").exists()).toBe(true);
        expect(wrapper.findComponent(ContentOptions).exists()).toBe(false);
    });

    it("exposes whether the converted items are shown", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ item: makeItem({ sub_items: [{ id: "converted-1" }] }) });
        const button = wrapper.get("button.display-btn");
        expect(button.attributes("aria-expanded")).toBe("false");

        await button.trigger("click");
        expect(button.attributes("aria-expanded")).toBe("true");

        await button.trigger("click");
        expect(button.attributes("aria-expanded")).toBe("false");
    });

    it("emits each tag when clicked", async () => {
        const wrapper = mountContentItem();
        const tags = wrapper.findAll(".stateless-tags .tag");
        for (const [index, tag] of tags.entries()) {
            await tag.trigger("click");
            expect(emittedArg(wrapper, "tag-click", index)).toBe(`tag${index + 1}`);
        }
    });

    it("emits tags with each removed tag excluded, then hides empty non-history tags", async () => {
        const wrapper = mountContentItem();
        for (const tag of ["tag1", "tag2", "tag3"]) {
            await wrapper.get(`.tag[data-option=${tag}] button`).trigger("click");
            expect(wrapper.emitted("tag-change").at(-1)[1]).not.toContain(tag);
        }
        await wrapper.setProps({ isHistoryItem: false, item: { tags: [] } });
        expect(wrapper.find(".stateless-tags").exists()).toBe(false);
    });

    it("emits collapse when the expanded dataset header is clicked", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isHistoryItem: false, item: { tags: [] } });
        await wrapper.get(".cursor-pointer").trigger("click");
        expect(emittedArg(wrapper, "update:expand-dataset")).toBe(false);
    });

    it("shows selection on demand and emits select then unselect", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isHistoryItem: false, item: { tags: [] } });
        expect(wrapper.find(".selector > svg").exists()).toBe(false);
        await wrapper.setProps({ selectable: true });
        expect(wrapper.classes()).toContain("alert-success");

        const selector = wrapper.get(".selector > svg");
        expect(selector.attributes("data-icon")).toBe("square");
        await selector.trigger("click");
        expect(emittedArg(wrapper, "update:selected")).toBe(true);

        await wrapper.setProps({ selected: true });
        const checkedSelector = wrapper.get(".selector > svg");
        expect(checkedSelector.attributes("data-icon")).toBe("check-square");
        await checkedSelector.trigger("click");
        expect(emittedArg(wrapper, "update:selected", 1)).toBe(false);
        expect(wrapper.classes()).toContain("alert-info");
    });

    it("keeps the item queue and updates the new editor across a row remount", async () => {
        let wrapper = mountContentItem();
        const first = deferred();
        const second = deferred();
        updateContentFields.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
        try {
            wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["first"]);
            await flushPromises();
            wrapper.unmount();
            wrapper = mountContentItem(makeItem({ tags: [] }));
            const editor = wrapper.getComponent(StatelessTags);
            const pendingTags = editor.props("modelValue");
            editor.vm.$emit("update:modelValue", ["first", "group=two"]);
            await flushPromises();

            expect(updateContentFields).toHaveBeenCalledTimes(1);
            expect(pendingTags).toEqual(["first"]);
            first.resolve({ tags: ["first"] });
            await flushPromises();
            expect(updateContentFields).toHaveBeenCalledTimes(2);
            expect(editor.props("modelValue")).toEqual(["first", "group=two"]);
            second.resolve({ tags: ["first", "group:two"] });
            await flushPromises();
            expect(editor.props("modelValue")).toEqual(["first", "group:two"]);
        } finally {
            first.resolve({ tags: ["first"] });
            second.resolve({ tags: ["first", "group:two"] });
            await flushPromises();
        }
    });

    it.each(["dataset", "dataset_collection"])("reloads a failed %s save into the remounted row", async (type) => {
        let wrapper = mountContentItem();
        const isDataset = type === "dataset";
        const content = { ...(isDataset ? makeItem() : deletedCollection), deleted: false, tags: [] };
        await wrapper.setProps({ isDataset, item: content });
        await flushPromises();
        const reload = isDataset
            ? vi.spyOn(datasetsApi, "fetchDatasetDetails")
            : vi.spyOn(datasetCollectionsApi, "fetchCollectionSummary");
        reload.mockResolvedValue({ ...content, tags: ["stored"] });
        const save = deferred();
        updateContentFields.mockReturnValueOnce(save.promise);
        try {
            wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["unsaved"]);
            await flushPromises();
            wrapper.unmount();
            wrapper = mountContentItem({ ...content, tags: [] });
            await flushPromises();
            reload.mockClear();

            save.reject(new Error("save failed"));
            await flushPromises();
            expect(Toast.error).toHaveBeenCalledExactlyOnceWith("Failed to save tags: save failed");
            expect(reload).toHaveBeenCalledExactlyOnceWith(isDataset ? { id: "item_id" } : { hdca_id: "item_id" });
            expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["stored"]);
        } finally {
            save.resolve({ tags: [] });
            await flushPromises();
        }
    });

    it("applies a recovery fetch to a row remounted while the fetch is pending", async () => {
        let wrapper = mountContentItem();
        await flushPromises();
        const reload = deferred();
        vi.spyOn(datasetsApi, "fetchDatasetDetails").mockReturnValueOnce(reload.promise);
        updateContentFields.mockRejectedValueOnce(new Error("save failed"));
        try {
            wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["unsaved"]);
            await flushPromises();
            expect(datasetsApi.fetchDatasetDetails).toHaveBeenCalledWith({ id: "item_id" });
            wrapper.unmount();
            wrapper = mountContentItem(makeItem({ tags: [] }));
            expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["unsaved"]);

            reload.resolve(makeItem({ tags: ["stored"] }));
            await flushPromises();
            expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["stored"]);
        } finally {
            reload.resolve(makeItem({ tags: ["stored"] }));
            await flushPromises();
        }
    });

    it("shares one queue and the saved tags between mounted editors of the same item", async () => {
        const wrapper = mountContentItem();
        const other = mountContentItem(makeItem({ tags: [] }));
        const first = deferred();
        const second = deferred();
        updateContentFields.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
        try {
            wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["first"]);
            await flushPromises();
            expect(other.getComponent(StatelessTags).props("modelValue")).toEqual(["first"]);
            other.getComponent(StatelessTags).vm.$emit("update:modelValue", ["first", "group=two"]);
            await flushPromises();
            expect(updateContentFields).toHaveBeenCalledTimes(1);

            first.resolve({ tags: ["first"] });
            await flushPromises();
            expect(updateContentFields).toHaveBeenCalledTimes(2);
            second.resolve({ tags: ["first", "group:two"] });
            await flushPromises();
            expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["first", "group:two"]);
            expect(other.getComponent(StatelessTags).props("modelValue")).toEqual(["first", "group:two"]);
        } finally {
            first.resolve({ tags: [] });
            second.resolve({ tags: [] });
            await flushPromises();
        }
    });

    it("serializes tag saves and keeps the newest tags visible across an item refresh", async () => {
        const wrapper = mountContentItem();
        const first = deferred();
        const second = deferred();
        updateContentFields.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
        const editor = wrapper.getComponent(StatelessTags);
        editor.vm.$emit("update:modelValue", ["first"]);
        editor.vm.$emit("update:modelValue", ["first", "group=two"]);
        await flushPromises();

        expect(updateContentFields).toHaveBeenCalledTimes(1);
        expect(updateContentFields).toHaveBeenLastCalledWith(expect.objectContaining({ id: "item_id" }), {
            tags: ["first"],
        });
        expect(editor.props("modelValue")).toEqual(["first", "group=two"]);
        expect(wrapper.emitted("tag-change").map((args) => args[1])).toEqual([["first"], ["first", "group=two"]]);

        await wrapper.setProps({ item: makeItem({ tags: [] }) });
        first.resolve(makeItem({ tags: ["first"] }));
        await flushPromises();
        expect(updateContentFields).toHaveBeenCalledTimes(2);
        expect(updateContentFields).toHaveBeenLastCalledWith(expect.objectContaining({ id: "item_id" }), {
            tags: ["first", "group=two"],
        });

        second.resolve(makeItem({ tags: ["first", "group:two"] }));
        await flushPromises();
        expect(editor.props("modelValue")).toEqual(["first", "group:two"]);
        expect(Toast.error).not.toHaveBeenCalled();
    });

    it("keeps the requested tags when a successful response omits them", async () => {
        const wrapper = mountContentItem();
        updateContentFields.mockResolvedValueOnce({});
        const editor = wrapper.getComponent(StatelessTags);
        editor.vm.$emit("update:modelValue", ["saved"]);
        await flushPromises();
        expect(editor.props("modelValue")).toEqual(["saved"]);
        expect(Toast.error).not.toHaveBeenCalled();
    });

    it.each(["dataset", "dataset_collection"])(
        "reloads a %s and shows a toast after a failed tag save",
        async (type) => {
            const wrapper = mountContentItem();
            await flushPromises();
            const isDataset = type === "dataset";
            const reload = isDataset
                ? vi.spyOn(datasetsApi, "fetchDatasetDetails")
                : vi.spyOn(datasetCollectionsApi, "fetchCollectionSummary");
            reload.mockResolvedValue(makeItem({ tags: ["stored"] }));
            await wrapper.setProps({
                isDataset,
                item: { ...(isDataset ? makeItem() : deletedCollection), deleted: false, tags: [] },
            });
            await flushPromises();
            reload.mockClear();
            updateContentFields.mockRejectedValueOnce(new Error("save failed"));

            wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["unsaved"]);
            await flushPromises();

            expect(Toast.error).toHaveBeenCalledExactlyOnceWith("Failed to save tags: save failed");
            expect(reload).toHaveBeenCalledExactlyOnceWith(isDataset ? { id: "item_id" } : { hdca_id: "item_id" });
            expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["stored"]);
        },
    );

    it("keeps dataset and collection queues separate when their ids match", async () => {
        const wrapper = mountContentItem();
        const datasetSave = deferred();
        const collectionSave = deferred();
        updateContentFields.mockReturnValueOnce(datasetSave.promise).mockReturnValueOnce(collectionSave.promise);
        wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["dataset"]);
        await flushPromises();

        await wrapper.setProps({ isDataset: false, item: { ...deletedCollection, deleted: false, tags: [] } });
        wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["collection"]);
        await flushPromises();
        expect(updateContentFields).toHaveBeenCalledTimes(2);
        expect(updateContentFields.mock.calls.map(([content]) => content.history_content_type)).toEqual([
            "dataset",
            "dataset_collection",
        ]);

        datasetSave.resolve(makeItem({ tags: ["saved dataset"] }));
        await flushPromises();
        expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["collection"]);

        collectionSave.resolve({ ...deletedCollection, tags: ["saved collection"] });
        await flushPromises();
        expect(wrapper.getComponent(StatelessTags).props("modelValue")).toEqual(["saved collection"]);
    });

    it("does not let a failed save's reload overwrite a newer edit", async () => {
        const wrapper = mountContentItem();
        await flushPromises();
        const reload = deferred();
        vi.spyOn(datasetsApi, "fetchDatasetDetails").mockReturnValueOnce(reload.promise);
        updateContentFields.mockRejectedValueOnce(new Error("save failed"));
        const editor = wrapper.getComponent(StatelessTags);
        editor.vm.$emit("update:modelValue", ["unsaved"]);
        await flushPromises();
        expect(datasetsApi.fetchDatasetDetails).toHaveBeenCalledWith({ id: "item_id" });

        editor.vm.$emit("update:modelValue", ["newer"]);
        await flushPromises();
        reload.resolve(makeItem({ tags: ["old"] }));
        await flushPromises();
        expect(editor.props("modelValue")).toEqual(["newer"]);
    });

    it("handles a failed reload without leaving an unhandled rejection", async () => {
        const wrapper = mountContentItem();
        await flushPromises();
        vi.spyOn(datasetsApi, "fetchDatasetDetails").mockRejectedValueOnce(new Error("reload failed"));
        updateContentFields.mockRejectedValueOnce(new Error("save failed"));

        wrapper.getComponent(StatelessTags).vm.$emit("update:modelValue", ["unsaved"]);
        await flushPromises();

        expect(Toast.error.mock.calls.map(([message]) => message)).toEqual([
            "Failed to save tags: save failed",
            "Failed to reload tags: reload failed",
        ]);
    });

    it("is a focusable group described by its name and state", async () => {
        const wrapper = mountContentItem();
        // The description is looked up in the document.
        document.body.append(wrapper.element);

        expect(wrapper.attributes()).toMatchObject({ role: "group", tabindex: "0" });
        expect(wrapper.element).toHaveAccessibleName("1: name");
        expect(wrapper.element).toHaveAccessibleDescription("Expanded");

        await wrapper.setProps({ expandDataset: false, selectable: true, selected: true });
        expect(wrapper.element).toHaveAccessibleDescription("Collapsed, Selected");
    });

    it("offers its click action as a button outside the tab order", async () => {
        const wrapper = mountContentItem();
        const toggle = wrapper.get("button[aria-label='Details of 1: name']");
        expect(toggle.attributes()).toMatchObject({ "aria-expanded": "true", tabindex: "-1" });
        await toggle.trigger("click");
        expect(wrapper.emitted("update:expand-dataset")).toEqual([[false]]);

        await wrapper.setProps({ isDataset: false, item: { ...deletedCollection, deleted: false } });
        const view = wrapper.get("button[aria-label='View collection 1: name']");
        expect(view.attributes("aria-expanded")).toBeUndefined();
        await view.trigger("click");
        expect(wrapper.emitted("view-collection")).toHaveLength(1);

        await wrapper.setProps({ isPlaceholder: true });
        expect(wrapper.find("button[aria-label='View collection 1: name']").exists()).toBe(false);
    });

    it("opens a converted item from the keyboard without opening the item around it", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isSubItem: true });
        await wrapper.trigger("keydown", { key: "Enter" });
        expect(wrapper.emitted("update:expand-dataset")).toEqual([[false]]);

        const subItem = document.createElement("div");
        subItem.className = "content-item sub-item";
        wrapper.element.append(subItem);
        subItem.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
        expect(wrapper.emitted("update:expand-dataset")).toHaveLength(1);
    });

    it("names the selection button and exposes whether the item is selected", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ selectable: true });
        const selector = wrapper.get(".selector");
        expect(selector.attributes()).toMatchObject({ "aria-label": "Select 1: name", "aria-pressed": "false" });

        await wrapper.setProps({ selected: true });
        expect(wrapper.get(".selector").attributes("aria-pressed")).toBe("true");
    });

    it("deletes a collection from a menu whose button is not nested in another button", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ isDataset: false, item: { ...deletedCollection, deleted: false } });
        const deleteButton = wrapper.get(".delete-btn");
        expect(deleteButton.attributes()).toMatchObject({ "aria-label": "Delete", "aria-haspopup": "menu" });
        expect(wrapper.find("button button").exists()).toBe(false);

        await deleteButton.trigger("click");
        expect(deleteButton.attributes("aria-expanded")).toBe("true");
        await wrapper.get("[role='menu']").trigger("click");
        expect(wrapper.emitted("view-collection")).toBeUndefined();

        await wrapper.get("[title='Delete collection and elements']").trigger("click");
        expect(wrapper.emitted("delete").map((args) => args[1])).toEqual([true]);
    });

    // A native <button> already turns Enter/Space into a click, so a keypress listener on
    // top of @click toggles twice per key press, and the two toggles cancel each other out.
    it("toggles the active highlight once per click", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ highlight: "active" });
        const button = wrapper.get("button[title='Inputs/Outputs highlighted for this item']");
        await button.trigger("click");
        expect(wrapper.emitted("toggleHighlights")).toHaveLength(1);
    });

    it("leaves keyboard activation to the button's own click", async () => {
        const wrapper = mountContentItem();
        await wrapper.setProps({ highlight: "active" });
        const button = wrapper.get("button[title='Inputs/Outputs highlighted for this item']");
        await button.trigger("keypress", { key: "Enter" });
        expect(wrapper.emitted("toggleHighlights")).toBeUndefined();
    });

    it("lets the peek text be selected instead of dragging the item", async () => {
        const wrapper = mountContentItem();
        await flushPromises();
        expect(wrapper.attributes("draggable")).toBe("true");

        await wrapper.find(".dataset-peek").trigger("pointerover");
        expect(wrapper.attributes("draggable")).toBe("false");

        await wrapper.trigger("pointerleave");
        expect(wrapper.attributes("draggable")).toBe("true");
    });
});
