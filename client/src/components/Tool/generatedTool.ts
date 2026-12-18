import type { components } from "@/api";

type AgentResponse = components["schemas"]["AgentResponse"];

interface GenerationMetadata {
    tool_yaml?: string;
    rejected_tool_yaml?: string;
    error?: string;
}

/** What a generate request leaves the editor with: a tool to load, a message to show, or both. */
export interface GeneratedTool {
    yaml?: string;
    errorMessage?: string;
}

export function readGeneratedTool(response?: Pick<AgentResponse, "content" | "metadata">): GeneratedTool {
    const metadata = (response?.metadata ?? {}) as GenerationMetadata;
    if (metadata.tool_yaml) {
        return { yaml: metadata.tool_yaml };
    }
    if (metadata.error === "model_capability") {
        return {
            errorMessage:
                "The configured AI model doesn't support tool generation. Please contact your administrator to configure a compatible model.",
        };
    }
    // A tool that failed the checks still comes back, so what the message lists can be fixed in the editor.
    return {
        yaml: metadata.rejected_tool_yaml || undefined,
        errorMessage: response?.content || "Failed to generate tool definition",
    };
}
