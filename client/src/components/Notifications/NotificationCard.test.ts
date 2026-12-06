import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount, RouterLinkStub, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import type { StorageOperationNotification, ToolCompletionNotification } from "@/api/notifications";
import {
    generateMessageNotification,
    generateNewSharedItemNotification,
    generateToolInstallationRequestNotification,
} from "@/components/Notifications/test-utils";
import { sanitizeHtml } from "@/directives/sanitizeHtml";
import { useNotificationsStore } from "@/stores/notificationsStore";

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

async function mountComponent(component: object, propsData: object = {}): Promise<VueWrapper> {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);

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

    it("tool_installation_request notification shows tool name in title and details in description", async () => {
        const notification = generateToolInstallationRequestNotification();

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        const firstTool = notification.content.tools[0]!;
        expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toContain(firstTool.name);

        // Description area should show tool installation request details
        const descriptionArea = wrapper.find(`#g-card-description-${notification.id}`);
        expect(descriptionArea.text()).toContain(firstTool.description);
        expect(descriptionArea.text()).toContain(firstTool.scientific_domain);
        expect(descriptionArea.text()).toContain(firstTool.requested_version);
        expect(descriptionArea.text()).toContain(notification.content.requester_email);
    });

    it("tool_installation_request notification shows the tool shed id alongside the tool name", async () => {
        const notification = generateToolInstallationRequestNotification();
        notification.content.tools = [
            {
                name: "bwa",
                tool_shed_id: "toolshed.g2.bx.psu.edu/repos/devteam/bwa",
                tool_url: null,
                description: null,
                scientific_domain: null,
                requested_version: "0.7.17",
            },
        ];

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        const descriptionArea = wrapper.find(`#g-card-description-${notification.id}`);
        expect(descriptionArea.text()).toContain("Tool shed ID");
        expect(descriptionArea.text()).toContain("toolshed.g2.bx.psu.edu/repos/devteam/bwa");
    });

    it("tool_installation_request notification associates details with each tool in multi-tool requests", async () => {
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

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        expect(wrapper.find(`#g-card-title-${notification.id}`).text()).toContain("Tool Installation Request: 2 tools");

        // Each tool's list item must contain its own details and not the other tool's.
        const toolItems = wrapper.findAll("ul:not(.list-unstyled) > li");
        expect(toolItems).toHaveLength(2);
        expect(toolItems.at(0)!.text()).toContain("bwa");
        expect(toolItems.at(0)!.text()).toContain("Aligner for short reads");
        expect(toolItems.at(0)!.text()).not.toContain("SAM/BAM utilities");
        expect(toolItems.at(1)!.text()).toContain("samtools");
        expect(toolItems.at(1)!.text()).toContain("SAM/BAM utilities");
        expect(toolItems.at(1)!.text()).toContain("1.13");
        expect(toolItems.at(1)!.text()).not.toContain("Aligner for short reads");
    });

    it("tool_installation_request notification links the workflow id to its run page", async () => {
        const notification = generateToolInstallationRequestNotification();
        notification.content.workflow_id = "encoded-workflow-id-abc";

        const wrapper = await mountComponent(NotificationCard, {
            notification,
        });

        const workflowLink = wrapper.findComponent(RouterLinkStub);
        expect(workflowLink.exists()).toBe(true);
        expect(workflowLink.props("to")).toBe(`/workflows/run?id=${notification.content.workflow_id}`);
    });
});
