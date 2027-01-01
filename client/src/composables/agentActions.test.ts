import { createTestingPinia } from "@pinia/testing";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import { type ActionSuggestion, ActionType, type AgentResponse, useAgentActions } from "./agentActions";

const toast = { error: vi.fn(), success: vi.fn(), info: vi.fn() };
const push = vi.fn();

vi.mock("vue-router", () => ({ useRouter: () => ({ push }) }));
vi.mock("@/composables/toast", () => ({ useToast: () => toast }));
vi.mock("@/composables/config", () => ({ useConfig: () => ({ config: { value: {} } }) }));

const { server, http } = useServerMock();

const SAVE_TOOL: ActionSuggestion = {
    action_type: ActionType.SAVE_TOOL,
    description: "Save this tool",
    parameters: {},
    confidence: "high",
    priority: 1,
};

function responseWith(toolYaml: string): AgentResponse {
    return {
        content: "",
        agent_type: "custom_tool",
        confidence: "high",
        suggestions: [],
        metadata: { tool_yaml: toolYaml },
    };
}

describe("useAgentActions", () => {
    beforeEach(() => {
        vi.clearAllMocks();
        setActivePinia(createTestingPinia({ createSpy: vi.fn }));
    });

    it("shows the server's reason when a tool can't be saved", async () => {
        const reason = "Container 'ubuntu:latest' is not allowed for user defined tools.";
        server.use(
            http.post("/api/unprivileged_tools", ({ response }) => {
                return response("4XX").json({ err_msg: reason, err_code: 400008 }, { status: 400 });
            }),
        );

        await useAgentActions().handleAction(SAVE_TOOL, responseWith("class: GalaxyUserTool\nid: echo\n"));

        expect(toast.error).toHaveBeenCalledWith(`Failed to save tool: ${reason}`);
        expect(push).not.toHaveBeenCalled();
    });
});
