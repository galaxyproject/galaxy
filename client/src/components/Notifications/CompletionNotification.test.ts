import { getLocalVue } from "@tests/vitest/helpers";
import { DOMWrapper, mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { HttpResponse } from "msw";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import type { UserNotificationPreferences } from "@/api/notifications";
import { setMockConfig } from "@/composables/__mocks__/config";

import CompletionNotification from "@/components/Notifications/CompletionNotification.vue";

vi.mock("@/composables/config");

const { server, http } = useServerMock();
const category = "workflow_execution_completed";
const bellSelector = "[data-test-id='completion-notification-button']";
const notificationSelector = "[data-test-id='send-notification-checkbox']";
const emailSelector = "[data-test-id='completion-email-checkbox']";
const body = new DOMWrapper(document.body);
let preferences: UserNotificationPreferences;
let updates: unknown[];
let reads: number;
let wrappers: VueWrapper[];

async function mountControl(kind: "workflow" | "tool" = "workflow", open = true) {
    const wrapper = mount(CompletionNotification, {
        attachTo: document.body,
        props: {
            kind,
            modelValue: false,
            "onUpdate:modelValue": (modelValue: boolean) =>
                Promise.resolve().then(() => wrapper.setProps({ modelValue })),
        },
        global: getLocalVue(),
    });
    wrappers.push(wrapper);
    await flushPromises();
    if (open) {
        await wrapper.get(bellSelector).trigger("click");
    }
    await flushPromises();
    return wrapper;
}

describe("Run completion notification bell", () => {
    beforeEach(() => {
        setMockConfig({ enable_notification_system: true });
        updates = [];
        reads = 0;
        wrappers = [];
        preferences = {
            [category]: { enabled: true, channels: { email: false, push: true } },
            tool_execution_completed: { enabled: true, channels: { email: false, push: true } },
            message: { enabled: true, channels: { email: true, push: true } },
        };
        server.use(
            http.get("/api/notifications/preferences", ({ response }) => {
                reads++;
                return response(200).json({ preferences }, { headers: { "supported-channels": "push,email" } });
            }),
            http.put("/api/notifications/preferences", async ({ request, response }) => {
                const payload = await request.json();
                updates.push(payload);
                preferences = { ...preferences, ...payload.preferences };
                return response(200).json({ preferences });
            }),
        );
    });

    afterEach(() => {
        wrappers.forEach((wrapper) => wrapper.unmount());
        document.body.innerHTML = "";
    });

    it("starts off and loads delivery preferences only when the bell is opened", async () => {
        const wrapper = await mountControl("tool", false);
        expect(reads).toBe(0);
        expect(wrapper.get(bellSelector).attributes("aria-label")).toContain("off for this run");
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        expect(reads).toBe(1);
        expect(body.get<HTMLInputElement>(notificationSelector).element.checked).toBe(false);
    });

    it.each(["tool", "workflow"] as const)("keeps the %s notification choice local to this run", async (kind) => {
        const wrapper = await mountControl(kind);
        await body.get(notificationSelector).setValue(true);
        await flushPromises();
        expect(wrapper.props("modelValue")).toBe(true);
        expect(wrapper.get(bellSelector).attributes("aria-label")).toContain("on for this run");
        await body.get(notificationSelector).setValue(false);
        await flushPromises();
        expect(updates).toEqual([]);
        expect(preferences[category]!.enabled).toBe(true);
    });

    it.each(["tool", "workflow"] as const)(
        "saves only %s delivery settings without opting this run in",
        async (kind) => {
            const key = kind === "tool" ? "tool_execution_completed" : category;
            const wrapper = await mountControl(kind);
            await body.get(emailSelector).setValue(true);
            await flushPromises();
            expect(updates).toEqual([
                { preferences: { [key]: { enabled: true, channels: { email: true, push: true } } } },
            ]);
            expect(preferences.message!.channels.email).toBe(true);
            expect(wrapper.props("modelValue")).toBe(false);
            expect(body.text()).toContain("Saved for future and active");
        },
    );

    it("applies an email choice made while delivery preferences are reloading", async () => {
        const wrapper = await mountControl("tool");
        // close and reopen the popover; hold the second preferences request open
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        let releaseRead!: () => void;
        const readHeld = new Promise<void>((resolve) => (releaseRead = resolve));
        server.use(
            http.get("/api/notifications/preferences", async ({ response }) => {
                reads++;
                await readHeld;
                return response(200).json({ preferences }, { headers: { "supported-channels": "push,email" } });
            }),
        );
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        expect(reads).toBe(2);
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([true]);

        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(updates).toEqual([]);
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(true);

        releaseRead();
        await flushPromises();
        expect(updates).toEqual([
            {
                preferences: {
                    tool_execution_completed: { enabled: true, channels: { email: true, push: true } },
                },
            },
        ]);
        expect(preferences.tool_execution_completed!.channels.email).toBe(true);
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(true);
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([false]);
    });

    it("does not let a reload started during a save overwrite the saved email choice", async () => {
        const wrapper = await mountControl();
        let releaseWrite!: () => void;
        let releaseRead!: () => void;
        const writeHeld = new Promise<void>((resolve) => (releaseWrite = resolve));
        const readHeld = new Promise<void>((resolve) => (releaseRead = resolve));
        const stale = structuredClone(preferences);
        server.use(
            http.get("/api/notifications/preferences", async ({ response }) => {
                reads++;
                await readHeld;
                return response(200).json({ preferences: stale }, { headers: { "supported-channels": "push,email" } });
            }),
            http.put("/api/notifications/preferences", async ({ request, response }) => {
                const payload = await request.json();
                updates.push(payload);
                preferences = { ...preferences, ...payload.preferences };
                await writeHeld;
                return response(200).json({ preferences });
            }),
        );
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(updates).toHaveLength(1);
        // close and reopen the popover while the save is still in flight
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        releaseWrite();
        await flushPromises();
        releaseRead();
        await flushPromises();
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(true);
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([false]);
    });

    it("sends a follow-up PUT when the email choice changes during a save", async () => {
        await mountControl();
        let releaseFirstWrite!: () => void;
        const firstWriteHeld = new Promise<void>((resolve) => (releaseFirstWrite = resolve));
        server.use(
            http.put("/api/notifications/preferences", async ({ request, response }) => {
                const payload = await request.json();
                updates.push(payload);
                preferences = { ...preferences, ...payload.preferences };
                if (updates.length === 1) {
                    await firstWriteHeld;
                }
                return response(200).json({ preferences });
            }),
        );
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        await body.get(emailSelector).setValue(false);
        await flushPromises();
        expect(updates).toHaveLength(1);
        releaseFirstWrite();
        await flushPromises();
        expect(updates).toEqual([
            { preferences: { [category]: { enabled: true, channels: { email: true, push: true } } } },
            { preferences: { [category]: { enabled: true, channels: { email: false, push: true } } } },
        ]);
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(false);
    });

    it("shows the stored email value instead of retrying when the server keeps a different one", async () => {
        const wrapper = await mountControl();
        server.use(
            http.put("/api/notifications/preferences", async ({ request, response }) => {
                updates.push(await request.json());
                return response(200).json({ preferences });
            }),
        );
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(updates).toHaveLength(1);
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(false);
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([false]);
    });

    it("drops an email choice made during a reload that fails", async () => {
        const wrapper = await mountControl();
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        let releaseRead!: () => void;
        const readHeld = new Promise<void>((resolve) => (releaseRead = resolve));
        server.use(
            http.get("/api/notifications/preferences", async () => {
                await readHeld;
                return HttpResponse.error();
            }),
        );
        await wrapper.get(bellSelector).trigger("click");
        await flushPromises();
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(true);
        releaseRead();
        await flushPromises();
        expect(updates).toEqual([]);
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(false);
        expect(body.text()).toContain("Could not load or save settings");
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([false]);
    });

    it("warns about an account mute and does not silently undo it when changing email", async () => {
        preferences[category]!.enabled = false;
        await mountControl();
        expect(body.text()).toContain("notifications are off in your account");
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(preferences[category]!.enabled).toBe(false);
    });

    it("keeps the saved email setting when an update fails and releases the run button", async () => {
        const wrapper = await mountControl();
        server.use(http.put("/api/notifications/preferences", () => HttpResponse.error()));
        await body.get(emailSelector).setValue(true);
        await flushPromises();
        expect(body.get<HTMLInputElement>(emailSelector).element.checked).toBe(false);
        expect(body.text()).toContain("Could not load or save settings");
        expect(wrapper.emitted("busy")?.at(-1)).toEqual([false]);
    });

    it("allows a per-run request even if delivery preferences cannot be loaded", async () => {
        server.use(http.get("/api/notifications/preferences", () => HttpResponse.error()));
        const wrapper = await mountControl();
        expect(body.text()).toContain("Retry");
        await body.get(notificationSelector).setValue(true);
        await flushPromises();
        expect(wrapper.props("modelValue")).toBe(true);
        expect(updates).toEqual([]);
    });

    it("explains when email is unavailable", async () => {
        server.use(
            http.get("/api/notifications/preferences", ({ response }) =>
                response(200).json({ preferences }, { headers: { "supported-channels": "push" } }),
            ),
        );
        await mountControl();
        expect(body.find(emailSelector).exists()).toBe(false);
        expect(body.text()).toContain("Email delivery is not available");
    });

    it("hides the bell when notifications are disabled", async () => {
        setMockConfig({ enable_notification_system: false, server_mail_configured: false });
        const wrapper = await mountControl("workflow", false);
        expect(wrapper.find(bellSelector).exists()).toBe(false);
        expect(reads).toBe(0);
    });
    it("offers a per-run email without notification preferences on SMTP-only servers", async () => {
        setMockConfig({ enable_notification_system: false, server_mail_configured: true });
        const wrapper = await mountControl();
        expect(body.text()).toContain("Email me");
        expect(body.text()).toContain("When this run needs attention or finishes.");
        expect(body.find(emailSelector).exists()).toBe(false);
        expect(body.find("a").exists()).toBe(false);
        await body.get(notificationSelector).setValue(true);
        await flushPromises();
        expect(wrapper.props("modelValue")).toBe(true);
        expect(reads).toBe(0);
        expect(updates).toEqual([]);
    });
});
