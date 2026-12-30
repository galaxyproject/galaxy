import { createTestingPinia } from "@pinia/testing";
import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue, nth, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount, RouterLinkStub, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { RegisteredUser } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type {
    StorageOperationNotification,
    ToolCompletionNotification,
    ToolInstallationRequestNotification,
    UserNotification,
} from "@/api/notifications";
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

enableAutoUnmount(afterEach);

async function mountNotificationCard(
    notification: UserNotification,
    { currentUser = null }: { currentUser?: RegisteredUser | null } = {},
): Promise<VueWrapper> {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    useUserStore(pinia).currentUser = currentUser;

    // Render GCard's slots and action buttons so interactions exercise the card's real UI.
    const wrapper = mount(NotificationCard, {
        props: { notification },
        global: {
            ...withPlugins(localVue, pinia),
            stubs: { ...localVue.stubs, RouterLink: RouterLinkStub },
        },
    });

    await flushPromises();
    return wrapper;
}

describe("NotificationCard", () => {
    it("renders markdown in message notifications", async () => {
        const notification = generateMessageNotification({
            content: { message: "This is a **markdown** message to test _rendering_" },
        });

        const wrapper = await mountNotificationCard(notification);

        expect(wrapper.find(`#g-card-description-${notification.id}`).html()).toContain(
            "This is a <strong>markdown</strong> message to test <em>rendering</em>",
        );
    });

    it.each([
        { variant: "urgent", iconClass: "text-danger" },
        { variant: "warning", iconClass: "text-warning" },
        { variant: "info", iconClass: "text-info" },
    ] as const)("colors the title icon $iconClass for $variant notifications", async ({ variant, iconClass }) => {
        const notification = generateMessageNotification({ variant });

        const wrapper = await mountNotificationCard(notification);

        expect(wrapper.get(`#g-card-title-${notification.id} svg`).classes()).toContain(iconClass);
    });

    it.each(["history", "workflow", "visualization", "page"] as const)(
        "shows the shared %s type and owner",
        async (itemType) => {
            const notification = generateNewSharedItemNotification({ content: { item_type: itemType } });

            const wrapper = await mountNotificationCard(notification);

            expect(wrapper.text()).toContain(notification.content.item_type);
            expect(wrapper.text()).toContain(`The user ${notification.content.owner_name} shared`);

            const description = wrapper.find(`#g-card-description-${notification.id}`).text();
            expect(description).toContain(`The user ${notification.content.owner_name} shared`);
            expect(description).toContain(`${notification.content.item_type}  with you`);
        },
    );

    describe.each([
        { category: "message", createNotification: generateMessageNotification },
        { category: "new_shared_item", createNotification: generateNewSharedItemNotification },
    ])("$category notification actions", ({ createNotification }) => {
        it("marks an unread notification as read and shows its expiration action", async () => {
            const notification = createNotification({ seen_time: null });
            const wrapper = await mountNotificationCard(notification);
            const notificationsStore = useNotificationsStore();
            const updateNotification = vi.spyOn(notificationsStore, "updateNotification");
            updateNotification.mockImplementation(async (updatedNotification) => {
                await wrapper.setProps({
                    notification: {
                        ...updatedNotification,
                        seen_time: "2024-01-01T12:00:00.000Z",
                    },
                });
            });

            const markAsReadButton = wrapper.find(`#g-card-action-mark-as-read-button-${notification.id}`);
            expect(markAsReadButton.exists()).toBe(true);
            await markAsReadButton.trigger("click");
            await flushPromises();

            expect(updateNotification).toHaveBeenCalledTimes(1);
            expect(updateNotification).toHaveBeenCalledWith(notification, { seen: true });
            expect(wrapper.find(`#g-card-action-mark-as-read-button-${notification.id}`).exists()).toBe(false);
            expect(wrapper.find(`#g-card-action-expiration-time-button-${notification.id}`).exists()).toBe(true);
        });

        it("deletes a notification when its delete action is clicked", async () => {
            const notification = createNotification({ seen_time: "2024-01-01T12:00:00.000Z" });
            const wrapper = await mountNotificationCard(notification);
            const notificationsStore = useNotificationsStore();
            const updateNotification = vi.spyOn(notificationsStore, "updateNotification");

            const deleteButton = wrapper.find(`#g-card-action-delete-button-${notification.id}`);
            expect(deleteButton.exists()).toBe(true);
            await deleteButton.trigger("click");
            await flushPromises();

            expect(updateNotification).toHaveBeenCalledTimes(1);
            expect(updateNotification).toHaveBeenCalledWith(notification, { deleted: true });
        });
    });

    it("renders the message markdown through v-sanitize-html", async () => {
        vi.mocked(sanitizeHtml).mockClear();
        const notification = generateMessageNotification({
            content: { message: "A [link](/histories/list) and <b>raw</b>" },
        });

        await mountNotificationCard(notification);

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

        function storageOperationNotification(runUrl: string): StorageOperationNotification {
            return {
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
        }

        async function clickMessageLink(notification: UserNotification) {
            const wrapper = await mountNotificationCard(notification);
            const click = new MouseEvent("click", { bubbles: true, cancelable: true });
            wrapper.get(".notification-message a").element.dispatchEvent(click);
            return click;
        }

        beforeEach(() => {
            routerPush.mockClear();
        });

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
            const wrapper = await mountNotificationCard(storageOperationNotification(runUrl));

            expect(wrapper.findComponent(RouterLinkStub).props("to")).toBe("/histories/h1/storage/runs/r1");
        });

        it("follows a message's link to another site", async () => {
            const notification = generateMessageNotification({
                content: { message: "Read the [news](https://galaxyproject.org/news/)" },
            });

            const click = await clickMessageLink(notification);

            expect(click.defaultPrevented).toBe(false);
            expect(routerPush).not.toHaveBeenCalled();
        });
    });

    describe("tool installation requests", () => {
        type RequestedTool = ToolInstallationRequestNotification["content"]["tools"][number];

        function requestedTool(overrides: Partial<RequestedTool>): RequestedTool {
            return {
                name: null,
                tool_shed_id: null,
                tool_url: null,
                description: null,
                scientific_domain: null,
                requested_version: null,
                ...overrides,
            };
        }

        function toolFromShed(index: number) {
            return requestedTool({
                name: `tool_${index}`,
                tool_shed_id: `toolshed.g2.bx.psu.edu/repos/iuc/repository_${index}`,
                requested_version: `1.${index}+galaxy0`,
            });
        }

        /** A request as the "Request missing tools" button of an imported workflow submits it. */
        function workflowToolRequest(
            tools: RequestedTool[],
            content: Partial<ToolInstallationRequestNotification["content"]> = {},
        ) {
            return generateToolInstallationRequestNotification({
                content: {
                    tools,
                    workflow_id: "encoded-workflow-id-abc",
                    requester_email: "jane@example.org",
                    additional_remarks: "Needed for the course.",
                    ...content,
                },
            });
        }

        function toolsFromShed(count: number) {
            return Array.from({ length: count }, (_, index) => toolFromShed(index));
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

        it("says who asked and for which workflow before listing the tools", async () => {
            const notification = workflowToolRequest(toolsFromShed(9));

            const wrapper = await mountNotificationCard(notification);

            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe("Tool request: 9 tools");
            const summary = wrapper.find(".tool-request-summary").text();
            expect(summary).toBe("Requested by jane@example.org for workflow RNA-seq paired-end");
            const description = wrapper.find(`#g-card-description-${notification.id}`).text();
            expect(description.startsWith(summary)).toBe(true);
            expect(description.indexOf("tool_0")).toBeGreaterThan(description.indexOf("RNA-seq paired-end"));
        });

        it("links the requester's email and the workflow's run page", async () => {
            const wrapper = await mountNotificationCard(workflowToolRequest(toolsFromShed(9)));

            const workflowLink = wrapper.findComponent(RouterLinkStub);
            expect(workflowLink.props("to")).toBe("/workflows/run?id=encoded-workflow-id-abc");
            expect(workflowLink.text()).toBe("RNA-seq paired-end");
            expect(wrapper.find("a[href='mailto:jane@example.org']").exists()).toBe(true);
        });

        it("names the workflow by its id when it cannot be loaded", async () => {
            const notification = workflowToolRequest(toolsFromShed(2), { workflow_id: "deleted-workflow-id" });

            const wrapper = await mountNotificationCard(notification);

            expect(wrapper.find(".tool-request-summary").text()).toBe(
                "Requested by jane@example.org for workflow deleted-workflow-id",
            );
        });

        it("shows a tool shed tool compactly, keeping the full repository id in its tooltip", async () => {
            const wrapper = await mountNotificationCard(workflowToolRequest([toolFromShed(0)]));

            const tool = wrapper.find(".tool-request-tool");
            expect(tool.find(".tool-request-tool-name").text()).toBe("tool_0");
            expect(tool.find(".tool-request-tool-version").text()).toBe("1.0+galaxy0");
            const repository = tool.find(".tool-request-tool-repository");
            expect(repository.text()).toBe("iuc/repository_0");
            expect(repository.attributes("title")).toBe("toolshed.g2.bx.psu.edu/repos/iuc/repository_0");
            expect(tool.text()).not.toContain("toolshed.g2.bx.psu.edu");
        });

        it("names the host of a repository outside the main Tool Shed", async () => {
            const testShedTool = requestedTool({
                name: "tool_0",
                tool_shed_id: "testtoolshed.g2.bx.psu.edu/repos/iuc/repository_0",
            });

            const wrapper = await mountNotificationCard(workflowToolRequest([testShedTool]));

            expect(wrapper.find(".tool-request-tool-repository").text()).toBe(
                "iuc/repository_0 (testtoolshed.g2.bx.psu.edu)",
            );
        });

        it("shows an unparsable tool shed id once, as the label of a tool without a name", async () => {
            const unnamedTool = requestedTool({ name: null, tool_shed_id: "some-shed-id" });

            const wrapper = await mountNotificationCard(workflowToolRequest([unnamedTool]));

            expect(wrapper.find(".tool-request-tool-name").text()).toBe("some-shed-id");
            expect(wrapper.find(".tool-request-tool-repository").exists()).toBe(false);
        });

        it("folds a long tool list behind a show-all button and keeps the remarks visible", async () => {
            const wrapper = await mountNotificationCard(workflowToolRequest(toolsFromShed(9)));

            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(5);
            expect(wrapper.find(".tool-request-remarks").text()).toContain("Needed for the course.");

            const toggle = wrapper.find(".tool-request-toggle");
            expect(toggle.text()).toBe("Show all 9 tools");
            await toggle.trigger("click");

            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(9);
            expect(toggle.text()).toBe("Show fewer tools");
        });

        it("does not fold a list that would hide a single tool", async () => {
            const wrapper = await mountNotificationCard(workflowToolRequest(toolsFromShed(6)));

            expect(wrapper.findAll(".tool-request-tool")).toHaveLength(6);
            expect(wrapper.find(".tool-request-toggle").exists()).toBe(false);
        });

        it("shows the details of a tool requested through the form", async () => {
            const notification = generateToolInstallationRequestNotification();

            const wrapper = await mountNotificationCard(notification);

            const firstTool = nth(notification.content.tools, 0);
            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe(`Tool request: ${firstTool.name}`);
            expect(wrapper.find(".tool-request-summary").text()).toBe("Requested by requester@example.com");
            const description = wrapper.find(`#g-card-description-${notification.id}`).text();
            expect(description).toContain(firstTool.description);
            expect(description).toContain(firstTool.scientific_domain);
            expect(description).toContain(firstTool.requested_version);
            expect(description).toContain(firstTool.tool_url);
            expect(wrapper.find(".tool-request-toggle").exists()).toBe(false);
        });

        it("associates each tool with its own details in requests for multiple tools", async () => {
            const notification = generateToolInstallationRequestNotification({
                content: {
                    tools: [
                        requestedTool({ name: "bwa", description: "Aligner for short reads" }),
                        requestedTool({
                            name: "samtools",
                            description: "SAM/BAM utilities",
                            requested_version: "1.13",
                        }),
                    ],
                },
            });

            const wrapper = await mountNotificationCard(notification);

            const toolItems = wrapper.findAll(".tool-request-tool");
            expect(toolItems).toHaveLength(2);
            const bwaDetails = nth(toolItems, 0).text();
            expect(bwaDetails).toContain("bwa");
            expect(bwaDetails).toContain("Aligner for short reads");
            expect(bwaDetails).not.toContain("SAM/BAM utilities");

            const samtoolsDetails = nth(toolItems, 1).text();
            expect(samtoolsDetails).toContain("samtools");
            expect(samtoolsDetails).toContain("SAM/BAM utilities");
            expect(samtoolsDetails).toContain("1.13");
            expect(samtoolsDetails).not.toContain("Aligner for short reads");
        });

        it("calls the requester's own copy their request", async () => {
            const notification = workflowToolRequest(toolsFromShed(2));

            const wrapper = await mountNotificationCard(notification, {
                currentUser: getFakeRegisteredUser({ email: "jane@example.org" }),
            });

            expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toBe("Your tool request: 2 tools");
        });
    });
});
