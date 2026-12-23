import { createTestingPinia } from "@pinia/testing";
import { createTestRouter, getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { http as mswHttp, HttpResponse } from "msw";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { useServerMock } from "@/api/client/__mocks__";
import { testDatatypesMapper } from "@/components/Datatypes/test_fixtures";
import { useDatasetStore } from "@/stores/datasetStore";

import DatasetExplore from "./DatasetExplore.vue";
import DatasetView from "./DatasetView.vue";

const { server, http } = useServerMock();

const mockConfig = ref({});
const mockConfigLoaded = ref(true);

vi.mock("@/composables/config", () => ({
    useConfig: vi.fn(() => ({
        config: mockConfig,
        isConfigLoaded: mockConfigLoaded,
    })),
}));

// Mock the datatypeVisualizationsStore
vi.mock("@/stores/datatypeVisualizationsStore", () => ({
    useDatatypeVisualizationsStore: vi.fn(() => ({
        getPreferredVisualizationForDatatype: vi.fn().mockImplementation((datatype) => {
            // Only return a preferred visualization for a specific test datatype
            if (datatype === "h5") {
                return Promise.resolve({
                    datatype: "h5",
                    visualization: "h5web",
                });
            }
            return Promise.resolve(null);
        }),
    })),
}));

const DATASET_ID = "dataset_id";
const localVue = getLocalVue();

// Mock dataset
const mockDataset = {
    id: DATASET_ID,
    name: "Test Dataset",
    state: "ok",
    file_ext: "txt",
    genome_build: "hg38",
    misc_blurb: "100 lines",
    misc_info: "Additional info",
    peek: "Needs a peek",
};

const errorDataset = { ...mockDataset, state: "error" };
const failedMetadataDataset = { ...mockDataset, state: "failed_metadata" };
// Additional states to test
const uploadingDataset = { ...mockDataset, state: "upload" };
const runningDataset = { ...mockDataset, state: "running" };
const pausedDataset = { ...mockDataset, state: "paused" };
// Detailed datasets (with a peek) are used as stored instead of being fetched again.
const detailedDataset = { ...mockDataset, peek: "line 1" };
const purgedDataset = { ...detailedDataset, deleted: true, purged: true };
// Dataset with preferred visualization
const h5Dataset = { ...mockDataset, file_ext: "h5" };

function setupPinia(datasetStore, datatypesMapper = testDatatypesMapper) {
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        initialState: {
            datasetStore: datasetStore,
            datatypeStore: {
                datatypeDetails: {
                    txt: {
                        id: "txt",
                        name: "Text",
                        display_type: "txt",
                    },
                },
            },
            datatypesMapperStore: {
                datatypesMapper,
            },
        },
        stubActions: false,
    });
    setActivePinia(pinia);
    return pinia;
}

/**
 * Mount the DatasetView component with the specified tab and dataset options
 */
async function mountDatasetView(tab = "preview", options = {}) {
    const datasetStore = {
        storedDatasets: {
            [DATASET_ID]: options.dataset || mockDataset,
        },
    };
    const pinia = setupPinia(datasetStore, "datatypesMapper" in options ? options.datatypesMapper : undefined);

    const router = createTestRouter();
    router.push = vi.fn();
    router.replace = vi.fn();

    const wrapper = mount(DatasetView, {
        props: {
            datasetId: DATASET_ID,
            tab: tab,
        },
        global: localVue,
        pinia,
        router,
        attachTo: document.createElement("div"),
        stubs: {
            // Only shallow stub certain components
            FontAwesomeIcon: true,
            Heading: {
                template: "<div><slot></slot></div>",
                props: ["h1", "separator"],
            },
            BLink: {
                template: "<a><slot></slot></a>",
                props: ["to"],
            },
            GLink: {
                name: "GLink",
                template: "<a><slot></slot></a>",
                props: ["to"],
            },
            GTabs: {
                template: '<div class="tabs-container"><slot></slot></div>',
                props: ["pills", "card", "lazy", "value"],
            },
            GTab: {
                template: '<div class="tab-content"><slot></slot></div>',
                props: ["title"],
            },
            DatasetDetails: true,
            DatasetExplore: true,
            VisualizationsList: true,
            DatasetAttributes: true,
            DatasetError: true,
            // Use a stub for the VisualizationFrame component
            VisualizationFrame: {
                template: '<div class="viz-frame"></div>',
                props: ["datasetId", "visualization", "visualizationParams"],
            },
        },
    });

    await flushPromises();
    return wrapper;
}

/**
 * Mount the DatasetView component in loading state
 */
async function mountLoadingDatasetView({ pendingFetch = true } = {}) {
    const datasetStore = {
        storedDatasets: {},
    };
    const pinia = setupPinia(datasetStore);

    const router = createTestRouter();
    router.push = vi.fn();
    router.replace = vi.fn();

    if (pendingFetch) {
        // Never resolve the dataset fetch, so the view stays in its loading state
        // for the duration of the test instead of racing flushPromises() to completion.
        server.use(http.get("/api/datasets/:dataset_id", () => new Promise(() => {})));
    }

    const wrapper = mount(DatasetView, {
        props: {
            datasetId: DATASET_ID,
        },
        global: localVue,
        pinia,
        router,
        stubs: {
            Heading: true,
            GLink: true,
            GTabs: true,
            GTab: true,
        },
    });

    await flushPromises();
    return wrapper;
}

/** Store a dataset as the history does when its state changes: a summary, to be fetched again in full. */
function saveHistorySummary({ id, name, state, file_ext }) {
    useDatasetStore().saveDatasets([{ id, name, state, extension: file_ext, history_content_type: "dataset" }]);
}

describe("DatasetView", () => {
    beforeEach(() => {
        mockConfig.value = {};
        mockConfigLoaded.value = true;
        class IO {
            constructor() {}
            observe() {}
            unobserve() {}
            disconnect() {}
        }
        global.IntersectionObserver = IO;
        global.MutationObserver = IO;
        global.URL.createObjectURL = vi.fn(() => "blob:http://localhost/test-preview");
        global.URL.revokeObjectURL = vi.fn();
        server.use(
            http.get("/api/datasets/:dataset_id", ({ response }) => {
                return response(200).json(mockDataset);
            }),
            http.get("/api/configuration", ({ response }) => response(200).json({})),
            http.get("/api/plugins", ({ response }) => response(200).json([])),
            mswHttp.get("http://localhost/datasets/:dataset_id/display/", ({ request }) => {
                expect(request.url).toContain("preview=True");
                return HttpResponse.text("preview data", {
                    status: 200,
                    headers: {
                        "content-type": "text/plain",
                    },
                });
            }),
            http.untyped.get("/api/datatypes/types_and_mapping", () => {
                // Return an empty mapping; tests don't depend on real datatype info,
                // they just need the endpoint to not 404 so console.error stays quiet.
                return new Response(
                    JSON.stringify({
                        datatypes: [],
                        datatypes_mapping: { ext_to_class_name: {}, class_to_classes: {} },
                    }),
                    { headers: { "Content-Type": "application/json" } },
                );
            }),
            http.get("/api/datatypes/{datatype}", ({ response }) => response(200).json({})),
        );
    });

    describe("Component mounting and basic functionality", () => {
        it.each(["preview", "raw"])("uses the download endpoint from the %s tab", async (tab) => {
            server.use(
                http.get("/api/datatypes/:datatype_id", ({ response }) =>
                    response(200).json({
                        id: "mp4",
                        display_behavior: "download",
                    }),
                ),
            );
            const wrapper = await mountDatasetView(tab, {
                dataset: { ...mockDataset, name: "Annotated video", file_ext: "mp4" },
            });

            const downloadLink = wrapper.get(".auto-download-message a");
            expect(downloadLink.text()).toContain("Download File");
            expect(downloadLink.attributes("href")).toBe(`/api/datasets/${DATASET_ID}/download`);
        });

        it("mounts with correct props", async () => {
            const wrapper = await mountDatasetView();
            expect(wrapper.exists()).toBe(true);
            expect(wrapper.props().datasetId).toBe(DATASET_ID);
            expect(wrapper.props().tab).toBe("preview");
        });

        it("shows loading message when dataset is loading", async () => {
            const wrapper = await mountLoadingDatasetView();
            expect(wrapper.find(".loading-message").exists()).toBe(true);
            expect(wrapper.find(".loading-message").text()).toBe("Loading dataset details...");
            // `.dataset-view` only renders once loading finishes (it's the `v-else` branch
            // of the same conditional the LoadingSpan is in), so it can't coexist with it.
            expect(wrapper.find(".dataset-view").exists()).toBe(false);
        });

        it("renders dataset information", async () => {
            const wrapper = await mountDatasetView();

            // Check that the component mounted successfully with the expected data
            expect(wrapper.vm.$props.datasetId).toBe(DATASET_ID);
            expect(wrapper.vm.$props.tab).toBe("preview");

            // Make sure we're properly passing the dataset to the component
            const datasetStore = wrapper.vm.$pinia.state.value.datasetStore;
            expect(datasetStore.storedDatasets[DATASET_ID]).toBeDefined();
            expect(datasetStore.storedDatasets[DATASET_ID].name).toBe("Test Dataset");
        });
    });

    describe("Tab navigation functionality", () => {
        it("handles different tabs through props", async () => {
            let wrapper = await mountDatasetView("details");
            expect(wrapper.props().tab).toBe("details");

            wrapper = await mountDatasetView("visualize");
            expect(wrapper.props().tab).toBe("visualize");

            wrapper = await mountDatasetView("edit");
            expect(wrapper.props().tab).toBe("edit");

            wrapper = await mountDatasetView("error", { dataset: errorDataset });
            expect(wrapper.props().tab).toBe("error");
        });

        it("updates when tab prop changes", async () => {
            const wrapper = await mountDatasetView("details");
            expect(wrapper.props().tab).toBe("details");

            await wrapper.setProps({ tab: "visualize" });
            await flushPromises();
            expect(wrapper.props().tab).toBe("visualize");

            await wrapper.setProps({ tab: "edit" });
            await flushPromises();
            expect(wrapper.props().tab).toBe("edit");
        });

        it("includes preview tab for dataset viewing", async () => {
            const wrapper = await mountDatasetView("preview");

            expect(wrapper.vm.$props.tab).toBe("preview");

            const datasetStore = wrapper.vm.$pinia.state.value.datasetStore;
            const dataset = datasetStore.storedDatasets[DATASET_ID];
            expect(dataset).toBeDefined();
        });
    });

    describe("Explore tab", () => {
        const exploreTabSelector = ".nav-item[title='Launch interactive tools that accept this dataset']";
        const EXPLORE_UNAVAILABLE = "Interactive tools are not available for this dataset.";

        it("shows the Explore tab when interactive tools are enabled", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("preview");
            const exploreTab = wrapper.find(exploreTabSelector);
            expect(exploreTab.exists()).toBe(true);
            expect(exploreTab.text()).toContain("Explore");
        });

        it("hides the Explore tab when interactive tools are disabled", async () => {
            mockConfig.value = { interactivetools_enable: false };
            const wrapper = await mountDatasetView("preview");
            expect(wrapper.find(exploreTabSelector).exists()).toBe(false);
        });

        it("hides the Explore tab for datasets that are not ok", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("error", { dataset: errorDataset });
            expect(wrapper.find(exploreTabSelector).exists()).toBe(false);
        });

        it("renders DatasetExplore on the explore tab", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore");
            const explore = wrapper.findComponent(DatasetExplore);
            expect(explore.exists()).toBe(true);
            expect(explore.props("datasetId")).toBe(DATASET_ID);
            expect(explore.props("datasetExtension")).toBe("txt");
        });

        it("remounts DatasetExplore when the dataset changes", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore");
            const firstUid = wrapper.findComponent(DatasetExplore).vm.$.uid;

            const otherId = "other_dataset_id";
            wrapper.vm.$pinia.state.value.datasetStore.storedDatasets[otherId] = { ...mockDataset, id: otherId };
            await wrapper.setProps({ datasetId: otherId });
            await flushPromises();

            const explore = wrapper.findComponent(DatasetExplore);
            expect(explore.props("datasetId")).toBe(otherId);
            expect(explore.vm.$.uid).not.toBe(firstUid);
        });

        it("does not render DatasetExplore on the explore tab when interactive tools are disabled", async () => {
            mockConfig.value = { interactivetools_enable: false };
            const wrapper = await mountDatasetView("explore");
            expect(wrapper.findComponent(DatasetExplore).exists()).toBe(false);
            expect(wrapper.find(".tab-content-panel").text()).toContain(EXPLORE_UNAVAILABLE);
        });

        it("shows the not available message on the explore tab for a dataset that is not ok", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore", { dataset: errorDataset });
            expect(wrapper.findComponent(DatasetExplore).exists()).toBe(false);
            expect(wrapper.find(".tab-content-panel").text()).toContain(EXPLORE_UNAVAILABLE);
        });

        it("does not show the not available message while the config is loading", async () => {
            mockConfigLoaded.value = false;
            const wrapper = await mountDatasetView("explore");
            expect(wrapper.find(".tab-content-panel").text()).not.toContain(EXPLORE_UNAVAILABLE);
        });

        it("does not show the not available message when the explore tab is available", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore");
            expect(wrapper.find(".tab-content-panel").text()).not.toContain(EXPLORE_UNAVAILABLE);
        });
    });

    describe("Purged datasets", () => {
        it("disables the edit tab and explains why", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: purgedDataset });

            const editTab = wrapper.find(".dataset-edit-tab");
            expect(editTab.attributes("title")).toBe("This dataset has been purged and cannot be edited");
            // BLink is stubbed, so the disabled prop shows as an attribute rather than as bootstrap's class.
            expect(editTab.find(".nav-link").attributes("disabled")).toBe("true");
            expect(wrapper.find("[data-label='Database/Build']").element.tagName).toBe("SPAN");
        });

        it("keeps the edit tab available for datasets that are not purged", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: detailedDataset });

            const editTab = wrapper.find(".dataset-edit-tab");
            expect(editTab.attributes("title")).toBe("Edit dataset attributes and metadata");
            expect(editTab.find(".nav-link").attributes("disabled")).not.toBe("true");
            expect(wrapper.find("[data-label='Database/Build']").element.tagName).toBe("A");
        });
    });

    describe("Error state handling", () => {
        it("shows error tab for datasets with error state", async () => {
            const wrapper = await mountDatasetView("error", { dataset: errorDataset });

            const router = wrapper.vm.$router;
            expect(router.replace).not.toHaveBeenCalled();

            // Check that we're viewing the error tab
            expect(wrapper.vm.$props.tab).toBe("error");
        });

        it("shows error tab for datasets with failed_metadata state", async () => {
            const wrapper = await mountDatasetView("error", { dataset: failedMetadataDataset });

            const router = wrapper.vm.$router;
            expect(router.replace).not.toHaveBeenCalled();

            // Check that we're viewing the error tab
            expect(wrapper.vm.$props.tab).toBe("error");
        });

        it("handles datasets with different states appropriately", async () => {
            // Test uploading state, make sure it doesn't blow up.
            let wrapper = await mountDatasetView("preview", { dataset: uploadingDataset });
            expect(wrapper.exists()).toBe(true);
            expect(wrapper.vm.$props.datasetId).toBe(DATASET_ID);
            expect(wrapper.vm.$props.tab).toBe("preview");

            // Test running state, make sure it doesn't blow up.
            wrapper = await mountDatasetView("preview", { dataset: runningDataset });
            expect(wrapper.exists()).toBe(true);
            expect(wrapper.vm.$props.datasetId).toBe(DATASET_ID);
            expect(wrapper.vm.$props.tab).toBe("preview");

            // Test paused state, make sure it doesn't blow up.
            wrapper = await mountDatasetView("preview", { dataset: pausedDataset });
            expect(wrapper.exists()).toBe(true);
            expect(wrapper.vm.$props.datasetId).toBe(DATASET_ID);
            expect(wrapper.vm.$props.tab).toBe("preview");
        });

        it("blocks the view when the dataset cannot be loaded", async () => {
            server.use(
                http.get("/api/datasets/:dataset_id", ({ response }) => {
                    return response(403).json({ err_msg: "Access denied", err_code: 403002 });
                }),
            );
            const wrapper = await mountLoadingDatasetView({ pendingFetch: false });
            expect(wrapper.find(".alert-heading").text()).toBe("Dataset Not Available");
            expect(wrapper.text()).toContain("Access denied");
            expect(wrapper.find(".dataset-view").exists()).toBe(false);
        });

        it("shows the dataset with a warning when the datatypes fail to load", async () => {
            server.use(
                http.untyped.get("/api/datatypes/types_and_mapping", () =>
                    HttpResponse.json({ err_msg: "Datatypes unavailable", err_code: 500 }, { status: 500 }),
                ),
            );
            const wrapper = await mountDatasetView("preview", { datatypesMapper: null });
            expect(wrapper.text()).not.toContain("Loading dataset details");
            expect(wrapper.find(".dataset-view").exists()).toBe(true);
            expect(wrapper.find(".datatypes-load-error").text()).toContain("Datatypes unavailable");
        });

        it.skip("uses preferred visualization for supported datatypes", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: h5Dataset });
            await flushPromises(); // Wait for preferred visualization check

            // Check that the preferredVisualization was set
            expect(wrapper.vm.preferredVisualization).toBe("h5web");

            // Check that we're using the VisualizationFrame for the preferred visualization
            expect(wrapper.findComponent({ name: "VisualizationFrame" }).exists()).toBe(true);
            expect(wrapper.find("iframe").exists()).toBe(false);
        });

        it("falls back to default preview for unsupported datatypes", async () => {
            const wrapper = await mountDatasetView("preview");
            await flushPromises(); // Wait for preferred visualization check

            // No preferred visualization should be set. `getPreferredVisualization` falls
            // back to `null` (not `undefined`) when nothing is configured.
            expect(wrapper.vm.preferredVisualization).toBeNull();

            // Check that we're using the default iframe
            expect(wrapper.findComponent({ name: "VisualizationFrame" }).exists()).toBe(false);
            expect(wrapper.find("iframe").exists()).toBe(true);
            expect(wrapper.find("iframe").attributes("src")).toBe("blob:http://localhost/test-preview");
        });
    });

    describe("Background refresh", () => {
        it("shows a dataset that is already stored when switching to it", async () => {
            const wrapper = await mountDatasetView("preview");
            const otherDataset = { ...mockDataset, id: "other_dataset_id", name: "Other Dataset" };
            useDatasetStore().saveDatasets([{ ...otherDataset, history_content_type: "dataset" }]);

            await wrapper.setProps({ datasetId: otherDataset.id });
            await flushPromises();
            expect(wrapper.find(".dataset-view").exists()).toBe(true);
            expect(wrapper.find(".dataset-view").text()).toContain("Other Dataset");
        });

        it("keeps showing the edit form while the dataset is fetched again", async () => {
            const wrapper = await mountDatasetView("edit", { dataset: runningDataset });
            server.use(http.get("/api/datasets/:dataset_id", () => new Promise(() => {})));

            saveHistorySummary(mockDataset);
            await flushPromises();

            expect(wrapper.find(".loading-message").exists()).toBe(false);
            expect(wrapper.findComponent({ name: "DatasetAttributes" }).exists()).toBe(true);
        });

        it("waits for the dataset details before showing the preview again", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: runningDataset });
            server.use(http.get("/api/datasets/:dataset_id", () => new Promise(() => {})));

            saveHistorySummary(mockDataset);
            await flushPromises();

            // The preview needs the datatype, which the summary lacks, to tell e.g. HTML from text.
            expect(wrapper.find(".loading-message").exists()).toBe(true);
            expect(wrapper.findComponent({ name: "DatasetDisplay" }).exists()).toBe(false);
        });

        it("waits for datatype details on the first load", async () => {
            let releaseDatatype;
            const datatypeReleased = new Promise((resolve) => {
                releaseDatatype = resolve;
            });
            server.use(
                http.get("/api/datatypes/:datatype", async ({ response }) => {
                    await datatypeReleased;
                    return response(200).json({ extension: "downloadonly", display_behavior: "download" });
                }),
            );
            const wrapper = await mountDatasetView("preview", {
                dataset: { ...mockDataset, file_ext: "downloadonly" },
            });
            expect(wrapper.find(".loading-message").exists()).toBe(true);
            expect(wrapper.find(".dataset-view").exists()).toBe(false);

            releaseDatatype();
            await flushPromises();
            expect(wrapper.find(".auto-download-message").exists()).toBe(true);
        });
    });

    describe("URL and routing", () => {
        it("tests navigation behavior", async () => {
            const wrapper = await mountDatasetView("preview");

            await wrapper.setProps({ tab: "details" });
            await flushPromises();

            expect(wrapper.vm.$props.tab).toBe("details");
        });

        it("formats tab URLs correctly", async () => {
            const previewUrl = `/datasets/${DATASET_ID}`;
            const detailsUrl = `/datasets/${DATASET_ID}/details`;
            const visualizeUrl = `/datasets/${DATASET_ID}/visualize`;
            const editUrl = `/datasets/${DATASET_ID}/edit`;
            const errorUrl = `/datasets/${DATASET_ID}/error`;

            expect(previewUrl).toBe(`/datasets/${DATASET_ID}`);
            expect(detailsUrl).toBe(`/datasets/${DATASET_ID}/details`);
            expect(visualizeUrl).toBe(`/datasets/${DATASET_ID}/visualize`);
            expect(editUrl).toBe(`/datasets/${DATASET_ID}/edit`);
            expect(errorUrl).toBe(`/datasets/${DATASET_ID}/error`);
        });
    });

    describe("Database build", () => {
        it("links the build to the dataset's edit page", async () => {
            const wrapper = await mountDatasetView("preview");
            const link = wrapper.findComponent({ name: "GLink" });
            expect(link.exists()).toBe(true);
            expect(link.text()).toBe("hg38");
            expect(link.props("to")).toBe(`/datasets/${DATASET_ID}/edit`);
        });
    });

    describe("File size", () => {
        it("shows the formatted size as text", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: { ...mockDataset, file_size: 2048 } });
            const size = wrapper.find(".filesize .value");
            expect(size.text()).toBe("2 KB");
            expect(size.find("strong").exists()).toBe(false);
        });
    });
});
