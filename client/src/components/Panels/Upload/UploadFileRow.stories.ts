import type { Meta, StoryContext, StoryObj } from "@storybook/vue3-vite";
import { getFakeHistorySummary } from "@tests/test-data";
import { withCurrentHistory } from "@tests/test-data/currentHistory";
import { expect } from "storybook/test";
import { h } from "vue";

import { makeLocalFileItem, makeUrlItem, withUploadState } from "@/composables/upload/testHelpers/uploadFixtures";
import type { CompositeFileUploadItem } from "@/composables/upload/uploadItemTypes";

import UploadFileRow from "./UploadFileRow.vue";

const HISTORY_ID = "c4f1a2b3d5e60718";
const LINK = "https://zenodo.org/records/582600/files/mutant_R1.fastq";
const HISTORY = getFakeHistorySummary({
    id: HISTORY_ID,
    name: "Mutation calling",
    url: `/api/histories/${HISTORY_ID}`,
});

const VELVET_ASSEMBLY: CompositeFileUploadItem = {
    ...makeUrlItem({ name: "velvet_assembly", extension: "velvet", targetHistoryId: HISTORY_ID }),
    uploadMode: "composite-file",
    slots: [
        { slotName: "Sequences", src: "url", displayName: "Short reads", optional: false, url: LINK },
        { slotName: "Roadmaps", src: "paste", displayName: "Velveth roadmaps", optional: false, content: "12 2 21 1" },
    ],
};

/** One upload in the upload panel's queue, headed for the current history. */
const meta = {
    title: "Panels/Upload/UploadFileRow",
    component: UploadFileRow,
    decorators: [withCurrentHistory(HISTORY)],
    // Replaces the fixture's createdAt (0, i.e. 1970) with a minute before the story renders, so the elapsed time reads as it would in the app.
    render: (args) => () => h(UploadFileRow, { ...args, file: { ...args.file, createdAt: Date.now() - 60_000 } }),
} satisfies Meta<typeof UploadFileRow>;

export default meta;
type Story = StoryObj<typeof meta>;

/** The source URL and its copy control are present; CSS reveals the control on hover. */
async function seeLink({ canvas, step }: StoryContext) {
    await step('See the link and its hover-only "Copy link" control', async () => {
        const link = canvas.getByText(LINK);
        await expect(link).toBeVisible();
        await expect(link).toHaveAttribute("title", LINK);
        const copy = copyControl(canvas);
        await expect(copy).toBeInTheDocument();
        await expect(copy).toHaveAttribute("type", "button");
        await expect(copy?.querySelector('svg[data-icon="copy"]')).toBeInTheDocument();
    });
}

/** The named button owns the copy icon and clipboard action. */
function copyControl(canvas: StoryContext["canvas"]) {
    return canvas.queryByTitle("Copy link");
}

/** A pasted link waits its turn; the row shows the link, with a copy icon on hover. */
export const LinkQueued: Story = {
    args: {
        file: withUploadState(
            makeUrlItem({
                name: "mutant_R1.fastq",
                url: LINK,
                targetHistoryId: HISTORY_ID,
            }),
        ),
    },
    play: seeLink,
};

/** A file from the user's computer, part way through; it has no link to show and can be cancelled. */
export const FileUploading: Story = {
    args: {
        file: withUploadState(
            makeLocalFileItem({
                name: "wildtype.fna",
                size: 4_700_000,
                fileData: new File([], "wildtype.fna"),
                targetHistoryId: HISTORY_ID,
            }),
            { status: "uploading", progress: 45 },
        ),
    },
    play: async ({ canvas, step }) => {
        await step("See the file, with no link and nothing to copy", async () => {
            await expect(canvas.getByText("wildtype.fna")).toBeVisible();
            await expect(canvas.queryByText(/https?:\/\//)).not.toBeInTheDocument();
            await expect(copyControl(canvas)).not.toBeInTheDocument();
        });
    },
};

/** A dataset made of several files; a click on the row lists them. */
export const ShowsCompositeParts: Story = {
    args: { file: withUploadState(VELVET_ASSEMBLY) },
    play: async ({ canvas, step, userEvent }) => {
        await step("See one row that counts its parts", async () => {
            await expect(canvas.getByRole("progressbar")).toHaveAccessibleName("Upload progress of velvet_assembly");
            await expect(canvas.getByText("2 slots")).toBeVisible();
            await expect(canvas.queryByText("Velveth roadmaps")).not.toBeInTheDocument();
        });
        await step("Click the row and see its parts", async () => {
            await userEvent.click(canvas.getByText("velvet_assembly"));
            await expect(canvas.getByText("Short reads")).toBeVisible();
            await expect(canvas.getByText("Velveth roadmaps")).toBeVisible();
        });
    },
};
