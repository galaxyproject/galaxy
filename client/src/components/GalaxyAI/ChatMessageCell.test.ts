import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import type { ActionSuggestion, AgentResponse } from "@/composables/agentActions";
import { ActionType } from "@/composables/agentActions";
import { sanitizeHtml } from "@/directives/sanitizeHtml";

import type { ChatMessage } from "./chatTypes";

import ChatMessageCell from "./ChatMessageCell.vue";

function makeUserMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
    return {
        id: "msg-1",
        role: "user",
        content: "What tools can analyze my data?",
        timestamp: new Date("2026-01-01T12:00:00Z"),
        feedback: null,
        ...overrides,
    };
}

function makeAssistantMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
    return {
        id: "msg-2",
        role: "assistant",
        content: "You can use the **Dataset Analyzer** tool.",
        timestamp: new Date("2026-01-01T12:00:00Z"),
        agentType: "auto",
        feedback: null,
        ...overrides,
    };
}

enableAutoUnmount(afterEach);

function makeAgentResponse(overrides: Partial<AgentResponse> = {}): AgentResponse {
    return {
        content: "test",
        agent_type: "auto",
        confidence: "high",
        suggestions: [],
        metadata: {},
        ...overrides,
    };
}

function mountCell(
    message: ChatMessage,
    options: { renderActionCard?: boolean; afterContent?: string; attachTo?: Element } = {},
) {
    return mount(ChatMessageCell, {
        attachTo: options.attachTo,
        props: {
            message,
            renderMarkdown: (text: string) => `<p>${text}</p>`,
            processingAction: false,
        },
        global: {
            stubs: {
                FontAwesomeIcon: true,
                ActionCard: !options.renderActionCard,
            },
        },
        slots: options.afterContent ? { "after-content": options.afterContent } : {},
    });
}

describe("ChatMessageCell", () => {
    describe("user messages", () => {
        it("renders user query with content", () => {
            const wrapper = mountCell(makeUserMessage());
            expect(wrapper.get(".exchange-entry").classes()).toContain("entry-query");
            expect(wrapper.get(".query-text").text()).toBe("What tools can analyze my data?");
        });

        it("does not render feedback buttons", () => {
            const wrapper = mountCell(makeUserMessage());
            expect(wrapper.find(".response-meta").exists()).toBe(false);
        });
    });

    describe("assistant messages", () => {
        it("renders response entry", () => {
            const wrapper = mountCell(makeAssistantMessage());
            expect(wrapper.get(".exchange-entry").classes()).toContain("entry-response");
        });

        it("renders markdown via renderMarkdown prop", () => {
            const wrapper = mountCell(makeAssistantMessage());
            expect(wrapper.get(".response-content").html()).toContain(
                "<p>You can use the **Dataset Analyzer** tool.</p>",
            );
        });

        it("shows agent label in metadata", () => {
            const wrapper = mountCell(makeAssistantMessage({ agentType: "error_analysis" }));
            const labels = wrapper.findAll(".meta-tag").map((tag) => tag.text());
            expect(labels.some((label) => label.includes("Error Analysis"))).toBe(true);
        });
    });

    describe("clarification messages", () => {
        function makeClarificationMessage(overrides: Partial<ChatMessage> = {}): ChatMessage {
            return makeAssistantMessage({
                agentType: "clarification",
                content: "Do you want a tool recommendation or a tutorial?",
                agentResponse: makeAgentResponse({
                    content: "Do you want a tool recommendation or a tutorial?",
                    agent_type: "clarification",
                    confidence: "medium",
                    metadata: { options: ["Tool recommendation", "Tutorial"] },
                }),
                ...overrides,
            });
        }

        it("renders the ClarificationCard, not the markdown content", () => {
            const wrapper = mountCell(makeClarificationMessage());
            expect(wrapper.find(".clarification-card").exists()).toBe(true);
            expect(wrapper.find(".response-content").exists()).toBe(false);
        });

        it("renders one quick-reply button per option", () => {
            const wrapper = mountCell(makeClarificationMessage());
            expect(wrapper.findAll(".clarification-options button")).toHaveLength(2);
        });

        it("bubbles select-clarification-option with the chosen option", async () => {
            const wrapper = mountCell(makeClarificationMessage());
            await wrapper.get(".clarification-options button").trigger("click");
            expect(wrapper.emitted("select-clarification-option")).toEqual([["Tool recommendation"]]);
        });

        it("renders the question even with no options", () => {
            const wrapper = mountCell(
                makeClarificationMessage({
                    agentResponse: makeAgentResponse({
                        content: "What would you like to do?",
                        agent_type: "clarification",
                        confidence: "medium",
                    }),
                }),
            );
            expect(wrapper.get(".clarification-question").text()).toBe(
                "Do you want a tool recommendation or a tutorial?",
            );
            expect(wrapper.findAll(".clarification-options button")).toHaveLength(0);
        });
    });

    describe("system messages", () => {
        it("renders system notice", () => {
            const wrapper = mountCell(makeAssistantMessage({ isSystemMessage: true, content: "Welcome" }));
            expect(wrapper.get(".system-notice").text()).toBe("Welcome");
        });

        it("does not render feedback for system messages", () => {
            const wrapper = mountCell(makeAssistantMessage({ isSystemMessage: true }));
            expect(wrapper.find(".response-meta").exists()).toBe(false);
        });
    });

    describe("feedback", () => {
        it("renders feedback buttons for normal assistant messages", () => {
            const wrapper = mountCell(makeAssistantMessage());
            const buttons = wrapper.findAll(".feedback-btn");
            expect(buttons).toHaveLength(2);
        });

        it.each([
            { button: "Helpful", feedback: "up" },
            { button: "Not helpful", feedback: "down" },
        ])("emits $feedback feedback when the $button button is clicked", async ({ button, feedback }) => {
            const wrapper = mountCell(makeAssistantMessage());

            await wrapper.get(`button[title="${button}"]`).trigger("click");

            expect(wrapper.emitted("feedback")).toEqual([["msg-2", feedback]]);
        });

        it("disables feedback buttons after feedback given", () => {
            const wrapper = mountCell(makeAssistantMessage({ feedback: "up" }));
            expect(wrapper.get<HTMLButtonElement>('button[title="Helpful"]').element.disabled).toBe(true);
            expect(wrapper.get<HTMLButtonElement>('button[title="Not helpful"]').element.disabled).toBe(true);
        });

        it("shows thanks text after feedback", () => {
            const wrapper = mountCell(makeAssistantMessage({ feedback: "up" }));
            expect(wrapper.get(".feedback-ack").text()).toBe("Thanks!");
        });

        it("hides meta for error messages", () => {
            const wrapper = mountCell(makeAssistantMessage({ content: "❌ Something failed" }));
            expect(wrapper.find(".response-meta").exists()).toBe(false);
        });
    });

    describe("response metadata", () => {
        it.each([
            { name: "model name", metadata: { model: "openai/gpt-4" }, expected: "gpt-4" },
            { name: "token count", metadata: { total_tokens: 150 }, expected: "150 tok" },
        ])("shows the $name from the agent response", ({ metadata, expected }) => {
            const wrapper = mountCell(makeAssistantMessage({ agentResponse: makeAgentResponse({ metadata }) }));

            const metadataText = wrapper
                .findAll(".meta-tag")
                .map((tag) => tag.text())
                .join(" ");
            expect(metadataText).toContain(expected);
        });
    });

    describe("references", () => {
        const TUTORIAL = {
            title: "Reference-based RNA-Seq",
            url: "https://training.galaxyproject.org/training-material/topics/transcriptomics/tutorials/ref-based/tutorial.html",
            source_type: "gtn_tutorial",
        };

        it("lists the response's verified sources, not URLs from the message text", async () => {
            const wrapper = mountCell(
                makeAssistantMessage({
                    content: "Try [this](https://example.org/made-up) first.",
                    agentResponse: makeAgentResponse({
                        sources: [TUTORIAL],
                        metadata: { docs_url: "https://example.org/metadata-link" },
                    }),
                }),
            );
            expect(wrapper.get(".links-count").text()).toBe("1");

            await wrapper.get(".links-toggle").trigger("click");

            expect(wrapper.findAll(".reference-link")).toHaveLength(1);
            const link = wrapper.get(".reference-link");
            expect(link.attributes("href")).toBe(TUTORIAL.url);
            expect(link.text()).toContain("Reference-based RNA-Seq");
        });

        it("drops sources whose URL isn't http(s)", async () => {
            const forged = { title: "Forged", url: "javascript:alert(1)", source_type: "gtn_tutorial" };
            const wrapper = mountCell(
                makeAssistantMessage({ agentResponse: makeAgentResponse({ sources: [TUTORIAL, forged] }) }),
            );
            expect(wrapper.get(".links-count").text()).toBe("1");

            await wrapper.get(".links-toggle").trigger("click");

            const hrefs = wrapper.findAll(".reference-link").map((link) => link.attributes("href"));
            expect(hrefs).toEqual([TUTORIAL.url]);
        });

        it("hides the references button when there are no sources", () => {
            const wrapper = mountCell(makeAssistantMessage({ content: "See https://example.org/page." }));
            expect(wrapper.find(".reference-links").exists()).toBe(false);
        });

        describe("popover", () => {
            async function mountWithOpenPopover() {
                const message = makeAssistantMessage({ agentResponse: makeAgentResponse({ sources: [TUTORIAL] }) });
                const wrapper = mountCell(message, { attachTo: document.body });
                await wrapper.get(".links-toggle").trigger("click");
                expect(wrapper.find(".links-popover").exists()).toBe(true);
                return wrapper;
            }

            /** onClickOutside ignores clicks in the task that opened the popover, and handles one click per task */
            function nextTask() {
                return new Promise((resolve) => setTimeout(resolve));
            }

            async function click(element: Element) {
                element.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
                element.dispatchEvent(new MouseEvent("click", { bubbles: true }));
                await nextTick();
            }

            it("closes on Escape and returns the focus to the button", async () => {
                const wrapper = await mountWithOpenPopover();
                const link = wrapper.get<HTMLAnchorElement>(".reference-link");
                link.element.focus();

                await link.trigger("keydown", { key: "Escape" });

                expect(wrapper.find(".links-popover").exists()).toBe(false);
                // focus would otherwise fall to <body> with the link gone
                expect(document.activeElement).toBe(wrapper.get(".links-toggle").element);
            });

            it("closes on a click outside, but not on one inside", async () => {
                const wrapper = await mountWithOpenPopover();
                await nextTask();

                await click(wrapper.get(".links-popover").element);
                expect(wrapper.find(".links-popover").exists()).toBe(true);
                await nextTask();

                await click(document.body);
                expect(wrapper.find(".links-popover").exists()).toBe(false);
            });
        });
    });

    describe("action suggestions", () => {
        it("renders ActionCard when suggestions present", () => {
            const suggestions: ActionSuggestion[] = [
                {
                    action_type: ActionType.TOOL_RUN,
                    description: "Run the tool",
                    parameters: {},
                    confidence: "high",
                    priority: 1,
                },
            ];
            const wrapper = mountCell(makeAssistantMessage({ suggestions }));
            expect(wrapper.find("action-card-stub").exists()).toBe(true);
        });

        it("does not render ActionCard when no suggestions", () => {
            const wrapper = mountCell(makeAssistantMessage());
            expect(wrapper.find("action-card-stub").exists()).toBe(false);
            expect(wrapper.find(".action-card").exists()).toBe(false);
        });

        it("emits handle-action with action and resolved agentResponse", async () => {
            const action: ActionSuggestion = {
                action_type: ActionType.TOOL_RUN,
                description: "Run tool",
                parameters: { tool_id: "filter1" },
                confidence: "high",
                priority: 1,
            };
            const agentResponse = makeAgentResponse();
            const message = makeAssistantMessage({
                suggestions: [action],
                agentResponse,
            });
            // Keep the real ActionCard to exercise its button and the parent's event forwarding.
            const wrapper = mountCell(message, { renderActionCard: true });

            await wrapper.get(".g-button").trigger("click");

            expect(wrapper.emitted("handle-action")).toEqual([[action, agentResponse]]);
        });
    });

    describe("slots", () => {
        it("renders after-content slot", () => {
            const wrapper = mountCell(makeAssistantMessage(), {
                afterContent: "<div class='custom-slot'>Extra content</div>",
            });

            expect(wrapper.find(".custom-slot").exists()).toBe(true);
            expect(wrapper.get(".custom-slot").text()).toBe("Extra content");
        });
    });

    it("renders assistant markdown through v-sanitize-html with the links profile", () => {
        vi.mocked(sanitizeHtml).mockClear();
        mountCell(makeAssistantMessage({ content: "See <b>this</b>" }));
        expect(sanitizeHtml).toHaveBeenCalledWith("<p>See <b>this</b></p>", "links");
    });
});
