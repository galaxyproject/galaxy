import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import { DatasetStateSummary } from "./DatasetStateSummary";

import DatasetProgress from "./DatasetProgress.vue";

const localVue = getLocalVue();

function mountComponent(elementsStates: Record<string, number>) {
    return mount(DatasetProgress, {
        props: { summary: new DatasetStateSummary({ elements_states: elementsStates }) },
        global: localVue,
    });
}

function bar(wrapper: ReturnType<typeof mountComponent>, label: string) {
    return wrapper.get(`[role="progressbar"][aria-label="${label}"]`);
}

describe("DatasetProgress", () => {
    it("shows one named bar per dataset state against the total", () => {
        const wrapper = mountComponent({ ok: 2, error: 1, running: 3, queued: 4 });

        expect(bar(wrapper, "1 Error").attributes("aria-valuenow")).toBe("1");
        expect(bar(wrapper, "2 OK").attributes("aria-valuenow")).toBe("2");
        expect(bar(wrapper, "3 Running").attributes("aria-valuenow")).toBe("3");
        expect(bar(wrapper, "4 Waiting").attributes("aria-valuenow")).toBe("4");
        expect(wrapper.findAll('[role="progressbar"]').every((b) => b.attributes("aria-valuemax") === "10")).toBe(true);
    });

    it("leaves out states without datasets", () => {
        const wrapper = mountComponent({ ok: 1, running: 1 });

        expect(wrapper.findAll('[role="progressbar"]')).toHaveLength(2);
    });

    it("labels the group of bars for assistive technology", () => {
        const wrapper = mountComponent({ running: 3 });

        expect(wrapper.get('[role="group"]').attributes("aria-label")).toBe("Dataset states");
    });

    it("renders no bars once every dataset is in a terminal state", () => {
        const wrapper = mountComponent({ ok: 3 });

        expect(wrapper.find('[role="progressbar"]').exists()).toBe(false);
    });
});
