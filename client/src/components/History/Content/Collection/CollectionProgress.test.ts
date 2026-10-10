import { getLocalVue } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";

import { JobStateSummary } from "./JobStateSummary";

import CollectionProgress from "./CollectionProgress.vue";

const localVue = getLocalVue();

enableAutoUnmount(afterEach);

type JobStates = Record<string, number>;

function summaryOf(jobStates: JobStates) {
    return new JobStateSummary({ job_state_summary: jobStates, populated_state: {} });
}

function mountWithJobs(jobStates: JobStates) {
    return mount(CollectionProgress, {
        props: { summary: summaryOf(jobStates) },
        global: localVue,
    });
}

/** Rendered progress bars as `{ <aria-label>: <aria-valuenow> }`. */
function renderedBars(wrapper: VueWrapper) {
    return Object.fromEntries(
        wrapper
            .findAll('[role="progressbar"]')
            .map((bar) => [bar.attributes("aria-label"), bar.attributes("aria-valuenow")]),
    );
}

describe("CollectionProgress", () => {
    it.each<{ name: string; jobStates: JobStates; bars: Record<string, string> }>([
        {
            name: "running jobs as a Running bar",
            jobStates: { all_jobs: 3, running: 3 },
            bars: { "3 Running": "3" },
        },
        {
            name: "failed, ok and running jobs as separate bars",
            jobStates: { all_jobs: 5, running: 3, failed: 1, ok: 1 },
            bars: { "1 Error": "1", "1 OK": "1", "3 Running": "3" },
        },
        {
            name: "queued jobs as a Waiting bar",
            jobStates: { all_jobs: 3, queued: 3 },
            bars: { "3 Waiting": "3" },
        },
    ])("shows $name", ({ jobStates, bars }) => {
        const wrapper = mountWithJobs(jobStates);

        expect(renderedBars(wrapper)).toEqual(bars);
    });

    it("updates the bars as job states change", async () => {
        const wrapper = mountWithJobs({ all_jobs: 3, running: 3, ok: 0 });
        expect(renderedBars(wrapper)).toEqual({ "3 Running": "3" });

        await wrapper.setProps({ summary: summaryOf({ all_jobs: 3, running: 1, ok: 2 }) });

        expect(renderedBars(wrapper)).toEqual({ "2 OK": "2", "1 Running": "1" });
    });

    it("labels the group of bars for assistive technology", () => {
        const wrapper = mountWithJobs({ all_jobs: 3, running: 3 });

        expect(wrapper.get('[role="group"]').attributes("aria-label")).toBe("Job states");
    });

    it("hides the progress bar once every job is terminal", () => {
        const wrapper = mountWithJobs({ all_jobs: 2, ok: 2 });

        expect(wrapper.find('[role="group"]').exists()).toBe(false);
    });
});
