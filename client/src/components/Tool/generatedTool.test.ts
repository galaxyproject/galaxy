import { describe, expect, it } from "vitest";

import { readGeneratedTool } from "./generatedTool";

const PROBLEMS = "The model produced a tool definition, but it has problems:\n\n- Container 'busybox' is not allowed";

describe("readGeneratedTool", () => {
    it("loads a generated tool and shows no message", () => {
        const response = { content: "I've created a custom Galaxy tool", metadata: { tool_yaml: "id: good\n" } };
        expect(readGeneratedTool(response)).toEqual({ yaml: "id: good\n" });
    });

    it("loads a generated tool next to what to check in it", () => {
        const note = "shell_command runs 'run.py' but no configfile creates it.";
        const generated = readGeneratedTool({
            content: "unused",
            metadata: { tool_yaml: "id: good\n", notes: [note] },
        });
        expect(generated.yaml).toBe("id: good\n");
        expect(generated.errorMessage).toBeUndefined();
        expect(generated.note).toContain(`- ${note}`);
    });

    it("loads a tool that failed the checks next to what is wrong with it", () => {
        const metadata = {
            error: "validation_failed",
            rejected_tool_yaml: "container: busybox\n",
            validation_errors: ["Container 'busybox' is not allowed", "Unterminated expression in shell_command"],
        };
        // The reply's text repeats the tool for a chat; the editor has it loaded already.
        const content = `${PROBLEMS}\n\nThis is the tool as the model wrote it:\n\n\`\`\`yaml\ncontainer: busybox\n\`\`\``;
        const generated = readGeneratedTool({ content, metadata });
        expect(generated.yaml).toBe("container: busybox\n");
        expect(generated.errorMessage).toContain("- Container 'busybox' is not allowed");
        expect(generated.errorMessage).toContain("- Unterminated expression in shell_command");
        expect(generated.errorMessage).not.toContain("container: busybox");
    });

    it.each([{}, { validation_errors: [] }])(
        "shows the reply as it is when a tool comes back without a list of problems (%o)",
        (problems) => {
            const metadata = { error: "validation_failed", rejected_tool_yaml: "container: busybox\n", ...problems };
            expect(readGeneratedTool({ content: PROBLEMS, metadata })).toEqual({
                yaml: "container: busybox\n",
                errorMessage: PROBLEMS,
            });
        },
    );

    it("shows the problems alone when no tool came back", () => {
        const metadata = { error: "validation_failed" };
        expect(readGeneratedTool({ content: PROBLEMS, metadata })).toEqual({ yaml: undefined, errorMessage: PROBLEMS });
    });

    it("explains a model that cannot generate tools and loads nothing", () => {
        const generated = readGeneratedTool({ content: "unused", metadata: { error: "model_capability" } });
        expect(generated.yaml).toBeUndefined();
        expect(generated.errorMessage).toContain("doesn't support tool generation");
    });

    it("falls back to a generic message for an empty response", () => {
        expect(readGeneratedTool(undefined).errorMessage).toBe("Failed to generate tool definition");
        expect(readGeneratedTool({ content: "" }).errorMessage).toBe("Failed to generate tool definition");
    });
});
