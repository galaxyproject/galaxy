import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import toolsListUntyped from "@/components/ToolsView/testData/toolsList.json";
import toolsListInPanelUntyped from "@/components/ToolsView/testData/toolsListInPanel.json";
import { useUserLocalStorage } from "@/composables/userLocalStorage";
import { type ToolPanelItem, useToolStore } from "@/stores/toolStore";

import viewsListJson from "./testData/viewsList.json";
import { getUniqueToolIdsInPanel } from "./utilities";

import ToolPanel from "./ToolPanel.vue";

interface ToolPanelView {
    id: string;
    model_class: string;
    name: string;
    description: string | null;
    view_type: string;
    searchable: boolean;
}

const localVue = getLocalVue();
const { server, http } = useServerMock();

const toolsList = toolsListUntyped;
const toolsListInPanel = toolsListInPanelUntyped as unknown as Record<string, ToolPanelItem>;

const TEST_PANELS_URI = "/api/tool_panels";
const DEFAULT_VIEW_ID = "default";
const PANEL_VIEW_ERR_MSG = "Error loading panel view";

const firstTool = toolsList[0];
const toolsListWithExtraVersion = [...toolsList, { ...firstTool, id: `${firstTool?.id}/0.9`, version: "0.9" }];

vi.mock("@/composables/config");

vi.mock("@/composables/userLocalStorage", () => ({
    useUserLocalStorage: vi.fn((_key: string, initialValue: unknown) =>
        ref(_key === "tool-store-view" ? DEFAULT_VIEW_ID : initialValue),
    ),
}));

describe("ToolPanel", () => {
    const viewsList = viewsListJson as Record<string, ToolPanelView>;

    beforeEach(() => {
        storePanelView(DEFAULT_VIEW_ID);
    });

    /** Mocks and stores a non-default panel view as the current panel view */
    function storeNonDefaultView() {
        // find a view in object viewsList that is not DEFAULT_VIEW_ID
        const viewKey = Object.keys(viewsList).find((id) => id !== DEFAULT_VIEW_ID);
        if (!viewKey) {
            throw new Error("No non-default view found in viewsList");
        }
        const view = viewsList[viewKey];
        if (!view) {
            throw new Error(`View with key ${viewKey} not found in viewsList`);
        }
        // ref and useUserLocalStorage are already imported at the top
        vi.mocked(useUserLocalStorage).mockImplementation((_key: string, initialValue: unknown) =>
            ref(_key === "tool-store-view" ? viewKey : initialValue),
        );
        return { viewKey, view };
    }

    function storePanelView(viewKey: string) {
        vi.mocked(useUserLocalStorage).mockImplementation((_key: string, initialValue: unknown) =>
            ref(_key === "tool-store-view" ? viewKey : initialValue),
        );
    }

    /**
     * Sets up wrapper for ToolPanel component
     * @param {String} errorView If provided, we mock an error for this view
     * @param {Boolean} failDefault If true and error view is provided, we
     *                              mock an error for the default view as well
     * @returns wrapper
     */
    async function createWrapper(
        errorView: string = "",
        failDefault: boolean = false,
        captureToolsRequest?: (url: URL) => void,
        panelResponses: Record<string, unknown> = {},
        defaultPanelView: string = DEFAULT_VIEW_ID,
        capturePanelRequest?: (panelView: string) => void,
    ) {
        server.use(
            http.untyped.get("/api/tools", ({ request }) => {
                const url = new URL(request.url);
                captureToolsRequest?.(url);
                if (url.searchParams.get("in_panel")?.toLowerCase() === "false") {
                    return HttpResponse.json(toolsListWithExtraVersion);
                }
                return HttpResponse.json([]);
            }),
            http.untyped.get(TEST_PANELS_URI, () => {
                return HttpResponse.json({ default_panel_view: defaultPanelView, views: viewsList });
            }),
            http.get("/api/users/{user_id}", ({ response }) => {
                return response(200).json(getFakeRegisteredUser());
            }),
        );

        if (errorView) {
            server.use(
                http.untyped.get(`/api/tool_panels/${errorView}`, () => {
                    return HttpResponse.json({ err_msg: PANEL_VIEW_ERR_MSG }, { status: 400 });
                }),
            );
            if (errorView !== DEFAULT_VIEW_ID && !failDefault) {
                server.use(
                    http.untyped.get(`/api/tool_panels/${DEFAULT_VIEW_ID}`, () => {
                        return HttpResponse.json(toolsListInPanel);
                    }),
                );
            } else if (failDefault) {
                server.use(
                    http.untyped.get(`/api/tool_panels/${DEFAULT_VIEW_ID}`, () => {
                        return HttpResponse.json({ err_msg: PANEL_VIEW_ERR_MSG }, { status: 400 });
                    }),
                );
            }
        } else {
            // mock response for all panel views
            server.use(
                http.untyped.get(/\/api\/tool_panels\/.*/, ({ request }) => {
                    const panelView = new URL(request.url).pathname.split("/").pop() || "";
                    capturePanelRequest?.(panelView);
                    return HttpResponse.json(panelResponses[panelView] ?? toolsListInPanel);
                }),
            );
        }

        // setting this because for the default view, we just show "Tools" as the name
        // even though the backend returns "Full Tool Panel"
        viewsList[DEFAULT_VIEW_ID]!.name = "Tools";

        const pinia = createPinia();
        const wrapper = mount(ToolPanel, {
            props: {
                workflow: false,
                useSearchWorker: false,
            },
            global: {
                ...localVue,
                plugins: [...(localVue.plugins ?? []), pinia],
            },
        });

        await flushPromises();

        return wrapper;
    }

    it("test navigation of tool panel views menu", async () => {
        const wrapper = await createWrapper();
        // there is a panel view selector initially collapsed
        expect(wrapper.find(".panel-view-selector").exists()).toBeTruthy();

        // Test: starts up with a default panel view, click to open menu
        expect(wrapper.find("#toolbox-heading").text()).toBe(viewsList[DEFAULT_VIEW_ID]!.name);
        await wrapper.find("#toolbox-heading").trigger("click");
        await flushPromises();

        const dropdownMenu = wrapper.find(".dropdown-menu");
        expect(dropdownMenu.exists()).toBeTruthy();

        // Test: check if the dropdown menu has all the panel views
        const dropdownItems = dropdownMenu.findAll(".dropdown-item");
        expect(dropdownItems.length).toEqual(Object.keys(viewsList).length);

        // Test: click on each panel view, and check if the panel view is changed
        for (const [key, value] of Object.entries(viewsList)) {
            // find dropdown item
            const currItem = dropdownMenu.find(`[data-panel-id='${key}']`);
            if (key !== DEFAULT_VIEW_ID) {
                // Test: check if the panel view has appropriate description
                const description = currItem.attributes().title || null;
                expect(description).toBe(value.description);

                // set current panel view
                await currItem.trigger("click");
                await flushPromises();

                // The active item renders the selection icon; we assert
                // existence rather than the FA `data-icon` value (which is
                // an icon-library implementation detail).
                expect(currItem.find("[data-description='panel view item icon']").exists()).toBe(true);

                // Test: the panel header reflects the chosen view.
                const panelViewIcon = wrapper.find("[data-description='panel view header icon']");
                if (key === "my_panel") {
                    expect(panelViewIcon.exists()).toBe(false);
                } else {
                    expect(panelViewIcon.exists()).toBe(true);
                }
                expect(wrapper.find("#toolbox-heading").text()).toBe(value!.name);
            } else {
                // Default view: the selection icon is rendered on this item and
                // the header carries no extra icon (default state).
                expect(currItem.find("[data-description='panel view item icon']").exists()).toBe(true);
                expect(wrapper.find("[data-description='panel view header icon']").exists()).toBe(false);
            }
        }
    });

    it("initializes non default current panel view correctly", async () => {
        const { viewKey, view } = storeNonDefaultView();
        const wrapper = await createWrapper();
        expect(wrapper.find(".alert").exists()).toBeFalsy();
        expect(wrapper.find("#toolbox-heading").text()).toBe(view!.name);
        const toolStore = useToolStore();
        expect(toolStore.currentPanelView).toBe(viewKey);
    });

    it("changes panel to default if current panel view throws error", async () => {
        const { viewKey, view } = storeNonDefaultView();
        const wrapper = await createWrapper(viewKey);
        expect(wrapper.find("#toolbox-heading").text()).not.toBe(view!.name);
        expect(wrapper.find("#toolbox-heading").text()).toBe(viewsList[DEFAULT_VIEW_ID]!.name);
        const toolStore = useToolStore();
        expect(toolStore.currentPanelView).toBe(DEFAULT_VIEW_ID);
        expect(wrapper.find('[data-description="panel toolbox"]').exists()).toBe(true);
    });

    it("simply shows error if even default panel view throws error", async () => {
        const { viewKey } = storeNonDefaultView();
        const wrapper = await createWrapper(viewKey, true);
        expect(wrapper.find('[data-description="panel toolbox"]').exists()).toBeFalsy();
        expect(wrapper.find('[data-description="tool panel error message"]').text()).toBe(PANEL_VIEW_ERR_MSG);
    });

    it("shows go to all button when not in workflow mode and hides it in workflow mode", async () => {
        const wrapper = await createWrapper();

        // Test: go to all button should appear when workflow is false (default)
        expect(wrapper.find('[data-description="toolbox discover tools"]').exists()).toBe(true);

        // Test: change workflow prop to true and button should disappear
        await wrapper.setProps({ workflow: true });

        expect(wrapper.find('[data-description="Discover Tools button"]').exists()).toBe(false);
    });

    it("shows the tools count on the discover tools button", async () => {
        const wrapper = await createWrapper();
        const count = getUniqueToolIdsInPanel(toolsListInPanel).size;
        const formatted = count < 1000 ? `${count}` : `${Math.floor(count / 1000)}k+`;
        const discoverButton = wrapper.find('[data-description="toolbox discover tools"]');
        expect(discoverButton.text()).toBe(`Discover ${formatted} Tools`);
    });

    it("shows the default panel tools count on the My Tools discover tools button", async () => {
        storePanelView("my_panel");
        const wrapper = await createWrapper("", false, undefined, {
            my_panel: {
                recent_tools_label: {
                    model_class: "ToolSectionLabel",
                    id: "recent_tools_label",
                    text: "Recent tools",
                },
            },
        });
        const count = getUniqueToolIdsInPanel(toolsListInPanel).size;
        const formatted = count < 1000 ? `${count}` : `${Math.floor(count / 1000)}k+`;
        const discoverButton = wrapper.find('[data-description="toolbox discover tools"]');
        expect(discoverButton.text()).toBe(`Discover ${formatted} Tools`);
    });

    it("uses the loaded default panel count when My Tools is the backend default view", async () => {
        storePanelView("");
        const wrapper = await createWrapper(
            "",
            false,
            undefined,
            {
                my_panel: {
                    favorites: {
                        model_class: "ToolSection",
                        id: "favorites",
                        name: "Favorites",
                        tools: [],
                    },
                },
            },
            "my_panel",
        );
        const count = getUniqueToolIdsInPanel(toolsListInPanel).size;
        const formatted = count < 1000 ? `${count}` : `${Math.floor(count / 1000)}k+`;
        const discoverButton = wrapper.find('[data-description="toolbox discover tools"]');
        expect(discoverButton.text()).toBe(`Discover ${formatted} Tools`);
        expect(discoverButton.text()).not.toBe(`Discover ${toolsListWithExtraVersion.length} Tools`);
    });

    it("ignores My Tools panel contents for the header count when My Tools is the backend default view", async () => {
        storePanelView("");
        const firstToolId = firstTool?.id;
        if (!firstToolId) {
            throw new Error("Expected at least one tool fixture");
        }
        const wrapper = await createWrapper(
            "",
            false,
            undefined,
            {
                my_panel: {
                    favorites: {
                        model_class: "ToolSection",
                        id: "favorites",
                        name: "Favorites",
                        tools: [firstToolId],
                    },
                },
            },
            "my_panel",
        );
        const count = getUniqueToolIdsInPanel(toolsListInPanel).size;
        const formatted = count < 1000 ? `${count}` : `${Math.floor(count / 1000)}k+`;
        const discoverButton = wrapper.find('[data-description="toolbox discover tools"]');
        expect(discoverButton.text()).toBe(`Discover ${formatted} Tools`);
        expect(discoverButton.text()).not.toBe("Discover 1 Tools");
    });

    it("loads default panel sections when My Tools is the backend default view", async () => {
        storePanelView("");
        const requestedPanels: string[] = [];
        await createWrapper(
            "",
            false,
            undefined,
            {
                my_panel: {
                    favorites: {
                        model_class: "ToolSection",
                        id: "favorites",
                        name: "Favorites",
                        tools: [],
                    },
                },
            },
            "my_panel",
            (panelView) => requestedPanels.push(panelView),
        );

        expect(requestedPanels).toContain(DEFAULT_VIEW_ID);
        expect(requestedPanels).toContain("my_panel");
    });

    it("loads the toolbox again when its tools are dropped while it is shown", async () => {
        let toolsRequests = 0;
        const panelRequests: string[] = [];
        const wrapper = await createWrapper(
            "",
            false,
            (url) => (toolsRequests += url.searchParams.has("in_panel") ? 1 : 0),
            {},
            DEFAULT_VIEW_ID,
            (panelView) => panelRequests.push(panelView),
        );
        expect(wrapper.find('[data-description="panel toolbox"]').exists()).toBe(true);

        // e.g. a Tool Shed installation finished elsewhere on the page
        useToolStore().invalidate();
        await flushPromises();

        expect(wrapper.find('[data-description="panel toolbox"]').exists()).toBe(true);
        // one more request for each, however long the panel stays shown
        expect(toolsRequests).toBe(2);
        expect(panelRequests).toEqual([DEFAULT_VIEW_ID, DEFAULT_VIEW_ID]);
    });

    it("loads the toolbox again when its tools are dropped before it has finished loading", async () => {
        let panelRequests = 0;
        const wrapper = await createWrapper("", false, undefined, {}, DEFAULT_VIEW_ID, () => {
            // the tools are loaded by now, the panel sections are still on their way
            if (++panelRequests === 1) {
                useToolStore().invalidate();
            }
        });

        expect(wrapper.find('[data-description="panel toolbox"]').exists()).toBe(true);
    });

    it("does not request tool tags during default tool panel startup", async () => {
        let toolsRequestUrl: URL | undefined;
        let toolTagsRequested = false;
        // Default tool panel mount must not pull the curated tag mapping —
        // that's My-Tools-only and is fetched via /api/tags/tool_tags on demand.
        server.use(
            http.untyped.get("/api/tags/tool_tags", () => {
                toolTagsRequested = true;
                return HttpResponse.json({});
            }),
        );
        await createWrapper("", false, (url) => {
            toolsRequestUrl = url;
        });

        expect(toolsRequestUrl?.searchParams.get("in_panel")).toBe("false");
        expect(toolTagsRequested).toBe(false);
    });
});
