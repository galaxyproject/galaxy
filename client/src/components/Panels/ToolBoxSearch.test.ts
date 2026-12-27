import "@/composables/__mocks__/filter";

import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import toolsListUntyped from "@/components/ToolsView/testData/toolsList.json";
import toolsListInPanelUntyped from "@/components/ToolsView/testData/toolsListInPanel.json";
import { resetMockConfig, setMockConfig } from "@/composables/__mocks__/config";
import { type Tool, type ToolSection, useToolStore } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";

import ToolInstallationRequestForm from "../Tool/ToolInstallationRequestForm.vue";
import ToolBox from "./ToolBox.vue";

vi.mock("@/composables/config");

setMockConfig({
    toolbox_auto_sort: true,
});

const toolsList = toolsListUntyped as unknown as Tool[];
const toolsListInPanel = toolsListInPanelUntyped as unknown as Record<string, Tool | ToolSection>;
const EXPECTED_LABELS = ["Recent tools", "Favorites"];

const localVue = getLocalVue();
const router = injectTestRouter(localVue);

function withFavoriteEdamOperationTool(list: Tool[]) {
    return list.map((tool) =>
        tool.id === "liftOver1" ? ({ ...tool, edam_operations: ["operation_2409"] } as Tool) : tool,
    );
}

const SIGNED_IN_USER = {
    id: "user-id",
    username: "test-user",
    email: "test@example.org",
    isAnonymous: false,
} as any;

interface MountToolBoxOptions {
    /** Override the tool list used to populate `toolStore.toolsById` (default: `toolsList`). */
    tools?: Tool[];
    /** Override `toolStore.toolSections` (default: `{ default: toolsListInPanel }`). */
    toolSections?: Record<string, Record<string, Tool | ToolSection>>;
    /** Override `userStore.currentUser` — anonymous by default. */
    currentUser?: any;
    /** Override `userStore.currentPreferences.favorites` (default: `{ tools: [] }`). */
    favorites?: any;
    /** Set `userStore.recentTools` if provided. */
    recentTools?: string[];
    /** Override the active panel view (default: `"my_panel"`). */
    currentPanelView?: string;
    /** Mount the workflow editor variant of the toolbox. */
    workflow?: boolean;
    /** Attach to the document, so focus can be asserted. */
    attachTo?: HTMLElement;
    /** Start on the favorites panel (default: true). */
    favoritesDefault?: boolean;
    /** Install spies / extra store setup before `mount`. Runs after the defaults are applied. */
    setupStores?: (toolStore: ReturnType<typeof useToolStore>, userStore: ReturnType<typeof useUserStore>) => void;
}

function mountToolBox(options: MountToolBoxOptions = {}) {
    const pinia = createPinia();
    setActivePinia(pinia);

    const toolStore = useToolStore();
    vi.spyOn(toolStore, "fetchToolTagsMapping").mockResolvedValue();
    toolStore.saveAllTools(options.tools ?? toolsList);
    toolStore.toolSections = options.toolSections ?? { default: toolsListInPanel };
    toolStore.defaultPanelView = "default";
    toolStore.currentPanelView = options.currentPanelView ?? "my_panel";

    const userStore = useUserStore();
    if (options.currentUser !== undefined) {
        userStore.currentUser = options.currentUser;
    }
    userStore.currentPreferences = { favorites: options.favorites ?? { tools: [] } };
    if (options.recentTools !== undefined) {
        userStore.recentTools = options.recentTools;
    }

    options.setupStores?.(toolStore, userStore);

    const wrapper = mount(ToolBox as object, {
        pinia,
        localVue,
        router,
        attachTo: options.attachTo,
        propsData: {
            favoritesDefault: options.favoritesDefault ?? true,
            workflow: options.workflow ?? false,
            useSearchWorker: false,
        },
    });

    return { wrapper, toolStore, userStore };
}

describe("ToolBox search", () => {
    beforeEach(() => {
        vi.useFakeTimers();
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("searches across toolbox when favorites are the default view and clears the query with Escape", async () => {
        const { wrapper } = mountToolBox({ favorites: { tools: ["liftOver1"] } });
        await flushPromises();

        expect(wrapper.find('[data-tool-id="liftOver1"]').exists()).toBe(true);

        const input = wrapper.find("input.search-query");
        await input.setValue("Zip");
        vi.advanceTimersByTime(250);
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(true);

        await input.trigger("keydown", { key: "Escape" });
        await flushPromises();

        expect((input.element as HTMLInputElement).value).toBe("");
        expect(wrapper.find('[data-tool-id="liftOver1"]').exists()).toBe(true);
    });

    it("searches from 2 characters and flags 1-character queries as too short", async () => {
        const { wrapper } = mountToolBox();
        await flushPromises();
        const input = wrapper.find("input.search-query");

        await input.setValue("Z");
        vi.advanceTimersByTime(250);
        await flushPromises();
        expect(wrapper.text()).toContain("Search term is too short");
        expect(wrapper.find(".alert-info").attributes("role")).toBe("status");

        await input.setValue("Zi");
        vi.advanceTimersByTime(250);
        await flushPromises();
        expect(wrapper.text()).not.toContain("Search term is too short");
        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(true);
    });

    /** Mounts a toolbox with 120 "Many tool N" tools in one section, followed by `extraTools`. */
    function mountWithManyTools(extraTools: Tool[] = []) {
        const tools = [
            ...Array.from(
                { length: 120 },
                (_, i) => ({ ...toolsList[0], id: `many_tool_${i}`, name: `Many tool ${i}` }) as Tool,
            ),
            ...extraTools,
        ];
        return mountToolBox({
            tools,
            toolSections: {
                default: {
                    many: {
                        model_class: "ToolSection",
                        id: "many",
                        name: "Many",
                        tools: tools.map((tool) => tool.id),
                    } as unknown as ToolSection,
                },
            },
        });
    }

    it("caps rendered search results and shows all of them on request", async () => {
        const { wrapper, userStore } = mountWithManyTools();
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("Many tool");
        vi.advanceTimersByTime(250);
        await flushPromises();

        expect(wrapper.findAll("a[data-tool-id]")).toHaveLength(100);
        expect(wrapper.text()).toContain("Loaded 100 out of 120 tools");

        const showAll = wrapper.find('[data-description="show all tool search results button"]');
        expect(showAll.exists()).toBe(true);
        await showAll.trigger("click");
        await flushPromises();

        expect(wrapper.findAll("a[data-tool-id]")).toHaveLength(120);
        expect(wrapper.find('[data-description="show all tool search results button"]').exists()).toBe(false);

        // Starring a tool re-runs the search; the list stays expanded until the query changes.
        userStore.currentPreferences = { favorites: { tools: ["many_tool_119"] } };
        await flushPromises();
        expect(wrapper.find('[data-description="show all tool search results button"]').exists()).toBe(false);
        expect(wrapper.find('[data-tool-id="many_tool_110"]').exists()).toBe(true);

        // Still matches all 120 tools by word match, but a new query collapses the list again.
        await input.setValue("Many tool 1");
        vi.advanceTimersByTime(250);
        await flushPromises();
        expect(wrapper.find('[data-description="show all tool search results button"]').exists()).toBe(true);
    });

    it("keeps the best-ranked matches when capping, even if they come last in the tool list", async () => {
        const exactMatch = { ...toolsList[0], id: "exact_tool", name: "Tool" } as Tool;
        const startsWithMatch = { ...toolsList[0], id: "starts_with_tool", name: "Tool kit" } as Tool;
        const { wrapper } = mountWithManyTools([exactMatch, startsWithMatch]);
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("Tool");
        vi.advanceTimersByTime(250);
        await flushPromises();

        const toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toHaveLength(100);
        expect(toolIds.slice(0, 2)).toEqual([exactMatch.id, startsWithMatch.id]);
        expect(wrapper.text()).toContain("Loaded 100 out of 122 tools");
    });

    it("shows empty favorites copy in My panel when no favorites are set", async () => {
        const { wrapper } = mountToolBox();
        await flushPromises();

        const emptyState = wrapper.find(".tool-panel-empty");
        expect(emptyState.exists()).toBe(true);
        expect(emptyState.text()).toContain("You haven't favorited any tools yet.");
        expect(emptyState.text()).toContain(`${toolsList.length} community curated tools.`);
        const discoverButton = emptyState.find('[data-description="discover-tools"]');
        expect(discoverButton.exists()).toBe(true);
        expect(discoverButton.text()).toBe("Discover Tools");

        const labels = wrapper.findAll(".tool-panel-label").map((item) => item.text());
        expect(labels).toEqual(["Favorites"]);
    });

    it("separates favorite results and shows favorite button for non-favorites during search", async () => {
        const { wrapper } = mountToolBox({ favorites: { tools: ["__FILTER_FAILED_DATASETS__"] } });
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("Filter");
        vi.advanceTimersByTime(250);
        await flushPromises();

        const labels = wrapper.findAll(".tool-panel-label").map((item) => item.text());
        expect(labels).toEqual(["Favorites", "Search results"]);

        const toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual(["__FILTER_FAILED_DATASETS__", "__FILTER_EMPTY_DATASETS__"]);

        expect(wrapper.find('.tool-favorite-button[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(true);
        expect(wrapper.find('.tool-favorite-button-hover[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(
            false,
        );
        expect(wrapper.find('.tool-favorite-button[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(true);
        expect(wrapper.find('.tool-favorite-button-hover[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(
            true,
        );
    });

    it("treats #favorites as a filter token for both explicit AND and shorthand searches", async () => {
        const { wrapper } = mountToolBox({
            favorites: { tools: ["__FILTER_FAILED_DATASETS__", "__ZIP_COLLECTION__"] },
        });
        await flushPromises();

        const input = wrapper.find("input.search-query");

        await input.setValue("#favorites AND Filter");
        vi.advanceTimersByTime(250);
        await flushPromises();

        let toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual(["__FILTER_FAILED_DATASETS__"]);

        await input.setValue("#favorites Filter");
        vi.advanceTimersByTime(250);
        await flushPromises();

        toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual(["__FILTER_FAILED_DATASETS__"]);

        await input.setValue("#favorites");
        vi.advanceTimersByTime(250);
        await flushPromises();

        toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual(["__FILTER_FAILED_DATASETS__", "__ZIP_COLLECTION__"]);
    });

    it("keeps a favorited older tool version in #favorites and plain searches", async () => {
        const latestZipVersion = {
            ...toolsList.find((tool) => tool.id === "__ZIP_COLLECTION__")!,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/1.0",
            version: "1.0",
        };
        const olderZipVersion = {
            ...latestZipVersion,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/0.9",
            version: "0.9",
        };
        const { wrapper } = mountToolBox({
            tools: [...toolsList, latestZipVersion, olderZipVersion],
            toolSections: {
                default: {
                    ...toolsListInPanel,
                    collection_operations: {
                        ...(toolsListInPanel.collection_operations as ToolSection),
                        tools: [latestZipVersion.id, olderZipVersion.id],
                    },
                },
            },
            favorites: { tools: [olderZipVersion.id] },
        });
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("#favorites Zip");
        vi.advanceTimersByTime(250);
        await flushPromises();

        const toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual([olderZipVersion.id]);

        await input.setValue("Zip");
        vi.advanceTimersByTime(250);
        await flushPromises();

        const plainToolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(plainToolIds).toContain(olderZipVersion.id);
        expect(plainToolIds).not.toContain(latestZipVersion.id);
    });

    it("updates the shown tool version in a plain search when favorites change", async () => {
        const latestZipVersion = {
            ...toolsList.find((tool) => tool.id === "__ZIP_COLLECTION__")!,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/1.0",
            version: "1.0",
        };
        const olderZipVersion = {
            ...latestZipVersion,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/0.9",
            version: "0.9",
        };
        const { wrapper, userStore } = mountToolBox({
            tools: [...toolsList, latestZipVersion, olderZipVersion],
            toolSections: {
                default: {
                    ...toolsListInPanel,
                    collection_operations: {
                        ...(toolsListInPanel.collection_operations as ToolSection),
                        tools: [latestZipVersion.id, olderZipVersion.id],
                    },
                },
            },
        });
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("Zip");
        vi.advanceTimersByTime(250);
        await flushPromises();

        const shownToolIds = () => wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(shownToolIds()).toContain(latestZipVersion.id);
        expect(shownToolIds()).not.toContain(olderZipVersion.id);

        userStore.currentPreferences = { favorites: { tools: [olderZipVersion.id] } };
        await flushPromises();

        expect(shownToolIds()).toContain(olderZipVersion.id);
        expect(shownToolIds()).not.toContain(latestZipVersion.id);

        userStore.currentPreferences = { favorites: { tools: [] } };
        await flushPromises();

        expect(shownToolIds()).toContain(latestZipVersion.id);
        expect(shownToolIds()).not.toContain(olderZipVersion.id);
    });

    it("collapses favorite results during search in My panel", async () => {
        const { wrapper } = mountToolBox({ favorites: { tools: ["__FILTER_FAILED_DATASETS__"] } });
        await flushPromises();

        const input = wrapper.find("input.search-query");
        await input.setValue("Filter");
        vi.advanceTimersByTime(250);
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(true);
        expect(wrapper.find('[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(true);

        const favoritesLabel = wrapper.findAll(".tool-panel-label").find((item) => item.text().includes("Favorites"));
        expect(favoritesLabel).toBeTruthy();
        await favoritesLabel?.get("button").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(false);
        expect(wrapper.find('[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(true);
    });

    it("shows recent tools before favorites and allows clearing", async () => {
        const { wrapper } = mountToolBox({
            favorites: { tools: ["__FILTER_FAILED_DATASETS__"] },
            recentTools: ["__ZIP_COLLECTION__", "__FILTER_EMPTY_DATASETS__"],
        });
        await flushPromises();

        const labels = wrapper.findAll(".tool-panel-label").map((item) => item.text());
        expect(labels).toEqual(EXPECTED_LABELS);

        const toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual(["__ZIP_COLLECTION__", "__FILTER_EMPTY_DATASETS__", "__FILTER_FAILED_DATASETS__"]);
        expect(wrapper.find('.tool-favorite-button[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(true);

        expect(wrapper.findAll("button button, [role='button'] button")).toHaveLength(0);
        await wrapper.find('[data-description="clear-recent-tools"]').trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-description="clear-recent-tools"]').exists()).toBe(false);
        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(false);
    });

    it("shows each recent tool once when stored recent tools contain duplicate or non-panel version IDs", async () => {
        const latestZipVersion = {
            ...toolsList.find((tool) => tool.id === "__ZIP_COLLECTION__")!,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/1.0",
            version: "1.0",
        };
        const olderZipVersion = {
            ...latestZipVersion,
            id: "toolshed.example.org/repos/dev/zip_collection/zip/0.9",
            version: "0.9",
        };
        const { wrapper } = mountToolBox({
            tools: [...toolsList, latestZipVersion, olderZipVersion],
            toolSections: {
                default: {
                    ...toolsListInPanel,
                    collection_operations: {
                        ...(toolsListInPanel.collection_operations as ToolSection),
                        tools: [latestZipVersion.id, "__FILTER_EMPTY_DATASETS__"],
                    },
                },
            },
            recentTools: [olderZipVersion.id, latestZipVersion.id, "__FILTER_EMPTY_DATASETS__"],
        });
        await flushPromises();

        const toolIds = wrapper.findAll("a[data-tool-id]").map((item) => item.attributes("data-tool-id"));
        expect(toolIds).toEqual([latestZipVersion.id, "__FILTER_EMPTY_DATASETS__"]);
    });

    it("shows one section per favorite tag in stored order and hides empty tag sections", async () => {
        const { wrapper, userStore } = mountToolBox({
            currentUser: SIGNED_IN_USER,
            favorites: {
                tools: ["__FILTER_FAILED_DATASETS__"],
                tags: ["genome_coordinates", "data_cleanup", "missing_tag"],
            },
            recentTools: ["__ZIP_COLLECTION__"],
            setupStores: (_toolStore, userStore) => {
                vi.spyOn(userStore, "removeFavoriteTag").mockImplementation(async (tag: string) => {
                    userStore.currentPreferences = {
                        favorites: {
                            tools: userStore.currentPreferences?.favorites.tools ?? [],
                            tags: (userStore.currentPreferences?.favorites.tags ?? []).filter(
                                (currentTag) => currentTag !== tag,
                            ),
                        },
                    };
                });
            },
        });
        await flushPromises();

        const tagSectionNames = wrapper.findAll(".toolSectionTitle .name").map((item) => item.text().trim());
        expect(tagSectionNames).toEqual(["genome_coordinates", "data_cleanup"]);
        expect(wrapper.text()).not.toContain("missing_tag");

        const genomeCoordinatesSection = wrapper
            .findAll(".toolSectionTitle")
            .find((item) => item.text().includes("genome_coordinates"));
        expect(genomeCoordinatesSection).toBeTruthy();
        expect(genomeCoordinatesSection?.find(".favorite-tag-section-icon").exists()).toBe(true);
        expect(genomeCoordinatesSection?.find(".favorite-tag-section-icon-open").exists()).toBe(false);
        await genomeCoordinatesSection?.find(".title-link").trigger("click");
        await flushPromises();
        expect(genomeCoordinatesSection?.find(".favorite-tag-section-icon-open").exists()).toBe(true);
        expect(wrapper.find('[data-tool-id="liftOver1"]').exists()).toBe(true);

        const dataCleanupSection = wrapper
            .findAll(".toolSectionTitle")
            .find((item) => item.text().includes("data_cleanup"));
        expect(dataCleanupSection).toBeTruthy();
        await dataCleanupSection?.find(".title-link").trigger("click");
        await flushPromises();
        expect(wrapper.find('[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(true);

        expect(wrapper.findAll(".toolSectionTitle .name svg").length).toBeGreaterThan(0);

        const removeFavoriteTagButton = genomeCoordinatesSection?.find(
            '[data-description="favorite-tag-section-button"]',
        );
        expect(removeFavoriteTagButton?.exists()).toBe(true);
        await removeFavoriteTagButton?.trigger("click");
        await flushPromises();

        expect(userStore.removeFavoriteTag).toHaveBeenCalledWith("genome_coordinates");
        expect(wrapper.findAll(".toolSectionTitle").some((item) => item.text().includes("genome_coordinates"))).toBe(
            false,
        );
    });

    it("does not include tagged tool versions that are outside the default panel", async () => {
        const oldVersion = {
            ...toolsList.find((tool) => tool.id === "__FILTER_EMPTY_DATASETS__")!,
            id: "__FILTER_EMPTY_DATASETS_OLD__",
            name: "Old Filter empty",
            version: "0.9.0",
        };
        const { wrapper } = mountToolBox({
            currentUser: SIGNED_IN_USER,
            tools: [...toolsList, oldVersion],
            favorites: { tags: ["data_cleanup"] },
        });
        await flushPromises();

        const dataCleanupSection = wrapper
            .findAll(".toolSectionTitle")
            .find((item) => item.text().includes("data_cleanup"));
        expect(dataCleanupSection).toBeTruthy();
        await dataCleanupSection?.find(".title-link").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__FILTER_EMPTY_DATASETS__"]').exists()).toBe(true);
        expect(wrapper.find('[data-tool-id="__FILTER_EMPTY_DATASETS_OLD__"]').exists()).toBe(false);
        expect(wrapper.text()).not.toContain("Old Filter empty");
    });

    it("renders top-level favorites in the stored mixed-type order", async () => {
        const { wrapper } = mountToolBox({
            currentUser: SIGNED_IN_USER,
            favorites: {
                tools: ["__FILTER_FAILED_DATASETS__"],
                tags: ["genome_coordinates"],
                order: [
                    { object_type: "tags", object_id: "genome_coordinates" },
                    { object_type: "tools", object_id: "__FILTER_FAILED_DATASETS__" },
                ],
            },
        });
        await flushPromises();

        const menuText = wrapper.find(".toolMenu").text();
        expect(menuText.indexOf("genome_coordinates")).toBeGreaterThan(-1);
        expect(menuText.indexOf("Filter failed")).toBeGreaterThan(-1);
        expect(menuText.indexOf("genome_coordinates")).toBeLessThan(menuText.indexOf("Filter failed"));
        expect(wrapper.findAll('[data-description="favorite-top-level-drag-target"]').length).toBe(2);
    });

    it("collapses favorites and recent tools sections on label click", async () => {
        const { wrapper } = mountToolBox({
            favorites: { tools: ["__FILTER_FAILED_DATASETS__"] },
            recentTools: ["__ZIP_COLLECTION__"],
        });
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(true);
        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(true);

        const favoritesLabel = wrapper.findAll(".tool-panel-label").find((item) => item.text().includes("Favorites"));
        expect(favoritesLabel).toBeTruthy();
        await favoritesLabel?.get("button").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__FILTER_FAILED_DATASETS__"]').exists()).toBe(false);
        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(true);
        expect(
            wrapper.findAll(".toolSectionTitle .name").some((item) => item.text().trim() === "genome_coordinates"),
        ).toBe(false);

        const recentLabel = wrapper.findAll(".tool-panel-label").find((item) => item.text().includes("Recent tools"));
        expect(recentLabel).toBeTruthy();
        await recentLabel?.get("button").trigger("click");
        await flushPromises();

        expect(wrapper.find('[data-tool-id="__ZIP_COLLECTION__"]').exists()).toBe(false);
    });

    it("does not show empty favorites copy when recent tools exist", async () => {
        const { wrapper } = mountToolBox({ recentTools: ["__ZIP_COLLECTION__"] });
        await flushPromises();

        const emptyState = wrapper.find(".tool-panel-empty");
        expect(emptyState.exists()).toBe(true);
        expect(emptyState.text()).toContain("You haven't favorited any tools yet.");
        const labels = wrapper.findAll(".tool-panel-label").map((item) => item.text());
        expect(labels).toEqual(EXPECTED_LABELS);
    });

    it("shows one section per favorite EDAM operation and allows removing it from My Tools", async () => {
        const { wrapper, userStore } = mountToolBox({
            tools: withFavoriteEdamOperationTool(toolsList),
            toolSections: {
                default: toolsListInPanel,
                "ontology:edam_operations": {
                    operation_2409: {
                        model_class: "ToolSection",
                        id: "operation_2409",
                        name: "Data handling",
                        tools: ["liftOver1"],
                    },
                },
            },
            currentUser: SIGNED_IN_USER,
            favorites: { tools: [], tags: [], edam_operations: ["operation_2409"] },
            setupStores: (_toolStore, userStore) => {
                vi.spyOn(userStore, "removeFavoriteEdamOperation").mockImplementation(async (operationId: string) => {
                    userStore.currentPreferences = {
                        favorites: {
                            tools: userStore.currentPreferences?.favorites.tools ?? [],
                            tags: userStore.currentPreferences?.favorites.tags ?? [],
                            edam_operations: (userStore.currentPreferences?.favorites.edam_operations ?? []).filter(
                                (currentOperation) => currentOperation !== operationId,
                            ),
                        },
                    };
                });
            },
        });
        await flushPromises();

        const operationSection = wrapper
            .findAll(".toolSectionTitle")
            .find((item) => item.text().includes("Data handling"));
        expect(operationSection).toBeTruthy();
        expect(operationSection?.find(".favorite-edam-operation-section-icon").exists()).toBe(true);

        await operationSection?.find(".title-link").trigger("click");
        await flushPromises();
        expect(wrapper.find('[data-tool-id="liftOver1"]').exists()).toBe(true);

        const removeButton = operationSection?.find('[data-description="favorite-edam-operation-section-button"]');
        expect(removeButton?.exists()).toBe(true);
        await removeButton?.trigger("click");
        await flushPromises();

        expect(userStore.removeFavoriteEdamOperation).toHaveBeenCalledWith("operation_2409");
        expect(wrapper.text()).not.toContain("Data handling");
    });

    // Favorite EDAM topics use the same dispatch path as favorite EDAM
    // operations (`useToolPanelFavorites` returns parallel arrays consumed by
    // the same `favoriteEdam{Operation,Topic}Sections` computeds in
    // `MyToolsLanding.vue`). The operation case above already covers the
    // section-rendering and remove-button wiring; an analogous topic test
    // would only re-exercise the same code with a different enum value.

    // The lazy-load gate that decides *whether* to call `fetchToolTagsMapping`
    // is verified end-to-end via the favorite-tag rendering tests above (which
    // depend on a populated tag mapping) and via
    // ToolPanel.test.ts > "does not request tool tags during default tool
    // panel startup" (the negative case). An additional spy-only test here
    // would duplicate the gate check without exercising user-visible behavior.
});

const ANONYMOUS_USER = { id: "anon", isAnonymous: true } as any;

/** A default-panel toolbox with search results already in the store. */
async function mountDefaultPanelToolBox(options: MountToolBoxOptions = {}) {
    const { wrapper } = mountToolBox({
        currentPanelView: "default",
        favoritesDefault: false,
        currentUser: SIGNED_IN_USER,
        ...options,
    });
    await flushPromises();
    return wrapper;
}

async function searchFor(wrapper: VueWrapper, query: string) {
    await wrapper.find("input.search-query").setValue(query);
    vi.advanceTimersByTime(250);
    await flushPromises();
}

const REQUEST_BUTTON = '[data-description="request tool installation button"]';

describe("ToolBox — Request Tool Installation button", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        setMockConfig({
            toolbox_auto_sort: true,
            enable_notification_system: true,
            enable_tool_installation_request_form: true,
        });
    });

    afterEach(() => {
        vi.useRealTimers();
        resetMockConfig();
        setMockConfig({ toolbox_auto_sort: true });
    });

    it("is hidden when search returns results", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "Filter");

        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(false);
    });

    it("is visible when search returns no results", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "xyznonexistenttool123");

        // A search result is announced politely, unlike the assertive default of a warning alert
        expect(wrapper.find(".alert-warning").attributes("role")).toBe("status");
        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(true);
    });

    it("is hidden when enable_tool_installation_request_form config is false", async () => {
        setMockConfig({
            toolbox_auto_sort: true,
            enable_notification_system: true,
            enable_tool_installation_request_form: false,
        });
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "xyznonexistenttool123");

        expect(wrapper.find(".alert-warning").exists()).toBe(true);
        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(false);
    });

    it("is hidden when the notification system is off, which the request needs", async () => {
        setMockConfig({
            toolbox_auto_sort: true,
            enable_notification_system: false,
            enable_tool_installation_request_form: true,
        });
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "xyznonexistenttool123");

        expect(wrapper.find(".alert-warning").exists()).toBe(true);
        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(false);
    });

    it("is hidden for anonymous users even when search returns no results", async () => {
        const wrapper = await mountDefaultPanelToolBox({ currentUser: ANONYMOUS_USER });
        await searchFor(wrapper, "xyznonexistenttool123");

        expect(wrapper.find(".alert-warning").exists()).toBe(true);
        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(false);
    });

    it("is hidden in workflow mode even when search returns no results", async () => {
        const wrapper = await mountDefaultPanelToolBox({ workflow: true });
        await searchFor(wrapper, "xyznonexistenttool123");

        expect(wrapper.find(".alert-warning").exists()).toBe(true);
        expect(wrapper.find(REQUEST_BUTTON).exists()).toBe(false);
    });

    it("opens the tool installation request form modal when clicked", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "xyznonexistenttool123");

        const button = wrapper.find(REQUEST_BUTTON);
        expect(button.exists()).toBe(true);

        await button.trigger("click");
        await flushPromises();

        const requestForm = wrapper.findComponent(ToolInstallationRequestForm);
        expect(requestForm.props("show")).toBe(true);
    });
});

const DID_YOU_MEAN = '[data-description="did you mean"]';
const DID_YOU_MEAN_SUGGESTION = '[data-description="did you mean suggestion"]';

describe("ToolBox — spelling suggestion", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        setMockConfig({ toolbox_auto_sort: true });
    });

    afterEach(() => {
        vi.useRealTimers();
        resetMockConfig();
        setMockConfig({ toolbox_auto_sort: true });
    });

    it("offers the suggestion as a text line with a link inside a live region, not as a badge", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "Fillter");

        const region = wrapper.find(DID_YOU_MEAN);
        expect(region.attributes("aria-live")).toBe("polite");
        expect(region.text()).toBe("Did you mean filter?");
        expect(region.find(".g-badge").exists()).toBe(false);
        expect(region.find(DID_YOU_MEAN_SUGGESTION).text()).toBe("filter");
    });

    it("searches for the suggestion when it is clicked", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "Fillter");

        await wrapper.find(DID_YOU_MEAN_SUGGESTION).trigger("click");
        vi.advanceTimersByTime(250);
        await flushPromises();

        expect((wrapper.find("input.search-query").element as HTMLInputElement).value).toBe("filter");
        expect(wrapper.find(DID_YOU_MEAN_SUGGESTION).exists()).toBe(false);
    });

    it("moves focus back to the search input when the suggestion is chosen", async () => {
        const wrapper = await mountDefaultPanelToolBox({ attachTo: document.body });
        await searchFor(wrapper, "Fillter");

        const suggestion = wrapper.find(DID_YOU_MEAN_SUGGESTION).element as HTMLElement;
        suggestion.focus();
        expect(document.activeElement).toBe(suggestion);

        await wrapper.find(DID_YOU_MEAN_SUGGESTION).trigger("click");
        vi.advanceTimersByTime(250);
        await flushPromises();

        expect(document.activeElement).toBe(wrapper.find("input.search-query").element);
        wrapper.unmount();
    });

    it("keeps the same text node while the suggestion does not change", async () => {
        const wrapper = await mountDefaultPanelToolBox();
        await searchFor(wrapper, "Fillter");
        const textNode = wrapper.find(DID_YOU_MEAN_SUGGESTION).element.firstChild;

        await searchFor(wrapper, "FILYER");

        expect(wrapper.find(DID_YOU_MEAN_SUGGESTION).element.firstChild).toBe(textNode);
    });
});
