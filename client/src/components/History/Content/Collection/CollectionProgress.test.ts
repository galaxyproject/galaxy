import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it } from "vitest";

import { JobStateSummary } from "./JobStateSummary";

import CollectionProgress from "./CollectionProgress.vue";

const localVue = getLocalVue();

async function mountComponent(dsc: object) {
    const jobStateSummary = new JobStateSummary(dsc);

    const wrapper = mount(CollectionProgress, {
        props: {
            summary: jobStateSummary,
        },
        global: localVue,
    });

    await flushPromises();

    return wrapper;
}

function bar(wrapper: Awaited<ReturnType<typeof mountComponent>>, label: string) {
    return wrapper.get(`[role="progressbar"][aria-label="${label}"]`);
}

describe("CollectionProgress", () => {
    it("should display the correct number of items", async () => {
        const dsc = { job_state_summary: { all_jobs: 3, running: 3 }, populated_state: {} };

        const wrapper = await mountComponent(dsc);

        expect(bar(wrapper, "3 Running").attributes("aria-valuenow")).toBe("3");
    });

    it("should correctly display states", async () => {
        const dsc = { job_state_summary: { all_jobs: 5, running: 3, failed: 1, ok: 1 }, populated_state: {} };

        const wrapper = await mountComponent(dsc);

        expect(bar(wrapper, "3 Running").attributes("aria-valuenow")).toBe("3");
        expect(bar(wrapper, "1 OK").attributes("aria-valuenow")).toBe("1");
        expect(bar(wrapper, "1 Error").attributes("aria-valuenow")).toBe("1");
    });

    it("should update as dataset states change", async () => {
        const dsc = { job_state_summary: { all_jobs: 3, running: 3, ok: 0 }, populated_state: {} };

        const wrapper = await mountComponent(dsc);

        expect(bar(wrapper, "3 Running").attributes("aria-valuenow")).toBe("3");

        dsc["job_state_summary"]["ok"] = 2;
        dsc["job_state_summary"]["running"] = 1;

        await wrapper.setProps({ summary: new JobStateSummary(dsc) });

        expect(bar(wrapper, "1 Running").attributes("aria-valuenow")).toBe("1");
        expect(bar(wrapper, "2 OK").attributes("aria-valuenow")).toBe("2");
    });

    it("should be visible when all jobs are queued", async () => {
        const dsc = { job_state_summary: { all_jobs: 3, queued: 3 }, populated_state: {} };

        const wrapper = await mountComponent(dsc);

        expect(bar(wrapper, "3 Waiting").attributes("aria-valuenow")).toBe("3");
    });

    it("labels the group of bars for assistive technology", async () => {
        const dsc = { job_state_summary: { all_jobs: 3, running: 3 }, populated_state: {} };

        const wrapper = await mountComponent(dsc);

        expect(wrapper.get('[role="group"]').attributes("aria-label")).toBe("Job states");
    });
});
