import { composeStories } from "@storybook/vue3-vite";
import { getLocalVue } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import { mount, type VueWrapper } from "@vue/test-utils";
import { describe, expect, it, onTestFinished } from "vitest";

import * as CollectionProgressStories from "./CollectionProgress.stories";
import { jobStateSummary } from "./test_fixtures";

import CollectionProgress from "./CollectionProgress.vue";

const stories = composeStories(CollectionProgressStories);
const mountStory = useStoryMount();

/** Rendered progress bars as `{ <aria-label>: <aria-valuenow> }`. */
function renderedBars(wrapper: VueWrapper) {
    return Object.fromEntries(
        wrapper
            .findAll('[role="progressbar"]')
            .map((bar) => [bar.attributes("aria-label"), bar.attributes("aria-valuenow")]),
    );
}

describe("CollectionProgress", () => {
    it.each([
        { name: "running jobs as a Running bar", story: stories.Running, bars: { "3 Running": "3" } },
        {
            name: "failed, ok and running jobs as separate bars",
            story: stories.FailedOkAndRunning,
            bars: { "1 Error": "1", "1 OK": "1", "3 Running": "3" },
        },
        { name: "queued jobs as a Waiting bar", story: stories.Queued, bars: { "3 Waiting": "3" } },
    ])("shows $name", ({ story, bars }) => {
        const wrapper = mountStory(story);

        expect(renderedBars(wrapper)).toEqual(bars);
    });

    it("updates the bars as job states change", async () => {
        // A plain mount, as a story can't change a live mount's props.
        const wrapper = mount(CollectionProgress, {
            props: { summary: stories.Running.args.summary! },
            global: getLocalVue(),
        });
        onTestFinished(() => wrapper.unmount());
        expect(renderedBars(wrapper)).toEqual({ "3 Running": "3" });

        await wrapper.setProps({ summary: jobStateSummary({ all_jobs: 3, running: 1, ok: 2 }) });

        expect(renderedBars(wrapper)).toEqual({ "2 OK": "2", "1 Running": "1" });
    });

    it("labels the group of bars for assistive technology", () => {
        const wrapper = mountStory(stories.Running);

        expect(wrapper.get('[role="group"]').attributes("aria-label")).toBe("Job states");
    });

    it("hides the progress bar once every job is terminal", () => {
        const wrapper = mountStory(stories.AllOk);

        expect(wrapper.find('[role="group"]').exists()).toBe(false);
    });
});
