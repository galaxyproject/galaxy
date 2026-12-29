import type { components } from "@/api";

type AgentResponse = components["schemas"]["AgentResponse"];

interface GenerationMetadata {
    tool_yaml?: string;
    rejected_tool_yaml?: string;
    validation_errors?: string[];
    notes?: string[];
    error?: string;
}

/** What a generate request leaves the editor with: a tool to load, a message to show, or both. */
export interface GeneratedTool {
    yaml?: string;
    errorMessage?: string;
    /** Something to look at in a tool that can be saved as it is. */
    note?: string;
}

export function readGeneratedTool(response?: Pick<AgentResponse, "content" | "metadata">): GeneratedTool {
    const metadata = (response?.metadata ?? {}) as GenerationMetadata;
    if (metadata.tool_yaml) {
        const notes = metadata.notes ?? [];
        return { yaml: metadata.tool_yaml, note: notes.length ? notesMessage(notes) : undefined };
    }
    if (metadata.error === "model_capability") {
        return {
            errorMessage:
                "The configured AI model doesn't support tool generation. Please contact your administrator to configure a compatible model.",
        };
    }
    const content = response?.content || "Failed to generate tool definition";
    if (metadata.rejected_tool_yaml) {
        // A tool that failed the checks still comes back, so what the message lists can be fixed in the editor.
        // The reply's text repeats the tool for a chat to show, so the message here is built from the problems.
        const problems = metadata.validation_errors ?? [];
        return {
            yaml: metadata.rejected_tool_yaml,
            errorMessage: problems.length ? problemsMessage(problems) : content,
        };
    }
    return { errorMessage: content };
}

function listed(items: string[]): string {
    return items.map((item) => `- ${item}`).join("\n");
}

function problemsMessage(problems: string[]): string {
    return `The generated tool has problems that need to be fixed before it can be saved:\n\n${listed(problems)}`;
}

function notesMessage(notes: string[]): string {
    return `Before you run this tool, check:\n\n${listed(notes)}`;
}
