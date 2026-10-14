import type { Meta, StoryContext, StoryObj } from "@storybook/vue3-vite";
import { withModel } from "@tests/test-data/withModel";
import { expect } from "storybook/test";
import { h } from "vue";

import FormUpload from "./FormUpload.vue";

export const FormUploadWithModel = withModel(FormUpload, "FormUploadWithModel");
type Args = Omit<InstanceType<typeof FormUpload>["$props"], "modelValue"> & {
    modelValue: string | null;
    /** The field's label, which `FormElement` shows above it and connects by `id` */
    title: string;
};

const meta = {
    title: "Form/Elements/FormUpload",
    component: FormUpload,
    excludeStories: ["FormUploadWithModel"],
    render:
        ({ title, ...args }) =>
        () => [h("label", { for: args.id }, title), h(FormUploadWithModel, args)],
    args: { id: "sample_sheet", title: "Sample sheet", modelValue: null },
} satisfies Meta<Args>;

export default meta;
type Story = StoryObj<Args>;

const CSV_CONTENTS = "sample,condition,replicate\nsample_01,treated,1\nsample_02,control,1";
const SPACED_CSV = "H1, H2, H3\nv1, v2, v3";

async function readCsvPreview({ canvas }: StoryContext, contents: string) {
    const preview = canvas.getByRole("textbox", { name: "File contents" });
    await expect(preview).toBeVisible();
    await expect(preview).toHaveValue(contents);
    await expect(preview).toBeDisabled();
}

/** A tool form with an empty file-content parameter. */
export const NoFileChosen: Story = {
    play: async ({ canvas, step }) => {
        await step("Read the empty file picker without a visible content preview", async () => {
            await expect(canvas.getByLabelText("Sample sheet")).toHaveAttribute("type", "file");
            await expect(canvas.getByText("No file chosen", { exact: true })).toBeVisible();
            await expect(canvas.queryByRole("textbox")).not.toBeInTheDocument();
        });
    },
};

/** Existing CSV parameter contents are previewed read-only beside the file picker. */
export const CsvContents: Story = {
    args: { modelValue: CSV_CONTENTS },
    play: async (context) => {
        await context.step("Read the complete existing CSV contents in a disabled preview", async () => {
            await readCsvPreview(context, CSV_CONTENTS);
        });
    },
};

/** Spaces after delimiters and the row boundary remain exactly as supplied. */
export const SpacedCsvPreview: Story = {
    args: { modelValue: SPACED_CSV },
    play: async (context) => {
        await context.step("Read spaced CSV contents verbatim in a disabled preview", async () => {
            await readCsvPreview(context, SPACED_CSV);
        });
    },
};
