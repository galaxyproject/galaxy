import { createTestingPinia } from "@pinia/testing";
import { composeStories } from "@storybook/vue3-vite";
import { getFakeCollectionSummary } from "@tests/test-data/collections";
import { getFakeDatasetDetails } from "@tests/test-data/datasets";
import { deferred } from "@tests/vitest/deferred";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { type StoryOf, useStoryMount } from "@tests/vitest/stories";
import { VisibleIntersectionObserver } from "@tests/vitest/visibleIntersectionObserver";
import { mount, type VueWrapper } from "@vue/test-utils";
import axios from "axios";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { HDCADetailed } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { fetchCollectionDetails, fetchCollectionSummary } from "@/api/datasetCollections";
import { fetchDatasetDetails } from "@/api/datasets";
import { ApiError } from "@/utils/simple-error";

import * as componentStories from "./GenericItem.stories";

import CollectionDescription from "./Collection/CollectionDescription.vue";
import ContentItem from "./ContentItem.vue";
import GenericItem from "./GenericItem.vue";

vi.mock("@/api/datasets", { spy: true });
vi.mock("@/api/datasetCollections", { spy: true });

const stories = composeStories(componentStories);
const mountStory = useStoryMount();
const { server, http } = useServerMock();
const dataset = getFakeDatasetDetails({ id: "item-id", name: "Alignment output", state: "running" });
const collection = getFakeCollectionSummary({
    id: "item-id",
    name: "Alignment collection",
    populated_state: "new",
    element_count: 2,
});
const collectionDetails = { data: collection as HDCADetailed, error: undefined };

describe.each([
    {
        itemSrc: "hda",
        item: dataset,
        isDataset: true,
        success: stories.RunningDataset,
        denied: stories.DatasetAccessDenied,
        network: stories.DatasetNetworkFailure,
    },
    {
        itemSrc: "hdca",
        item: collection,
        isDataset: false,
        success: stories.PopulatingCollection,
        denied: stories.CollectionHistoryAccessDenied,
        network: stories.CollectionNetworkFailure,
    },
])("GenericItem ($itemSrc)", ({ itemSrc, item, isDataset, success, denied, network }) => {
    let mountedWrapper: VueWrapper | undefined;
    const fetchItem = vi.mocked(itemSrc === "hda" ? fetchDatasetDetails : fetchCollectionSummary);

    beforeEach(() => {
        vi.stubGlobal("IntersectionObserver", VisibleIntersectionObserver);
        vi.mocked(fetchDatasetDetails).mockReset();
        vi.mocked(fetchCollectionSummary).mockReset();
        vi.mocked(fetchCollectionDetails).mockReset();
    });

    afterEach(() => {
        // Stop the provider's polling while its fake timers and observer still exist.
        mountedWrapper?.unmount();
        mountedWrapper = undefined;
        vi.restoreAllMocks();
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    async function mountItem(story: StoryOf<typeof stories>) {
        mountedWrapper = mountStory(story);
        await flushPromises();
        await vi.waitFor(() => {
            expect(
                mountedWrapper!.findComponent(ContentItem).exists() || mountedWrapper!.find('[role="alert"]').exists(),
            ).toBe(true);
        });
        await flushPromises();
        return mountedWrapper;
    }

    function expectFetchError(wrapper: VueWrapper, message: string) {
        expect(wrapper.find('[role="alert"]').text()).toContain(message);
        expect(wrapper.findComponent(ContentItem).exists()).toBe(false);
        expect(wrapper.findComponent(CollectionDescription).exists()).toBe(false);
        expect(wrapper.text()).not.toContain("Loading dataset");
    }

    it.each([
        { failure: "HTTP 429", error: new ApiError("Too Many Requests", 429) },
        { failure: "network failure", error: new TypeError("Failed to fetch") },
    ])("shows the error and hides content after an initial $failure", async ({ error }) => {
        // The original 429 message and browser network message test provider error handling.
        // The endpoint stories use real 403 bodies; neither GET endpoint is rate limited.
        fetchItem.mockRejectedValueOnce(error);
        const wrapper = await mountItem(error instanceof ApiError ? denied : network);

        expect(fetchItem).toHaveBeenCalledOnce();
        expectFetchError(wrapper, error.message);
    });

    it("renders a successfully fetched item", async () => {
        const wrapper = await mountItem(success);

        expect(fetchItem).toHaveBeenCalledOnce();
        expect(wrapper.find('[role="alert"]').exists()).toBe(false);
        expect(wrapper.findComponent(ContentItem).props("item")).toEqual(item);
        expect(wrapper.findComponent(ContentItem).props("isDataset")).toBe(isDataset);
        expect(wrapper.findComponent(CollectionDescription).exists()).toBe(!isDataset);
    });

    it("replaces content with the error when an automatic refresh fails", async () => {
        vi.useFakeTimers();
        const wrapper = await mountItem(success);
        expect(wrapper.findComponent(ContentItem).exists()).toBe(true);

        fetchItem.mockRejectedValueOnce(new TypeError("Failed to fetch"));
        await vi.advanceTimersByTimeAsync(3000);
        await flushPromises();

        expect(fetchItem).toHaveBeenCalledTimes(2);
        expectFetchError(wrapper, "Failed to fetch");
    });

    describe("expansion", () => {
        beforeEach(() => {
            server.use(http.get("/api/object_stores", ({ response }) => response(200).json([])));
            vi.mocked(fetchDatasetDetails).mockResolvedValue(dataset);
            vi.mocked(fetchCollectionSummary).mockResolvedValue(collection);
            vi.mocked(fetchCollectionDetails).mockResolvedValue(collectionDetails);
        });

        /** `setProps` would remount a composed story, and these tests change props, so this mounts the item itself. */
        async function mountExpandable(props: { expanded?: boolean; scrollOnExpand?: boolean } = {}) {
            const pinia = createTestingPinia({ createSpy: vi.fn });
            mountedWrapper = mount(GenericItem, {
                props: { ...success.args, ...props } as InstanceType<typeof GenericItem>["$props"],
                global: {
                    ...withPlugins(getLocalVue(), pinia),
                    stubs: { ContentOptions: true, DatasetDetails: true, GenericElement: true, StatelessTags: true },
                },
            });
            await flushPromises();
            return mountedWrapper;
        }

        /** Datasets expand inside their ContentItem, collections by listing their elements below it. */
        function isExpanded(wrapper: VueWrapper) {
            return isDataset
                ? wrapper.findComponent(ContentItem).props("expandDataset")
                : wrapper.findComponent({ name: "GenericElement" }).exists();
        }

        function expandAsUser(wrapper: VueWrapper) {
            const content = wrapper.findComponent(ContentItem);
            if (isDataset) {
                content.vm.$emit("update:expand-dataset", true);
            } else {
                content.vm.$emit("view-collection", { model_class: "HistoryDatasetCollectionAssociation" });
            }
        }

        it("follows controlled expansion changes", async () => {
            const wrapper = await mountExpandable({ expanded: false });

            await wrapper.setProps({ expanded: true });
            await flushPromises();
            expect(isExpanded(wrapper)).toBe(true);

            await wrapper.setProps({ expanded: false });
            expect(isExpanded(wrapper)).toBe(false);
        });

        it("expands an uncontrolled item and emits the expansion when the user toggles it", async () => {
            const wrapper = await mountExpandable();

            expandAsUser(wrapper);
            await flushPromises();

            expect(isExpanded(wrapper)).toBe(true);
            expect(wrapper.emitted("update:expanded")).toEqual([[true]]);
        });

        it("scrolls to an item expanded from outside, but not to one the user just toggled", async () => {
            const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
            const wrapper = await mountExpandable({ expanded: false, scrollOnExpand: true });

            expandAsUser(wrapper);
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
            const datasetRequest = deferred<typeof dataset>();
            const collectionRequest = deferred<typeof collectionDetails>();
            vi.mocked(fetchDatasetDetails).mockReturnValue(datasetRequest.promise);
            vi.mocked(fetchCollectionDetails).mockReturnValue(collectionRequest.promise);
            const scroll = vi.spyOn(Element.prototype, "scrollIntoView");
            const wrapper = await mountExpandable({ expanded: true, scrollOnExpand: true });
            expect(scroll).not.toHaveBeenCalled();

            datasetRequest.resolve(dataset);
            collectionRequest.resolve(collectionDetails);
            await flushPromises();
            expect(wrapper.findComponent(ContentItem).exists()).toBe(true);
            expect(scroll).toHaveBeenCalledOnce();

            // Moving the URL target elsewhere preserves this item's local expansion.
            await wrapper.setProps({ expanded: undefined });
            await flushPromises();
            expect(isExpanded(wrapper)).toBe(true);
        });

        it("keeps a URL target aligned while content above it loads, until it is collapsed", async () => {
            vi.useFakeTimers({
                toFake: ["setTimeout", "clearTimeout", "requestAnimationFrame", "cancelAnimationFrame"],
            });
            let top = 0;
            vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(() => ({ top }) as DOMRect);
            const scroll = vi.spyOn(Element.prototype, "scrollIntoView").mockImplementation(() => {
                top = 0;
            });
            const wrapper = await mountExpandable({ expanded: true, scrollOnExpand: true });
            expect(scroll).toHaveBeenCalledOnce();

            // Sibling items above finish loading and push the target down.
            top = 1033;
            await vi.advanceTimersByTimeAsync(16);
            expect(scroll).toHaveBeenCalledTimes(2);

            await wrapper.setProps({ expanded: undefined });
            top = 1033;
            await vi.advanceTimersByTimeAsync(16 * 3);
            expect(scroll).toHaveBeenCalledTimes(2);
        });

        it("scrolls to a URL target that fails to load", async () => {
            const error = new TypeError("Failed to fetch");
            fetchItem.mockRejectedValue(error);
            vi.mocked(fetchCollectionDetails).mockRejectedValue(error);
            const scroll = vi.spyOn(Element.prototype, "scrollIntoView");

            const wrapper = await mountExpandable({ expanded: true, scrollOnExpand: true });

            expectFetchError(wrapper, "Failed to fetch");
            expect(scroll).toHaveBeenCalledOnce();
        });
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
                ...withPlugins(getLocalVue(), createTestingPinia({ createSpy: vi.fn })),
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
