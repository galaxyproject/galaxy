import { getLocalVue, suppressDebugConsole } from "@tests/vitest/helpers";
import { mount, shallowMount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { useConfigStore } from "@/stores/configurationStore";
import { type Tool, useToolStore } from "@/stores/toolStore";

import Index from "./Index.vue";

const { server, http } = useServerMock();

const ACTION_BUTTON = ".toolshed-repo-actions button";
const INSTALL_OK = "#repo-install-settings .g-modal-confirm-buttons button:last-child";
const SECTION_OPTIONS = "#sectionSelect option";
const REVISION = "abc123";
const CAT1 = { id: "cat1", name: "Concatenate" } as Tool;
const BWA = { id: "bwa", name: "Map with BWA" } as Tool;

/** A Galaxy whose toolbox and one-revision repository a test can change between polls. */
interface FakeGalaxy {
    toolbox: Tool[];
    /** Status of the repository's revision; undefined if it was never installed. */
    status?: string;
    /** Every request made so far, as "METHOD /path". */
    requests: string[];
    /** Install and uninstall requests not answered yet: Galaxy answers them once the work is done. */
    unanswered: ((response: Response) => void)[];
}

function fakeGalaxy(toolbox: Tool[], status?: string): FakeGalaxy {
    return { toolbox, status, requests: [], unanswered: [] };
}

/**
 * Waits for the install or uninstall request without letting the page poll meanwhile, so
 * the request's answer reaches the page before any poll that could see what it changed.
 */
async function requestArrived(galaxy: FakeGalaxy) {
    while (galaxy.unanswered.length === 0) {
        await flushPromises();
    }
}

/** Finishes the installation or uninstall asked for: the toolbox and status change, and the answer reaches the page. */
async function finishWork(galaxy: FakeGalaxy, toolbox: Tool[], status: string) {
    await requestArrived(galaxy);
    galaxy.toolbox = toolbox;
    galaxy.status = status;
    galaxy.unanswered.splice(0).forEach((answer) => answer(HttpResponse.json({})));
    await flushPromises();
}

/** Fails the unanswered request the way a proxy does that gave up waiting; Galaxy works on. */
function cutOffRequest(galaxy: FakeGalaxy) {
    const timeout = () => HttpResponse.json({ err_msg: "Gateway Timeout" }, { status: 504 });
    galaxy.unanswered.splice(0).forEach((answer) => answer(timeout()));
}

/** The tool panel, with a section per tool that is named like the tool. */
function panelOf(toolbox: Tool[]) {
    const sections = toolbox.map(({ id, name }) => [id, { model_class: "ToolSection", id, name, tools: [id] }]);
    return Object.fromEntries(sections);
}

function serveGalaxy(galaxy: FakeGalaxy) {
    server.use(
        // answers nothing, so the handlers below still do
        http.untyped.all("*", ({ request }) => {
            galaxy.requests.push(`${request.method} ${new URL(request.url).pathname}`);
        }),
        http.untyped.get("/api/tool_shed/request", () => {
            const revision = { changeset_revision: REVISION, numeric_revision: 0, tools: [] };
            return HttpResponse.json({ 0: { ...revision, includes_tools_for_display_in_tool_panel: true } });
        }),
        http.untyped.get("/api/tool_shed_repositories", () => {
            const revision = { changeset_revision: REVISION, installed_changeset_revision: REVISION };
            const uninstalled = galaxy.status === "Uninstalled";
            return HttpResponse.json(galaxy.status ? [{ ...revision, status: galaxy.status, uninstalled }] : []);
        }),
        http.untyped.post("/api/tool_shed_repositories", () => new Promise((answer) => galaxy.unanswered.push(answer))),
        http.untyped.delete(
            "/api/tool_shed_repositories",
            () => new Promise((answer) => galaxy.unanswered.push(answer)),
        ),
        http.untyped.get("/api/tool_panels/default", () => HttpResponse.json(panelOf(galaxy.toolbox))),
        http.untyped.get("/api/tools", () => HttpResponse.json(galaxy.toolbox)),
        http.get("/api/configuration/dynamic_tool_confs", ({ response }) => response(200).json([])),
    );
}

describe("RepositoryDetails", () => {
    suppressDebugConsole(); // we issue a debug warning when a repo has no revisions

    let details: VueWrapper;

    /** Shows the repository to a user whose tool panel has already loaded the toolbox. */
    async function mountWithLoadedToolPanel(galaxy: FakeGalaxy) {
        serveGalaxy(galaxy);
        const localVue = getLocalVue();
        useConfigStore().setConfiguration({});
        const toolStore = useToolStore();
        await toolStore.fetchTools();
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        details = mount(Index as object, {
            props: { repo: { id: "id", name: "name", owner: "owner" }, toolshedUrl: "toolshedUrl" },
            global: localVue,
        });
        return toolStore;
    }

    /** Lets the page keep polling the repository's status until `assertion` holds. */
    async function pollUntil(assertion: () => void) {
        await vi.waitFor(() => {
            vi.runOnlyPendingTimers();
            assertion();
        });
    }

    /** Waits for the revision's action button to read `label`. */
    async function actionButton(label: string) {
        await pollUntil(() => expect(details.find(ACTION_BUTTON).text()).toBe(label));
        return details.find(ACTION_BUTTON);
    }

    /** Clicks Install and confirms the settings dialog. */
    async function startInstallation() {
        await (await actionButton("Install")).trigger("click");
        await details.find(INSTALL_OK).trigger("click");
    }

    /** How many times `request`, e.g. "GET /api/tools", was made so far. */
    function countOf(galaxy: FakeGalaxy, request: string) {
        return galaxy.requests.filter((made) => made === request).length;
    }

    /** Lets the page poll the repository's status `times` more times, if it is still polling. */
    async function letPoll(times: number) {
        for (let poll = 0; poll < times; poll++) {
            vi.runOnlyPendingTimers();
            await flushPromises();
        }
    }

    afterEach(() => {
        details.unmount();
        vi.useRealTimers();
        vi.restoreAllMocks();
    });

    it("test repository details index", async () => {
        server.use(
            http.get("/api/configuration", ({ response }) => {
                return response(200).json({});
            }),

            http.untyped.get("/api/tool_panels/default", () => {
                return HttpResponse.json({});
            }),

            http.untyped.get("api/tool_shed_repositories", () => {
                return HttpResponse.json([]);
            }),

            http.untyped.get("api/tool_shed/request", () => {
                return HttpResponse.json([]);
            }),
        );

        const localVue = getLocalVue();
        const pinia = createPinia();
        const wrapper = shallowMount(Index as object, {
            props: {
                repo: {
                    id: "id",
                    name: "name",
                    owner: "owner",
                    description: "description",
                },
                toolshedUrl: "toolshedUrl",
            },
            global: localVue,
            pinia,
        });
        details = wrapper; // unmounted after the test, so it stops polling
        expect(wrapper.find("loading-span-stub").attributes("message")).toBe("Loading repository details");
        await flushPromises();
        expect(wrapper.findAll(".alert").length).toBe(0);
    });

    it("makes the tool panel reload its tools once an installation finishes", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        galaxy.status = "Cloning";
        await pollUntil(() => expect(details.text()).toContain("Cloning"));
        await finishWork(galaxy, [CAT1, BWA], "Installed");
        await actionButton("Uninstall");

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
    });

    it("makes the tool panel reload its tools when an installation finishes before any progress showed", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        await finishWork(galaxy, [CAT1, BWA], "Installed");
        await actionButton("Uninstall");

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
    });

    it("makes the tool panel reload its tools once an uninstall finishes", async () => {
        const galaxy = fakeGalaxy([CAT1, BWA], "Installed");
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await (await actionButton("Uninstall")).trigger("click");
        await finishWork(galaxy, [CAT1], "Uninstalled");
        await actionButton("Install");

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toBeUndefined();
    });

    it("offers the changed panel sections for the next installation", async () => {
        const galaxy = fakeGalaxy([CAT1, BWA], "Installed");
        await mountWithLoadedToolPanel(galaxy);

        await (await actionButton("Uninstall")).trigger("click");
        await finishWork(galaxy, [CAT1], "Uninstalled");
        await (await actionButton("Install")).trigger("click");

        const offeredSections = () => details.findAll(SECTION_OPTIONS).map((option) => option.text());
        await pollUntil(() => expect(offeredSections()).toEqual([CAT1.name]));
    });

    it("asks for the panel sections once, and for no tools, when an installation finishes", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        await finishWork(galaxy, [CAT1, BWA], "Installed");
        await actionButton("Uninstall");
        const polls = countOf(galaxy, "GET /api/tool_shed_repositories");
        await pollUntil(() => expect(countOf(galaxy, "GET /api/tool_shed_repositories")).toBeGreaterThan(polls + 4));

        // once when the repository was shown, once when the installation finished
        expect(countOf(galaxy, "GET /api/tool_panels/default")).toBe(2);
        // only the tool panel's own, from before; the tools wait for whoever shows them next
        expect(countOf(galaxy, "GET /api/tools")).toBe(1);
    });

    it("makes the tool panel reload its tools when an installation finishes after the details were closed", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        await requestArrived(galaxy);
        details.unmount();
        await finishWork(galaxy, [CAT1, BWA], "Installed");
        await flushPromises();

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
        // the closed details ask for nothing more
        expect(countOf(galaxy, "GET /api/tool_panels/default")).toBe(1);
    });

    it("makes the tool panel reload its tools when an uninstall finishes after the details were closed", async () => {
        const galaxy = fakeGalaxy([CAT1, BWA], "Installed");
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await (await actionButton("Uninstall")).trigger("click");
        await requestArrived(galaxy);
        details.unmount();
        await finishWork(galaxy, [CAT1], "Uninstalled");
        await flushPromises();

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toBeUndefined();
    });

    it("goes by the status when the install request failed and the installation carried on", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        galaxy.status = "Cloning";
        await pollUntil(() => expect(details.text()).toContain("Cloning"));
        cutOffRequest(galaxy);
        await pollUntil(() => expect(details.text()).toContain("Gateway Timeout"));
        galaxy.toolbox = [CAT1, BWA];
        galaxy.status = "Installed";
        await letPoll(2);

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
    });

    it("goes by the status while the install request is still unanswered", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        galaxy.toolbox = [CAT1, BWA];
        galaxy.status = "Installed";
        await actionButton("Uninstall");

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
        expect(galaxy.unanswered).toHaveLength(1);
    });

    it("reloads the tools again for what the request installed after the status showed Installed", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        galaxy.status = "Installed";
        await actionButton("Uninstall");
        await toolStore.fetchTools();
        // a dependency repository's tool, installed before the request is answered
        await finishWork(galaxy, [CAT1, BWA], "Installed");
        await flushPromises();

        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
    });

    it("keeps the loaded tools when an install request fails and nothing was installed", async () => {
        const galaxy = fakeGalaxy([CAT1]);
        const toolStore = await mountWithLoadedToolPanel(galaxy);

        await startInstallation();
        await requestArrived(galaxy);
        cutOffRequest(galaxy);
        await pollUntil(() => expect(details.text()).toContain("Gateway Timeout"));
        await letPoll(2);

        expect(countOf(galaxy, "GET /api/tool_panels/default")).toBe(1);
        expect(toolStore.getToolForId("cat1")).toEqual(CAT1);
    });

    it("stops polling once it is no longer shown, even when the tab is shown again", async () => {
        const galaxy = fakeGalaxy([CAT1, BWA], "Installed");
        await mountWithLoadedToolPanel(galaxy);
        await actionButton("Uninstall");
        const visibility = vi.spyOn(document, "visibilityState", "get");

        details.unmount();
        for (const state of ["hidden", "visible"] as const) {
            visibility.mockReturnValue(state);
            document.dispatchEvent(new Event("visibilitychange"));
        }
        await flushPromises();
        const polls = countOf(galaxy, "GET /api/tool_shed_repositories");
        await letPoll(5);

        expect(countOf(galaxy, "GET /api/tool_shed_repositories")).toBe(polls);
    });

    it("keeps the loaded tools when showing a repository that is already installed", async () => {
        const galaxy = fakeGalaxy([CAT1, BWA], "Installed");
        const toolStore = await mountWithLoadedToolPanel(galaxy);
        await actionButton("Uninstall");

        // had the tools been dropped, this would pick up the changed toolbox
        galaxy.toolbox = [CAT1];
        await toolStore.fetchTools();
        expect(toolStore.getToolForId("bwa")).toEqual(BWA);
    });
});
