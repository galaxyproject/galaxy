import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import WorkflowCard from "./WorkflowCard.vue";

const localVue = getLocalVue();

const WORKFLOW = {
    id: "workflow-id",
    name: "Mapping",
    owner: "test-user",
    annotations: ["Maps <b>paired</b> reads with A &amp; B"],
    tags: [],
    published: false,
    shared: false,
    deleted: false,
    update_time: "2023-01-01T00:00:00.000Z",
    create_time: "2023-01-01T00:00:00.000Z",
};

describe("WorkflowCard", () => {
    it("keeps the formatting of the workflow annotation", () => {
        const wrapper = mount(WorkflowCard as object, {
            propsData: { workflow: WORKFLOW },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn }),
            stubs: { FontAwesomeIcon: true },
        });

        const description = wrapper.find(".g-card-description");
        expect(description.find("b").text()).toBe("paired");
        expect(description.text()).toContain("Maps paired reads with A & B");
    });
});
