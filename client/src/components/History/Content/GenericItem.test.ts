import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import axios from "axios";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetchCollectionDetails, fetchCollectionSummary } from "@/api/datasetCollections";
import { fetchDatasetDetails } from "@/api/datasets";
import { setupSelectableMock } from "@/components/ObjectStore/mockServices";
import { ApiError } from "@/utils/simple-error";

import CollectionDescription from "./Collection/CollectionDescription.vue";
import ContentItem from "./ContentItem.vue";
import GenericItem from "./GenericItem.vue";

vi.mock("@/api/datasets");
vi.mock("@/api/datasetCollections");

setupSelectableMock();

const localVue = getLocalVue();

class VisibleIntersectionObserver {
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) {
        this.callback([{ isIntersecting: true, target } as IntersectionObserverEntry], this as never);
    }
    unobserve() {}
    disconnect() {}
}

describe.each(["hda", "hdca"])("GenericItem (%s)", (itemSrc) => {
    let wrapper: VueWrapper;
    const fetchItem = vi.mocked(itemSrc === "hda" ? fetchDatasetDetails : fetchCollectionSummary);
    const item = {
        id: "item-id",
        hid: 1,
        name: "Test item",
        history_content_type: itemSrc === "hda" ? "dataset" : "dataset_collection",
        state: "running",
        populated_state: "new",
        collection_type: "list",
        element_count: 2,
        elements_datatypes: ["txt"],
        tags: [],
    };

    beforeEach(() => {
        vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
        fetchItem.mockReset();
    });

    let scroller: HTMLElement | undefined;

    afterEach(() => {
        wrapper?.unmount();
        scroller?.remove();
        scroller = undefined;
        vi.restoreAllMocks();
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    function mountItem(expanded?: boolean, scrollOnExpand = false, attachTo?: HTMLElement) {
        wrapper = mount(GenericItem, {
            props: { itemId: item.id, itemSrc, expanded, scrollOnExpand },
            global: {
                ...withPlugins(localVue, createTestingPinia({ createSpy: vi.fn })),
                stubs: { ContentOptions: true, DatasetDetails: true, StatelessTags: true, GenericElement: true },
            },
            attachTo,
        });
    }

    function expectFetchError(message: string) {
        expect(wrapper.find('[role="alert"]').text()).toContain(message);
        expect(wrapper.findComponent(ContentItem).exists()).toBe(false);
        expect(wrapper.findComponent(CollectionDescription).exists()).toBe(false);
        expect(wrapper.text()).not.toContain("Loading dataset");
    }

    it.each([new ApiError("Too Many Requests", 429), new TypeError("Failed to fetch")])(
        "shows an initial fetch error: %s",
        async (error) => {
            fetchItem.mockRejectedValue(error);
            mountItem();
            await flushPromises();

            expect(fetchItem).toHaveBeenCalledOnce();
            expectFetchError(error.message);
        },
    );

    it("renders a successfully fetched item", async () => {
        fetchItem.mockResolvedValue(item as never);
        mountItem();
        await flushPromises();

        expect(wrapper.find('[role="alert"]').exists()).toBe(false);
        expect(wrapper.findComponent(ContentItem).props("item")).toEqual(item);
        expect(wrapper.findComponent(ContentItem).props("isDataset")).toBe(itemSrc === "hda");
        expect(wrapper.findComponent(CollectionDescription).exists()).toBe(itemSrc === "hdca");
    });

    it("supports controlled expansion changes and emits user expansion without resetting embedded items", async () => {
        fetchItem.mockResolvedValue(item as never);
        vi.mocked(fetchCollectionDetails).mockResolvedValue({ data: item } as never);
        mountItem(false);
        await flushPromises();
        await wrapper.setProps({ expanded: true });
        await flushPromises();
        if (itemSrc === "hda") {
            expect(wrapper.findComponent(ContentItem).props("expandDataset")).toBe(true);
        } else {
            expect(wrapper.findComponent({ name: "GenericElement" }).exists()).toBe(true);
        }
        await wrapper.setProps({ expanded: false });
        if (itemSrc === "hda") {
            expect(wrapper.findComponent(ContentItem).props("expandDataset")).toBe(false);
        } else {
            expect(wrapper.findComponent({ name: "GenericElement" }).exists()).toBe(false);
        }
        wrapper.unmount();
        mountItem();
        await flushPromises();
        const content = wrapper.findComponent(ContentItem);
        if (itemSrc === "hda") {
            content.vm.$emit("update:expand-dataset", true);
            await flushPromises();
            expect(content.props("expandDataset")).toBe(true);
        } else {
            content.vm.$emit("view-collection", { model_class: "HistoryDatasetCollectionAssociation" });
            await flushPromises();
            expect(wrapper.findComponent({ name: "GenericElement" }).exists()).toBe(true);
        }
        expect(wrapper.emitted("update:expanded")).toEqual([[true]]);
    });

    it("scrolls to an item expanded from outside, but not to one the user just toggled", async () => {
        fetchItem.mockResolvedValue(item as never);
        vi.mocked(fetchCollectionDetails).mockResolvedValue({ data: item } as never);
        const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
        mountItem(false, true);
        await flushPromises();
        const content = wrapper.findComponent(ContentItem);
        if (itemSrc === "hda") {
            content.vm.$emit("update:expand-dataset", true);
        } else {
            content.vm.$emit("view-collection", { model_class: "HistoryDatasetCollectionAssociation" });
        }
        // The parent echoes the user's toggle back.
        await wrapper.setProps({ expanded: true });
        await flushPromises();
        expect(scroll).not.toHaveBeenCalled();
        await wrapper.setProps({ expanded: false });
        await wrapper.setProps({ expanded: true });
        await flushPromises();
        expect(scroll).toHaveBeenCalledOnce();
    });

    it("waits for the output content before scrolling to a URL target", async () => {
        let resolveItem!: (value: unknown) => void;
        fetchItem.mockReturnValue(
            new Promise((resolve) => {
                resolveItem = resolve;
            }) as never,
        );
        if (itemSrc === "hdca") {
            vi.mocked(fetchCollectionDetails).mockReturnValue(
                new Promise((resolve) => {
                    resolveItem = resolve;
                }) as never,
            );
        }
        const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
        mountItem(true, true);
        await flushPromises();
        expect(scroll).not.toHaveBeenCalled();
        resolveItem(itemSrc === "hdca" ? { data: item } : item);
        await flushPromises();
        expect(wrapper.findComponent(ContentItem).exists()).toBe(true);
        expect(scroll).toHaveBeenCalledOnce();
        // Moving the URL target elsewhere preserves this item's local expansion.
        await wrapper.setProps({ expanded: undefined });
        await flushPromises();
        if (itemSrc === "hda") {
            expect(wrapper.findComponent(ContentItem).props("expandDataset")).toBe(true);
        } else {
            expect(wrapper.findComponent({ name: "GenericElement" }).exists()).toBe(true);
        }
    });

    it("scrolls to a URL target that fails to load", async () => {
        fetchItem.mockRejectedValue(new TypeError("Failed to fetch"));
        vi.mocked(fetchCollectionDetails).mockRejectedValue(new TypeError("Failed to fetch"));
        const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
        mountItem(true, true);
        await flushPromises();
        expectFetchError("Failed to fetch");
        expect(scroll).toHaveBeenCalledOnce();
    });

    function stubResizeObserver() {
        const observed: Element[] = [];
        const disconnect = vi.fn();
        let resize!: () => void;
        vi.stubGlobal(
            "ResizeObserver",
            class {
                constructor(callback: () => void) {
                    resize = callback;
                }
                observe(target: Element) {
                    observed.push(target);
                }
                disconnect = disconnect;
            },
        );
        return { observed, disconnect, resize: () => resize() };
    }

    function attachScroller() {
        scroller = document.createElement("div");
        scroller.style.overflowY = "auto";
        scroller.appendChild(document.createElement("div"));
        const host = scroller.appendChild(document.createElement("div"));
        document.body.appendChild(scroller);
        return host;
    }

    describe("keeping a URL target aligned", () => {
        beforeEach(() => {
            fetchItem.mockResolvedValue(item as never);
            vi.mocked(fetchCollectionDetails).mockResolvedValue({ data: item } as never);
        });

        it("re-aligns on list resizes until the user scrolls", async () => {
            const { observed, disconnect, resize } = stubResizeObserver();
            const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
            mountItem(true, true, attachScroller());
            await flushPromises();
            expect(scroll).toHaveBeenCalledOnce();
            expect(observed).toEqual(Array.from(scroller!.children));

            resize();
            expect(scroll).toHaveBeenCalledTimes(2);

            scroller!.dispatchEvent(new Event("wheel"));
            expect(disconnect).toHaveBeenCalledOnce();
            scroller!.dispatchEvent(new Event("wheel"));
            expect(disconnect).toHaveBeenCalledOnce();
        });

        it("stops after three seconds", async () => {
            vi.useFakeTimers();
            const { disconnect } = stubResizeObserver();
            mountItem(true, true, attachScroller());
            await flushPromises();

            await vi.advanceTimersByTimeAsync(2999);
            expect(disconnect).not.toHaveBeenCalled();
            await vi.advanceTimersByTimeAsync(1);
            expect(disconnect).toHaveBeenCalledOnce();
        });

        it("stops when the item unmounts", async () => {
            const { disconnect } = stubResizeObserver();
            mountItem(true, true, attachScroller());
            await flushPromises();
            expect(disconnect).not.toHaveBeenCalled();

            wrapper.unmount();
            expect(disconnect).toHaveBeenCalledOnce();
            scroller!.dispatchEvent(new Event("wheel"));
            expect(disconnect).toHaveBeenCalledOnce();
        });

        it("stops the previous alignment when the target is expanded again", async () => {
            const { disconnect } = stubResizeObserver();
            mountItem(true, true, attachScroller());
            await flushPromises();
            await wrapper.setProps({ expanded: false });
            await wrapper.setProps({ expanded: true });
            await flushPromises();
            expect(disconnect).toHaveBeenCalledOnce();

            scroller!.dispatchEvent(new Event("wheel"));
            expect(disconnect).toHaveBeenCalledTimes(2);
        });
    });

    it("replaces content with the error when an automatic refresh fails", async () => {
        vi.useFakeTimers();
        fetchItem.mockResolvedValueOnce(item as never).mockRejectedValueOnce(new TypeError("Failed to fetch"));
        mountItem();
        await flushPromises();
        expect(wrapper.findComponent(ContentItem).exists()).toBe(true);

        await vi.advanceTimersByTimeAsync(3000);
        await flushPromises();

        expect(fetchItem).toHaveBeenCalledTimes(2);
        expectFetchError("Failed to fetch");
    });
});

describe("GenericItem dataset collection elements", () => {
    it("keeps embedded dataset element expansion in ContentItem", async () => {
        vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
        const get = vi.spyOn(axios, "get").mockResolvedValue({
            data: {
                element_index: 0,
                element_type: "hda",
                element_identifier: "element",
                object: { id: "dataset", history_content_type: "dataset" },
            },
        });
        const wrapper = mount(GenericItem, {
            props: { itemId: "element-id", itemSrc: "dce" },
            global: {
                plugins: [createTestingPinia({ createSpy: vi.fn })],
                stubs: {
                    ContentItem: true,
                    GenericElement: true,
                },
            },
        });
        await flushPromises();
        const content = wrapper.findComponent(ContentItem);
        expect(content.props("isDataset")).toBe(true);
        content.vm.$emit("update:expand-dataset", true);
        await flushPromises();
        expect(content.props("expandDataset")).toBe(true);
        expect(wrapper.findComponent({ name: "GenericElement" }).exists()).toBe(false);
        expect(wrapper.emitted("update:expanded")).toEqual([[true]]);
        wrapper.unmount();
        get.mockRestore();
        vi.unstubAllGlobals();
    });
});
