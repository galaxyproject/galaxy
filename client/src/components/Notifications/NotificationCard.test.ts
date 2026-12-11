import { createTestingPinia } from "@pinia/testing";
import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount, RouterLinkStub, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { type Pinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type { StorageOperationNotification, ToolCompletionNotification } from "@/api/notifications";
import {
    generateMessageNotification,
    generateNewSharedItemNotification,
    generateToolInstallationRequestNotification,
} from "@/components/Notifications/test-utils";
import { sanitizeHtml } from "@/directives/sanitizeHtml";
import { useNotificationsStore } from "@/stores/notificationsStore";
import { useUserStore } from "@/stores/userStore";

import NotificationCard from "@/components/Notifications/NotificationCard.vue";

const { appRoot, routerPush } = vi.hoisted(() => ({ appRoot: { value: "/" }, routerPush: vi.fn() }));

vi.mock("vue-router", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    useRouter: () => ({ push: routerPush }),
}));

vi.mock("@/onload/loadConfig", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    getAppRoot: () => appRoot.value,
}));

const localVue = getLocalVue(true);

const { server, http } = useServerMock();

async function mountComponent(
    component: object,
    propsData: object = {},
    setupStores?: (pinia: Pinia) => void,
): Promise<VueWrapper> {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    setupStores?.(pinia);

    const wrapper = mount(component, {
        global: localVue,
        props: propsData,
        pinia,
        // No router is installed in this harness; the stub exposes the `to` prop so links can be asserted.
        stubs: { RouterLink: RouterLinkStub },
    });

    await flushPromises();
    return wrapper;
}

describe("Notifications categories", () => {
    it("render markdown in message notification", async () => {
        const notification = generateMessageNotification();
        notification.content.message = "This is a **markdown** message to test _rendering_";

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        expect(wrapper.find(`#g-card-description-${notification.id}`).html()).toContain(
            "This is a <strong>markdown</strong> message to test <em>rendering</em>",
        );
    });

    it("shared item notification show subject and message", async () => {
        const notification = generateNewSharedItemNotification();

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        expect(wrapper.text()).toContain(notification.content.item_type);
        expect(wrapper.text()).toContain(`The user ${notification.content.owner_name} shared`);

        expect(wrapper.find(`#g-card-description-${notification.id}`).text()).toContain(
            `The user ${notification.content.owner_name} shared`,
        );
        expect(wrapper.find(`#g-card-description-${notification.id}`).text()).toContain(
            `${notification.content.item_type}  with you`,
        );
    });

    it("mark as read", async () => {
        const notification = Math.random() > 0.5 ? generateMessageNotification() : generateNewSharedItemNotification();

        const wrapper = await mountComponent(NotificationCard, {
            notification: {
                ...notification,
                seen_time: null,
            },
        });

        const notificationsStore = useNotificationsStore();

        const spyOnUpdateNotification = vi.spyOn(notificationsStore, "updateNotification");
        spyOnUpdateNotification.mockImplementation(async (notification, changes) => {
            if (changes.deleted) {
                wrapper.setProps({
                    notification: null,
                });
            } else {
                wrapper.setProps({
                    notification: {
                        ...notification,
                        ...changes,
                    },
                });
            }
        });

        await flushPromises();

        spyOnUpdateNotification.mockImplementation(async (notification) => {
            wrapper.setProps({
                notification: {
                    ...notification,
                    seen_time: new Date().toISOString(),
                },
            });
        });

        const markAsReadButton = wrapper.find(`#g-card-action-mark-as-read-button-${notification.id}`);
        expect(markAsReadButton.exists()).toBe(true);
        await markAsReadButton.trigger("click");

        await nextTick();

        expect(spyOnUpdateNotification).toHaveBeenCalledTimes(1);

        expect(wrapper.find(`#g-card-action-expiration-time-button-${notification.id}`).exists()).toBe(true);
    });

    it("delete notification", async () => {
        const notification = Math.random() > 0.5 ? generateMessageNotification() : generateNewSharedItemNotification();

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        const notificationsStore = useNotificationsStore();

        const spyOnUpdateNotification = vi.spyOn(notificationsStore, "updateNotification");
        spyOnUpdateNotification.mockImplementation(async (_notification, changes) => {
            if (changes.deleted) {
                wrapper.setProps({
                    notification: null,
                });
            }
        });

        await flushPromises();

        const deleteButton = wrapper.find(`#g-card-action-delete-button-${notification.id}`);
        expect(deleteButton.exists()).toBe(true);
        await deleteButton.trigger("click");

        await nextTick();

        expect(spyOnUpdateNotification).toHaveBeenCalledTimes(1);
    });

    it("renders the message markdown through v-sanitize-html", async () => {
        vi.mocked(sanitizeHtml).mockClear();
        const notification = generateMessageNotification();
        notification.content.message = "A [link](/histories/list) and <b>raw</b>";

        await mountComponent(NotificationCard, { notification });

        const call = vi.mocked(sanitizeHtml).mock.calls.find(([html]) => html?.includes("/histories/list"));
        expect(call?.[1]).toBe("default");
        expect(call?.[0]).toContain('<a href="/histories/list">link</a>');
        expect(call?.[0]).toContain("&lt;b&gt;raw&lt;/b&gt;");
    });

    describe("message links", () => {
        function toolCompletionNotification(link: string): ToolCompletionNotification {
            return {
                ...generateMessageNotification(),
                source: "galaxy",
                category: "tool_execution_completed",
                content: {
                    category: "tool_execution_completed",
                    event: "completed",
                    subject: "Tool 'Cut' completed",
                    message: `Your tool run has completed (1 ok).\n\n[View history](${link})`,
                    job_id: "job-id",
                },
            };
        }

        async function clickMessageLink(notification: object) {
            routerPush.mockClear();
            const wrapper = await mountComponent(NotificationCard, { notification });
            const click = new MouseEvent("click", { bubbles: true, cancelable: true });
            wrapper.find(".notification-message a").element.dispatchEvent(click);
            return click;
        }

        afterEach(() => {
            appRoot.value = "/";
        });

        it("routes a run completion link in-app", async () => {
            const click = await clickMessageLink(toolCompletionNotification("/histories/view?id=abc"));
            expect(click.defaultPrevented).toBe(true);
            expect(routerPush).toHaveBeenCalledWith("/histories/view?id=abc");
        });

        it("routes a run completion link stored with another origin in-app", async () => {
            // Notifications sent before the links became relative point at galaxy_infrastructure_url.
            const click = await clickMessageLink(
                toolCompletionNotification("http://localhost:8080/histories/view?id=abc"),
            );
            expect(click.defaultPrevented).toBe(true);
            expect(routerPush).toHaveBeenCalledWith("/histories/view?id=abc");
        });

        it("drops the app root from a link to a Galaxy served under a prefix", async () => {
            appRoot.value = "/galaxy/";
            await clickMessageLink(
                toolCompletionNotification("https://galaxy.example.org/galaxy/histories/view?id=abc"),
            );
            expect(routerPush).toHaveBeenCalledWith("/histories/view?id=abc");
        });

        it.each([
            ["/histories/h1/storage/runs/r1"],
            // Notifications sent before the link became relative point at galaxy_infrastructure_url.
            ["http://localhost:8080/histories/h1/storage/runs/r1"],
        ])("links the storage operation run %s in-app", async (runUrl) => {
            const notification: StorageOperationNotification = {
                ...generateMessageNotification(),
                source: "galaxy",
                category: "storage_operation",
                content: {
                    category: "storage_operation",
                    subject: "Storage operation completed",
                    message: "Bulk move completed.",
                    history_id: "h1",
                    run_id: "r1",
                    run_url: runUrl,
                    mode: "move",
                    state: "completed",
                    total_count: 1,
                    succeeded_count: 1,
                    failed_count: 0,
                    skipped_count: 0,
                },
            };
            const wrapper = await mountComponent(NotificationCard, { notification });
            expect(wrapper.findComponent(RouterLinkStub).props("to")).toBe("/histories/h1/storage/runs/r1");
        });

        it("follows a message's link to another site", async () => {
            const notification = generateMessageNotification();
            notification.content.message = "Read the [news](https://galaxyproject.org/news/)";
            const click = await clickMessageLink(notification);
            expect(click.defaultPrevented).toBe(false);
            expect(routerPush).not.toHaveBeenCalled();
        });
    });

    describe("tool_installation_request", () => {
        /** A request as the "Request missing tools" button of an imported workflow submits it. */
        function workflowToolRequest(toolCount: number) {
            const notification = generateToolInstallationRequestNotification();
            notification.content.tools = Array.from({ length: toolCount }, (_, index) => ({
                name: `tool_${index}`,
                tool_shed_id: `toolshed.g2.bx.psu.edu/repos/iuc/repository_${index}`,
                tool_url: null,
                description: null,
                scientific_domain: null,
                requested_version: `1.${index}+galaxy0`,
            }));
            notification.content.workflow_id = "encoded-workflow-id-abc";
            notification.content.requester_email = "jane@example.org";
            notification.content.additional_remarks = "Needed for the course.";
            return notification;
        }

        beforeEach(() => {
            server.use(
                http.get("/api/workflows/{workflow_id}", ({ params, response }) => {
                    if (params.workflow_id !== "encoded-workflow-id-abc") {
                        return response("4XX").json({ err_msg: "Not found", err_code: 404 }, { status: 404 });
                    }
                    return response.untyped(HttpResponse.json({ id: params.workflow_id, name: "RNA-seq paired-end" }));
                }),
            );
        });

        function description(wrapper: VueWrapper, notificationId: string) {
            return wrapper.find(`#g-card-description-${notificationId}`);
        }

        it("says who asked and for which workflow before listing the tools", async () => {
            const notification = workflowToolRequest(9);
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe("Tool request: 9 tools");
            const summary = wrapper.find(".tool-request-summary");
            expect(summary.text()).toBe("Requested by jane@example.org for workflow RNA-seq paired-end");
            const text = description(wrapper, notification.id).text();
            expect(text.startsWith(summary.text())).toBe(true);
            expect(text.indexOf("jane@example.org")).toBeGreaterThanOrEqual(0);
            expect(text.indexOf("RNA-seq paired-end")).toBeGreaterThan(text.indexOf("jane@example.org"));
            expect(text.indexOf("tool_0")).toBeGreaterThan(text.indexOf("RNA-seq paired-end"));

            const workflowLink = wrapper.findComponent(RouterLinkStub);
            expect(workflowLink.props("to")).toBe("/workflows/run?id=encoded-workflow-id-abc");
            expect(workflowLink.text()).toBe("RNA-seq paired-end");
            expect(wrapper.find("a[href='mailto:jane@example.org']").exists()).toBe(true);
        });

        it("names the workflow by its id when it cannot be loaded", async () => {
            const notification = workflowToolRequest(2);
            notification.content.workflow_id = "deleted-workflow-id";
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.find(".tool-request-summary").text()).toBe(
                "Requested by jane@example.org for workflow deleted-workflow-id",
            );
        });

        it("shows a tool shed tool compactly, keeping the full repository id in its tooltip", async () => {
            const notification = workflowToolRequest(1);
            const wrapper = await mountComponent(NotificationCard, { notification });

            const tool = wrapper.find(".tool-request-tool");
            expect(tool.find(".tool-request-tool-name").text()).toBe("tool_0");
            expect(tool.find(".tool-request-tool-version").text()).toBe("1.0+galaxy0");
            const repository = tool.find(".tool-request-tool-repository");
            expect(repository.text()).toBe("iuc/repository_0");
            expect(repository.attributes("title")).toBe("toolshed.g2.bx.psu.edu/repos/iuc/repository_0");
            expect(tool.text()).not.toContain("toolshed.g2.bx.psu.edu");
        });

        it("names the host of a repository outside the main Tool Shed", async () => {
            const notification = workflowToolRequest(1);
            notification.content.tools[0]!.tool_shed_id = "testtoolshed.g2.bx.psu.edu/repos/iuc/repository_0";
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.find(".tool-request-tool-repository").text()).toBe(
                "iuc/repository_0 (testtoolshed.g2.bx.psu.edu)",
            );
        });

        it("shows an unparsable tool shed id once, as the label of a tool without a name", async () => {
            const notification = workflowToolRequest(1);
            notification.content.tools[0]!.name = null;
            notification.content.tools[0]!.tool_shed_id = "some-shed-id";
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.find(".tool-request-tool-name").text()).toBe("some-shed-id");
            expect(wrapper.find(".tool-request-tool-repository").exists()).toBe(false);
        });

        it("folds a long tool list behind a show-all button and keeps the remarks visible", async () => {
            const notification = workflowToolRequest(9);
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(5);
            expect(wrapper.find(".tool-request-remarks").text()).toContain("Needed for the course.");

            const toggle = wrapper.find(".tool-request-toggle");
            expect(toggle.text()).toBe("Show all 9 tools");
            await toggle.trigger("click");
            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(9);
            expect(toggle.text()).toBe("Show fewer tools");
        });

        it("does not fold a list that would hide a single tool", async () => {
            const notification = workflowToolRequest(6);
            const wrapper = await mountComponent(NotificationCard, { notification });

            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(6);
            expect(wrapper.find(".tool-request-toggle").exists()).toBe(false);
        });

        it("shows the details of a tool requested through the form", async () => {
            const notification = generateToolInstallationRequestNotification();
            const wrapper = await mountComponent(NotificationCard, { notification });

            const firstTool = notification.content.tools[0]!;
            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe(`Tool request: ${firstTool.name}`);
            expect(wrapper.find(".tool-request-summary").text()).toBe("Requested by requester@example.com");
            const text = description(wrapper, notification.id).text();
            expect(text).toContain(firstTool.description);
            expect(text).toContain(firstTool.scientific_domain);
            expect(text).toContain(firstTool.requested_version);
            expect(text).toContain(firstTool.tool_url);
            expect(wrapper.find(".tool-request-toggle").exists()).toBe(false);
        });

        it("keeps each tool's details with that tool", async () => {
            const notification = generateToolInstallationRequestNotification();
            notification.content.tools = [
                {
                    name: "bwa",
                    tool_shed_id: null,
                    tool_url: null,
                    description: "Aligner for short reads",
                    scientific_domain: null,
                    requested_version: null,
                },
                {
                    name: "samtools",
                    tool_shed_id: null,
                    tool_url: null,
                    description: "SAM/BAM utilities",
                    scientific_domain: null,
                    requested_version: "1.13",
                },
            ];
            const wrapper = await mountComponent(NotificationCard, { notification });

            const toolItems = wrapper.findAll(".tool-request-tool");
            expect(toolItems).toHaveLength(2);
            expect(toolItems.at(0)!.text()).toContain("Aligner for short reads");
            expect(toolItems.at(0)!.text()).not.toContain("SAM/BAM utilities");
            expect(toolItems.at(1)!.text()).toContain("SAM/BAM utilities");
            expect(toolItems.at(1)!.text()).toContain("1.13");
        });

        it("calls the requester's own copy their request", async () => {
            const notification = workflowToolRequest(2);
            const wrapper = await mountComponent(NotificationCard, { notification }, (pinia) => {
                useUserStore(pinia).currentUser = getFakeRegisteredUser({ email: "jane@example.org" });
            });

            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe("Your tool request: 2 tools");
        });
    });
});
