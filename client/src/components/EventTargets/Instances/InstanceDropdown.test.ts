import { getLocalVue } from "@tests/vitest/helpers";
import { shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import type { UserEventTargetModel } from "@/api/eventTargets";
import { Toast } from "@/composables/toast";

import EventTargetInstanceDropdown from "./InstanceDropdown.vue";
import ConfigurationInstanceDropdown from "@/components/ConfigTemplates/InstanceDropdown.vue";

vi.mock("@/composables/toast");

const toastError = vi.mocked(Toast.error);

vi.mock("@/stores/eventTargetTemplatesStore", () => ({
    useEventTargetTemplatesStore: () => ({
        canUpgrade: () => false,
    }),
}));

const { server, http } = useServerMock();

const EVENT_TARGET: UserEventTargetModel = {
    uuid: "test-event-target-id",
    name: "Test Event Target",
    description: null,
    template_id: "simple_variable",
    template_version: 0,
    active: true,
    hidden: false,
    purged: false,
    secrets: [],
    type: "http",
    variables: null,
};

describe("Event Target Instance Dropdown", () => {
    const localVue = getLocalVue(true);

    beforeEach(() => {
        server.resetHandlers();
        toastError.mockClear();
    });

    it("emits entryRemoved when remove succeeds", async () => {
        let requestBody: Record<string, unknown> | undefined;
        server.use(
            http.put("/api/event_target_instances/{uuid}", async ({ request, response }) => {
                requestBody = (await request.json()) as Record<string, unknown>;
                return response(200).json(EVENT_TARGET);
            }),
        );

        const wrapper = shallowMount(EventTargetInstanceDropdown as object, {
            localVue,
            propsData: {
                eventTarget: EVENT_TARGET,
            },
        });

        wrapper.findComponent(ConfigurationInstanceDropdown).vm.$emit("remove");
        await flushPromises();

        expect(requestBody).toEqual({ hidden: true });
        expect(wrapper.emitted("entryRemoved")).toBeTruthy();
        expect(toastError).not.toHaveBeenCalled();
    });

    it("shows toast and does not emit entryRemoved when remove fails", async () => {
        server.use(
            http.put("/api/event_target_instances/{uuid}", ({ response }) => {
                return response("4XX").json({ err_code: 400, err_msg: "Unable to remove" }, { status: 400 });
            }),
        );

        const wrapper = shallowMount(EventTargetInstanceDropdown as object, {
            localVue,
            propsData: {
                eventTarget: EVENT_TARGET,
            },
        });

        wrapper.findComponent(ConfigurationInstanceDropdown).vm.$emit("remove");
        await flushPromises();

        expect(toastError).toHaveBeenCalledWith("Unable to remove", "Failed to remove instance");
        expect(wrapper.emitted("entryRemoved")).toBeFalsy();
    });
});
