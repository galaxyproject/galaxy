import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import ContentOptions from "./ContentOptions.vue";

const localVue = getLocalVue();

function mountContentOptions(state: string, isDataset = true) {
    return mount(ContentOptions as object, {
        props: {
            isDataset,
            isHistoryItem: true,
            state,
            itemUrls: { edit: "datasets/dataset-id/edit" },
        },
        global: localVue,
        pinia: createTestingPinia({ createSpy: vi.fn }),
    });
}

describe("ContentOptions", () => {
    it.each(["new", "queued", "running", "waiting", "ok", "error"])(
        "lets the user edit a dataset in state %s",
        async (state) => {
            const wrapper = mountContentOptions(state);
            const editButton = wrapper.find(".edit-btn");

            await editButton.trigger("click");

            expect(editButton.attributes("aria-disabled")).toBeUndefined();
            expect(wrapper.emitted("edit")).toHaveLength(1);
        },
    );

    it.each(["upload", "discarded"])("does not let the user edit a dataset in state %s", async (state) => {
        const wrapper = mountContentOptions(state);
        const editButton = wrapper.find(".edit-btn");

        await editButton.trigger("click");

        expect(editButton.attributes("aria-disabled")).toBe("true");
        expect(wrapper.emitted("edit")).toBeUndefined();
    });

    it.each(["new", "queued", "running"])("does not let the user edit a collection in state %s", async (state) => {
        const wrapper = mountContentOptions(state, false);
        const editButton = wrapper.find(".edit-btn");

        await editButton.trigger("click");

        expect(editButton.attributes("aria-disabled")).toBe("true");
        expect(wrapper.emitted("edit")).toBeUndefined();
    });
});
