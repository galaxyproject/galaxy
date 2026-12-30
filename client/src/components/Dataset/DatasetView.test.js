import { createTestingPinia } from "@pinia/testing";
import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { http as mswHttp, HttpResponse } from "msw";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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
enableAutoUnmount(afterEach);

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
const purgedDataset = { ...mockDataset, deleted: true, purged: true };
const h5Dataset = { ...mockDataset, file_ext: "h5" };

function setupPinia(datasetStore, datatypesMapper) {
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

async function mountDatasetView(
    tab = "preview",
    { dataset = mockDataset, datatypesMapper = testDatatypesMapper } = {},
) {
    const datasetStore = {
        storedDatasets: dataset ? { [DATASET_ID]: { ...dataset } } : {},
    };
    const pinia = setupPinia(datasetStore, datatypesMapper);

    const router = createTestRouter();
    router.push = vi.fn();
    router.replace = vi.fn();

    const wrapper = mount(DatasetView, {
        props: {
            datasetId: DATASET_ID,
            tab: tab,
        },
        global: withPlugins(getLocalVue(), pinia, router),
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
                template: '<a :href="to"><slot></slot></a>',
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

function findNavItem(wrapper, label) {
    return wrapper.findAll(".nav-item").find((item) => item.text() === label);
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
        vi.stubGlobal("IntersectionObserver", IO);
        vi.stubGlobal("MutationObserver", IO);
        vi.stubGlobal(
            "URL",
            class extends URL {
                static createObjectURL = vi.fn(() => "blob:http://localhost/test-preview");
                static revokeObjectURL = vi.fn();
            },
        );
        server.use(
            http.get("/api/configuration", ({ response }) => response.untyped(HttpResponse.json({}))),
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
            http.get("/api/datatypes/{datatype}", ({ response }) => response.untyped(HttpResponse.json({}))),
        );
    });

    afterEach(() => {
        vi.unstubAllGlobals();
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
            server.use(http.get("/api/datasets/{dataset_id}", () => new Promise(() => {})));
            const wrapper = await mountDatasetView("preview", { dataset: null });
            expect(wrapper.find(".loading-message").exists()).toBe(true);
            expect(wrapper.find(".loading-message").text()).toBe("Loading dataset details...");
            expect(wrapper.find(".dataset-view").exists()).toBe(false);
        });

        it("keeps the open tab while a history update reloads the dataset details", async () => {
            const wrapper = await mountDatasetView("edit");
            expect(wrapper.findComponent({ name: "DatasetAttributes" }).exists()).toBe(true);

            server.use(http.get("/api/datasets/{dataset_id}", () => new Promise(() => {})));
            // A history update stores the changed dataset as a summary, which makes the store fetch its details again
            const summary = { id: DATASET_ID, name: "Test Dataset", state: "ok", history_content_type: "dataset" };
            useDatasetStore().saveDatasets([summary]);
            await flushPromises();

            expect(useDatasetStore().isLoadingDataset(DATASET_ID)).toBe(true);
            expect(wrapper.find(".loading-message").exists()).toBe(false);
            expect(wrapper.findComponent({ name: "DatasetAttributes" }).exists()).toBe(true);
        });

        it("renders dataset information", async () => {
            const wrapper = await mountDatasetView();

            expect(wrapper.vm.$props.datasetId).toBe(DATASET_ID);
            expect(wrapper.vm.$props.tab).toBe("preview");

            const datasetStore = wrapper.vm.$pinia.state.value.datasetStore;
            expect(datasetStore.storedDatasets[DATASET_ID]).toBeDefined();
            expect(datasetStore.storedDatasets[DATASET_ID].name).toBe("Test Dataset");
            expect(wrapper.get(".dataset-name").text()).toBe("Test Dataset");
        });
    });

    describe("Tab navigation functionality", () => {
        it.each([
            { tab: "details", child: "DatasetDetails", dataset: mockDataset },
            { tab: "visualize", child: "VisualizationsList", dataset: mockDataset },
            { tab: "edit", child: "DatasetAttributes", dataset: mockDataset },
            { tab: "error", child: "DatasetError", dataset: errorDataset },
        ])("renders the $tab tab and its $child child", async ({ tab, child, dataset }) => {
            const wrapper = await mountDatasetView(tab, { dataset });

            expect(wrapper.props().tab).toBe(tab);
            expect(wrapper.getComponent({ name: child }).props("datasetId")).toBe(DATASET_ID);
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
        const EXPLORE_UNAVAILABLE = "Interactive tools are not available for this dataset.";

        it("shows the Explore tab when interactive tools are enabled", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("preview");

            expect(findNavItem(wrapper, "Explore").attributes("title")).toBe(
                "Launch interactive tools that accept this dataset",
            );
        });

        it.each([
            { reason: "interactive tools are disabled", enabled: false, dataset: mockDataset },
            { reason: "the dataset is not ok", enabled: true, dataset: errorDataset },
        ])("hides the Explore tab when $reason", async ({ enabled, dataset }) => {
            mockConfig.value = { interactivetools_enable: enabled };
            const wrapper = await mountDatasetView("details", { dataset });

            expect(findNavItem(wrapper, "Details")).toBeDefined();
            expect(findNavItem(wrapper, "Explore")).toBeUndefined();
        });

        it("renders DatasetExplore on the explore tab", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore");

            const explore = wrapper.getComponent(DatasetExplore);
            expect(explore.props("datasetId")).toBe(DATASET_ID);
            expect(explore.props("datasetExtension")).toBe("txt");
            expect(wrapper.find(".tab-content-panel").text()).not.toContain(EXPLORE_UNAVAILABLE);
        });

        it("remounts DatasetExplore when the dataset changes", async () => {
            mockConfig.value = { interactivetools_enable: true };
            const wrapper = await mountDatasetView("explore");
            const firstUid = wrapper.getComponent(DatasetExplore).vm.$.uid;
            const otherDataset = { ...mockDataset, id: "other_dataset_id" };
            useDatasetStore().saveDatasets([{ ...otherDataset, history_content_type: "dataset" }]);

            await wrapper.setProps({ datasetId: otherDataset.id });
            await flushPromises();

            const explore = wrapper.getComponent(DatasetExplore);
            expect(explore.props("datasetId")).toBe(otherDataset.id);
            expect(explore.vm.$.uid).not.toBe(firstUid);
        });

        it.each([
            { reason: "interactive tools are disabled", enabled: false, dataset: mockDataset },
            { reason: "the dataset is not ok", enabled: true, dataset: errorDataset },
        ])("shows the not available message on the explore tab when $reason", async ({ enabled, dataset }) => {
            mockConfig.value = { interactivetools_enable: enabled };
            const wrapper = await mountDatasetView("explore", { dataset });

            expect(wrapper.findComponent(DatasetExplore).exists()).toBe(false);
            expect(wrapper.find(".tab-content-panel").text()).toContain(EXPLORE_UNAVAILABLE);
        });

        it("does not show the not available message while the config is loading", async () => {
            mockConfigLoaded.value = false;
            const wrapper = await mountDatasetView("explore");

            expect(wrapper.find(".tab-content-panel").text()).not.toContain(EXPLORE_UNAVAILABLE);
        });
    });

    describe("Purged datasets", () => {
        it("disables the edit tab and explains why", async () => {
            const wrapper = await mountDatasetView("preview", { dataset: purgedDataset });

            const editTab = findNavItem(wrapper, "Edit");
            expect(editTab.attributes("title")).toBe("This dataset has been purged and cannot be edited");
            // BLink is stubbed, so the disabled prop shows as an attribute rather than as bootstrap's class.
            expect(editTab.find(".nav-link").attributes("disabled")).toBe("true");
            expect(wrapper.find("[data-label='Database/Build']").element.tagName).toBe("SPAN");
        });

        it("keeps the edit tab available for datasets that are not purged", async () => {
            const wrapper = await mountDatasetView("preview");

            const editTab = findNavItem(wrapper, "Edit");
            expect(editTab.attributes("title")).toBe("Edit dataset attributes and metadata");
            expect(editTab.find(".nav-link").attributes("disabled")).not.toBe("true");
            expect(wrapper.find("[data-label='Database/Build']").element.tagName).toBe("A");
        });
    });

    describe("Error state handling", () => {
        it.each([
            { state: "error", dataset: errorDataset },
            { state: "failed_metadata", dataset: failedMetadataDataset },
        ])("keeps the error tab without redirecting for $state datasets", async ({ dataset }) => {
            const wrapper = await mountDatasetView("error", { dataset });

            expect(wrapper.vm.$router.replace).not.toHaveBeenCalled();
            expect(wrapper.props().tab).toBe("error");
            expect(wrapper.getComponent({ name: "DatasetError" }).props("datasetId")).toBe(DATASET_ID);
        });

        it.each(["upload", "running", "paused"])("mounts the preview tab for a %s dataset", async (state) => {
            const wrapper = await mountDatasetView("preview", { dataset: { ...mockDataset, state } });

            expect(wrapper.exists()).toBe(true);
            expect(wrapper.props().datasetId).toBe(DATASET_ID);
            expect(wrapper.props().tab).toBe("preview");
        });

        it("blocks the view when the dataset cannot be loaded", async () => {
            server.use(
                http.get("/api/datasets/:dataset_id", ({ response }) => {
                    return response(403).json({ err_msg: "Access denied", err_code: 403002 });
                }),
            );
            const wrapper = await mountDatasetView("preview", { dataset: null });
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

            // Check that the preferredVisualization was set
            expect(wrapper.vm.preferredVisualization).toBe("h5web");

            // Check that we're using the VisualizationFrame for the preferred visualization
            expect(wrapper.findComponent({ name: "VisualizationFrame" }).exists()).toBe(true);
            expect(wrapper.find("iframe").exists()).toBe(false);
        });

        it("falls back to default preview for unsupported datatypes", async () => {
            const wrapper = await mountDatasetView("preview");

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

        it.each([
            { label: "Preview", dataset: mockDataset, path: `/datasets/${DATASET_ID}/preview` },
            { label: "Details", dataset: mockDataset, path: `/datasets/${DATASET_ID}/details` },
            { label: "Visualize", dataset: mockDataset, path: `/datasets/${DATASET_ID}/visualize` },
            { label: "Edit", dataset: mockDataset, path: `/datasets/${DATASET_ID}/edit` },
            { label: "Error", dataset: errorDataset, path: `/datasets/${DATASET_ID}/error` },
        ])("links the $label tab to $path", async ({ label, dataset, path }) => {
            const wrapper = await mountDatasetView("preview", { dataset });

            expect(findNavItem(wrapper, label).findComponent(".nav-link").props("to")).toBe(path);
        });
    });

    describe("Database build", () => {
        it("links the build to the dataset's edit page", async () => {
            const wrapper = await mountDatasetView("preview");

            const link = wrapper.get("a[data-label='Database/Build']");
            expect(link.text()).toBe("hg38");
            expect(link.attributes("href")).toBe(`/datasets/${DATASET_ID}/edit`);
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
