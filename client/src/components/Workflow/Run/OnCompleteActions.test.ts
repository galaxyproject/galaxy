import { createTestingPinia } from "@pinia/testing";
import { nth } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import type { UserEventTargetModel } from "@/api/eventTargets";
import { useFileSources } from "@/composables/fileSources";
import { useEventTargetInstancesStore } from "@/stores/eventTargetInstancesStore";

import OnCompleteActions from "./OnCompleteActions.vue";

vi.mock("@/composables/fileSources");

const EXPORT_CONFIG = {
    target_uri: "gxfiles://export/results",
    model_store_format: "rocrate.zip",
    include_files: true,
    include_hidden: false,
    include_deleted: false,
};

function eventTarget(overrides: Partial<UserEventTargetModel>): UserEventTargetModel {
    return {
        uuid: "target-1",
        name: "Notify CI",
        description: null,
        template_id: "http",
        template_version: 0,
        type: "http",
        active: true,
        hidden: false,
        purged: false,
        secrets: [],
        variables: null,
        ...overrides,
    };
}

function mountActions(modelValue: object[] = [], eventTargets: UserEventTargetModel[] = []) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: true });
    useEventTargetInstancesStore().instances = eventTargets;
    return mount(OnCompleteActions as object, {
        props: { modelValue },
        global: { plugins: [pinia], stubs: { ExportOnCompleteWizard: true, FileSourceNameSpan: true, GModal: true } },
    });
}

function lastActions(wrapper: ReturnType<typeof mountActions>) {
    return nth(wrapper.emitted<[object[]]>("update:modelValue"), -1)[0];
}

describe("OnCompleteActions", () => {
    beforeEach(() => {
        vi.mocked(useFileSources).mockReturnValue({ hasWritable: ref(true) } as unknown as ReturnType<
            typeof useFileSources
        >);
    });

    it("drops the export action when the export switch is turned off", async () => {
        const wrapper = mountActions([{ export_to_file_source: EXPORT_CONFIG }]);
        const exportSwitch = wrapper.find("[data-test-id='export-enabled-checkbox']");
        expect((exportSwitch.element as HTMLInputElement).checked).toBe(true);

        await exportSwitch.setValue(false);

        expect(lastActions(wrapper)).toEqual([]);
    });

    it("emits a send_event action for the chosen event target", async () => {
        vi.mocked(useFileSources).mockReturnValue({ hasWritable: ref(false) } as unknown as ReturnType<
            typeof useFileSources
        >);
        const wrapper = mountActions([], [eventTarget({}), eventTarget({ uuid: "target-2", name: "Other" })]);

        await wrapper.find("[data-test-id='event-target-enabled-checkbox']").setValue(true);
        expect(lastActions(wrapper)).toEqual([{ send_event: { target: "target-1" } }]);

        await wrapper.find("[data-test-id='event-target-select']").setValue("target-2");
        expect(lastActions(wrapper)).toEqual([{ send_event: { target: "target-2" } }]);

        await wrapper.find("[data-test-id='event-target-enabled-checkbox']").setValue(false);
        expect(lastActions(wrapper)).toEqual([]);
    });

    it("restores the event target from an existing send_event action", () => {
        const wrapper = mountActions(
            [{ send_event: { target: "target-2" } }],
            [eventTarget({}), eventTarget({ uuid: "target-2", name: "Other" })],
        );

        const select = wrapper.find("[data-test-id='event-target-select']");
        expect((select.element as HTMLSelectElement).value).toBe("target-2");
    });

    it("only offers active, visible event targets", () => {
        vi.mocked(useFileSources).mockReturnValue({ hasWritable: ref(false) } as unknown as ReturnType<
            typeof useFileSources
        >);
        const wrapper = mountActions(
            [],
            [eventTarget({ uuid: "a", active: false }), eventTarget({ uuid: "b", hidden: true })],
        );

        expect(wrapper.find("[data-test-id='event-target-enabled-checkbox']").exists()).toBe(false);
    });
});
