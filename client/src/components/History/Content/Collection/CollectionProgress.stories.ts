import type { Meta, StoryObj } from "@storybook/vue3-vite";
import { expect, within } from "storybook/test";

import { jobStateSummary } from "./test_fixtures";

import CollectionProgress from "./CollectionProgress.vue";

/**
 * The bar under a collection in the history panel while the jobs making its elements run: failed jobs
 * red, finished green, running yellow and waiting grey.
 */
const meta = {
    title: "History/Content/Collection/CollectionProgress",
    component: CollectionProgress,
    // A JobStateSummary instance; the Controls panel would replace it with a plain object.
    argTypes: { summary: { control: false } },
} satisfies Meta<typeof CollectionProgress>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Checks the "Job states" group shows exactly these bars, in order, each named by its count and state. */
async function seeBars(canvasElement: HTMLElement, expected: [name: string, count: string][]) {
    const group = within(within(canvasElement).getByRole("group", { name: "Job states" }));
    const bars = group.getAllByRole("progressbar");
    await expect(bars).toHaveLength(expected.length);
    for (const [index, [name, count]] of expected.entries()) {
        await expect(bars[index]).toHaveAccessibleName(name);
        await expect(bars[index]).toHaveAttribute("aria-valuenow", count);
    }
}

export const Running: Story = {
    args: { summary: jobStateSummary({ all_jobs: 3, running: 3 }) },
    play: async ({ canvasElement }) => {
        await seeBars(canvasElement, [["3 Running", "3"]]);
    },
};

export const FailedOkAndRunning: Story = {
    args: { summary: jobStateSummary({ all_jobs: 5, running: 3, failed: 1, ok: 1 }) },
    play: async ({ canvasElement }) => {
        await seeBars(canvasElement, [
            ["1 Error", "1"],
            ["1 OK", "1"],
            ["3 Running", "3"],
        ]);
    },
};

export const Queued: Story = {
    args: { summary: jobStateSummary({ all_jobs: 3, queued: 3 }) },
    play: async ({ canvasElement }) => {
        await seeBars(canvasElement, [["3 Waiting", "3"]]);
    },
};

/** Once every job has finished OK, the bar goes away. */
export const AllOk: Story = {
    args: { summary: jobStateSummary({ all_jobs: 2, ok: 2 }) },
    play: async ({ canvasElement }) => {
        // The summary is synchronous; the story is mounted before this play runs.
        await expect(within(canvasElement).queryAllByRole("progressbar")).toHaveLength(0);
    },
};
