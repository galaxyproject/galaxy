import "@/composables/__mocks__/filter";

import { composeStory } from "@storybook/vue3-vite";
import { useStoryMount } from "@tests/vitest/stories";
import type { VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { disposePinia, getActivePinia } from "pinia";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import * as Stories from "./BroadcastForm.stories";
import { generateNewBroadcast, generateRandomString } from "./test.utils";

import BroadcastForm from "./BroadcastForm.vue";

const SUBJECT_INPUT_SELECTOR = "#broadcast-subject";
const MESSAGE_INPUT_SELECTOR = "#broadcast-message";
const ACTION_LINK_SELECTOR = "#create-action-link";
const SUBMIT_BUTTON_SELECTOR = "#broadcast-submit";
const PUBLISHED_WARNING_SELECTOR = "#broadcast-published-warning";

// The shared preview fixture owns real per-user persistence and its cleanup.
vi.unmock("@/composables/hashedUserId");
vi.unmock("@/composables/userLocalStorage");

// BroadcastForm gets its router via the Composition API's useRouter(), which resolves
// through injection rather than the (Options API) `$router` global mocks used to cover.
const mockPush = vi.fn();
vi.mock("vue-router", () => ({
    useRouter: () => ({
        push: (...args: unknown[]) => mockPush(...args),
    }),
}));

beforeEach(() => {
    mockPush.mockClear();
});

async function mountBroadcastForm(props: Partial<InstanceType<typeof BroadcastForm>["$props"]> = {}) {
    // Unit cases keep their original per-case API answers, including random edit vectors.
    const story = composeStory({ ...Stories.NewBroadcast, parameters: { msw: { handlers: [] } } }, Stories.default);
    const root = mountStory(story, {
        props,
        instrumentLocalization: true,
        stubs: {
            FontAwesomeIcon: true,
            // Keep FormElement real so setValue reaches its input/textarea controls.
            GDateTime: true,
            LoadingSpan: true,
            BroadcastContainer: true,
        },
    });
    const pinia = getActivePinia()!;
    onTestFinished(() => disposePinia(pinia));
    await vi.waitFor(() => {
        if (!root.findComponent(BroadcastForm).exists()) {
            throw new Error("Broadcast preview fixture is still initializing.");
        }
    });
    const wrapper = root.findComponent(BroadcastForm);

    await flushPromises();

    return { wrapper, mockRouter: { push: mockPush } };
}

const { server, http } = useServerMock();
const mountStory = useStoryMount();

describe("BroadcastForm.vue", () => {
    function expectSubmitButton(wrapper: VueWrapper, enabled: boolean) {
        expect(wrapper.find(SUBMIT_BUTTON_SELECTOR).exists()).toBeTruthy();
        const button = wrapper.get(SUBMIT_BUTTON_SELECTOR);
        expect(button.attributes("aria-disabled")).toBe(enabled ? undefined : "true");
        expect(button.attributes("data-title")).toBe(enabled ? "" : "Please fill all required fields");
    }

    async function createBroadcast(
        wrapper: VueWrapper,
        mockRouter: { push: ReturnType<typeof vi.fn> },
        actionsLink = false,
    ) {
        server.use(
            http.post("/api/notifications/broadcast", ({ response }) => {
                // We use untyped here because we don't care about the response
                return response.untyped(HttpResponse.json({}, { status: 200 }));
            }),
        );

        expectSubmitButton(wrapper, false);

        await wrapper.get(SUBJECT_INPUT_SELECTOR).setValue("Test subject");
        await wrapper.get(MESSAGE_INPUT_SELECTOR).setValue("Test message");

        if (actionsLink) {
            await wrapper.get(ACTION_LINK_SELECTOR).trigger("click");

            await flushPromises();

            await wrapper.get("#broadcast-action-link-name-0").setValue("Test link name");
            await wrapper.get("#broadcast-action-link-link-0").setValue("https://test.link");
        }

        expectSubmitButton(wrapper, true);

        await wrapper.get(SUBMIT_BUTTON_SELECTOR).trigger("click");

        await flushPromises();

        expect(mockRouter.push).toHaveBeenCalledTimes(1);
        expect(mockRouter.push).toHaveBeenCalledWith("/admin/notifications");
    }

    it("should render form with empty fields and submit button disabled", async () => {
        const { wrapper } = await mountBroadcastForm();

        expectSubmitButton(wrapper, false);
    });

    it("should create broadcast when all inputs are defined", async () => {
        const { wrapper, mockRouter } = await mountBroadcastForm();

        await createBroadcast(wrapper, mockRouter);
    });

    it("should create broadcast with a link when all inputs are defined", async () => {
        const { wrapper, mockRouter } = await mountBroadcastForm();

        await createBroadcast(wrapper, mockRouter, true);
    });

    it("groups each date and time under its title", async () => {
        const { wrapper } = await mountBroadcastForm();

        const legends = ["publication", "expiration"].map((time) =>
            wrapper.get(`fieldset#broadcast-${time}-time-group legend`).text(),
        );
        expect(legends).toEqual(["Publication Time (local time)", "Expiration Time (local time)"]);
    });

    it("groups the action links under their title", async () => {
        const { wrapper } = await mountBroadcastForm();

        expect(wrapper.get("fieldset#broadcast-action-link-group legend").text()).toBe("Action Links");
    });

    it("sends a new-tab target for an action link marked to open in a new tab", async () => {
        let submittedActionLinks: unknown;
        server.use(
            http.post("/api/notifications/broadcast", async ({ request, response }) => {
                submittedActionLinks = (await request.json()).content.action_links;
                return response.untyped(HttpResponse.json({}, { status: 200 }));
            }),
        );
        const { wrapper } = await mountBroadcastForm();

        await wrapper.find(SUBJECT_INPUT_SELECTOR).setValue("Test subject");
        await wrapper.find(MESSAGE_INPUT_SELECTOR).setValue("Test message");
        await wrapper.find(ACTION_LINK_SELECTOR).trigger("click");
        await flushPromises();
        await wrapper.find("#broadcast-action-link-name-0").setValue("Costs");
        await wrapper.find("#broadcast-action-link-link-0").setValue("/costs/");
        await wrapper.find("#broadcast-action-link-new-tab-0").setValue(true);
        await wrapper.find(SUBMIT_BUTTON_SELECTOR).trigger("click");
        await flushPromises();

        expect(submittedActionLinks).toEqual([{ action_name: "Costs", link: "/costs/", target: "_blank" }]);
    });

    it("should get broadcast data when id is defined", async () => {
        const FAKE_BROADCAST = generateNewBroadcast({ actionLink: true });
        server.use(
            http.get("/api/notifications/broadcast/{notification_id}", ({ response }) => {
                return response(200).json(FAKE_BROADCAST);
            }),
        );

        const { wrapper } = await mountBroadcastForm({ id: FAKE_BROADCAST.id });

        await flushPromises();

        expect(wrapper.get<HTMLInputElement>(SUBJECT_INPUT_SELECTOR).element.value).toBe(
            FAKE_BROADCAST.content.subject,
        );
        expect(wrapper.get<HTMLTextAreaElement>(MESSAGE_INPUT_SELECTOR).element.value).toBe(
            FAKE_BROADCAST.content.message,
        );
        expect((wrapper.find("#broadcast-action-link-name-0").element as HTMLInputElement).value).toBe(
            FAKE_BROADCAST.content.action_links![0]!.action_name,
        );
        expect((wrapper.find("#broadcast-action-link-link-0").element as HTMLInputElement).value).toBe(
            FAKE_BROADCAST.content.action_links![0]!.link,
        );
    });

    it("should update broadcast when id is defined and all inputs are defined", async () => {
        const FAKE_BROADCAST = generateNewBroadcast({ actionLink: true });
        server.use(
            http.get("/api/notifications/broadcast/{notification_id}", ({ response }) => {
                return response(200).json(FAKE_BROADCAST);
            }),

            http.put("/api/notifications/broadcast/{notification_id}", ({ response }) => {
                return response(204).empty();
            }),
        );

        const { wrapper, mockRouter } = await mountBroadcastForm({ id: FAKE_BROADCAST.id });

        const newSubject = generateRandomString();
        await wrapper.get(SUBJECT_INPUT_SELECTOR).setValue(newSubject);

        expectSubmitButton(wrapper, true);

        await wrapper.get(SUBMIT_BUTTON_SELECTOR).trigger("click");

        await flushPromises();

        expect(mockRouter.push).toHaveBeenCalledTimes(1);
        expect(mockRouter.push).toHaveBeenCalledWith("/admin/notifications");
    });

    it("should not show the published warning when editing a scheduled broadcast", async () => {
        const FAKE_BROADCAST = generateNewBroadcast({ published: false });
        server.use(
            http.get("/api/notifications/broadcast/{notification_id}", ({ response }) => {
                return response(200).json(FAKE_BROADCAST);
            }),
        );

        const { wrapper } = await mountBroadcastForm({ id: FAKE_BROADCAST.id });

        expect(wrapper.find(PUBLISHED_WARNING_SELECTOR).exists()).toBeFalsy();
    });

    it("should show the published warning when editing a published broadcast", async () => {
        const FAKE_BROADCAST = generateNewBroadcast({ published: true });
        server.use(
            http.get("/api/notifications/broadcast/{notification_id}", ({ response }) => {
                return response(200).json(FAKE_BROADCAST);
            }),
        );

        const { wrapper } = await mountBroadcastForm({ id: FAKE_BROADCAST.id });

        expect(wrapper.find(PUBLISHED_WARNING_SELECTOR).exists()).toBeTruthy();
    });
});
