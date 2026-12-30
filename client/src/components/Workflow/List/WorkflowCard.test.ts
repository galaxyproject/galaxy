import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import WorkflowCard from "./WorkflowCard.vue";

const localVue = getLocalVue();

const ANNOTATION = "Maps <b>paired</b> reads with A &amp; B";

const WORKFLOW = {
    id: "workflow-id",
    name: "Mapping",
    owner: "test-user",
    annotations: [ANNOTATION],
    tags: [],
    published: false,
    shared: false,
    deleted: false,
    update_time: "2023-01-01T00:00:00.000Z",
    create_time: "2023-01-01T00:00:00.000Z",
};

describe("WorkflowCard", () => {
    it("renders the workflow annotation as HTML through the text profile, so it keeps its formatting", () => {
        vi.mocked(sanitizeHtml).mockClear();
        const wrapper = mount(WorkflowCard as object, {
            propsData: { workflow: WORKFLOW },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn }),
            stubs: { FontAwesomeIcon: true },
        });

        expect(sanitizeHtml).toHaveBeenCalledWith(ANNOTATION, "text");
        const description = wrapper.find(".g-card-description");
        expect(description.find("b").text()).toBe("paired");
        expect(description.text()).toContain("Maps paired reads with A & B");
    });
});
