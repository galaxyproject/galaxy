import loader from "@monaco-editor/loader";
import type { Decorator, Meta, StoryContext, StoryObj } from "@storybook/vue3-vite";
import * as monaco from "monaco-editor/esm/vs/editor/editor.main.js";
import EditorWorker from "monaco-editor/esm/vs/editor/editor.worker?worker";
import { expect, waitFor } from "storybook/test";
import { h, onUnmounted } from "vue";

import { NEW_TOOL_YAML } from "./customToolEditorDefaults";

import ToolSourceDisplay from "./ToolSourceDisplay.vue";

/**
 * As CustomToolEditor does, use the installed Monaco engine and a local Vite worker instead of its
 * CDN loader. The engine takes seconds to load, so it comes with this file, not during a play.
 */
const withLocalMonaco: Decorator = (story) => ({
    setup() {
        const previousEnvironment = self.MonacoEnvironment;
        self.MonacoEnvironment = { getWorker: () => new EditorWorker() };
        onUnmounted(() => {
            self.MonacoEnvironment = previousEnvironment;
        });
        loader.config({ monaco });
        return () => h("div", { style: { display: "flex", height: "360px" } }, [h(story())]);
    },
});

const meta = {
    title: "Tool/ToolSourceDisplay",
    component: ToolSourceDisplay,
    decorators: [withLocalMonaco],
    args: {
        language: "xml",
        code: `<tool id="cat1" name="Concatenate datasets" version="1.0.0">
    <command>cat '$input1' > '$out_file1'</command>
    <inputs>
        <param name="input1" type="data" label="Input dataset" />
    </inputs>
    <outputs>
        <data name="out_file1" format_source="input1" />
    </outputs>
</tool>`,
    },
} satisfies Meta<typeof ToolSourceDisplay>;

export default meta;
type Story = StoryObj<typeof meta>;

/** Monaco renders indentation with nonbreaking layout spaces; compare source characters independently of that layout. */
function sourceCharacters(text: string) {
    return text.replace(/\s/g, "");
}

async function readXmlSource({ canvas, step }: StoryContext) {
    await step("Read the XML tool definition", async () => {
        const code = await canvas.findByRole("code", {}, { timeout: 5000 });
        await expect(code).toBeVisible();
        await waitFor(() =>
            expect(sourceCharacters(code.textContent ?? "")).toContain(sourceCharacters(meta.args.code)),
        );
    });
}

/** A traditional XML wrapper, shown read-only from the tool information dialog. */
export const XmlToolSource: Story = { play: readXmlSource };

/** A user-defined tool's YAML definition, shown with YAML syntax highlighting. */
export const YamlToolSource: Story = {
    args: { code: NEW_TOOL_YAML, language: "yaml" },
    play: async ({ canvas, step }) => {
        await step("Read the YAML tool definition", async () => {
            const code = await canvas.findByRole("code", {}, { timeout: 5000 });
            await expect(code).toBeVisible();
            await waitFor(() => {
                expect(sourceCharacters(code.textContent ?? "")).toContain(
                    sourceCharacters(NEW_TOOL_YAML.split("\n").slice(0, 8).join("\n")),
                );
                expect(sourceCharacters(code.textContent ?? "")).toContain("shell_command:");
            });
        });
    },
};
