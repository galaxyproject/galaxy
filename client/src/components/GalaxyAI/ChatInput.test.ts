import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { composeStories } from "@storybook/vue3-vite";
import { emittedArg } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { disposePinia, getActivePinia } from "pinia";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";

import * as ChatInputStories from "./ChatInput.stories";

import GButton from "../BaseComponents/GButton.vue";
import ChatInput from "./ChatInput.vue";

vi.mock("@/stores/historyStore", () => ({
    useHistoryStore: () => ({ currentHistoryId: null, currentHistory: null }),
}));
vi.mock("@/stores/historyItemsStore", () => ({
    useHistoryItemsStore: () => ({ getHistoryItems: () => [] }),
}));

const stories = composeStories(ChatInputStories);
const mountStory = useStoryMount();

function mountInput(
    props: Partial<InstanceType<typeof ChatInput>["$props"]> = {},
    stubs: Record<string, boolean> = {
        LoadingSpan: true,
        MentionDropdown: true,
    },
    live = false,
) {
    const scenario = props.busy
        ? stories.WaitingForAnswer
        : props.disabled
          ? stories.ConversationUnavailable
          : props.modelValue?.includes("\n")
            ? stories.MultilineQuestion
            : props.modelValue?.trim()
              ? stories.QuestionDraft
              : stories.EmptyQuestion;
    if (!live) {
        const wrapper = mountStory(scenario, { props, stubs }).getComponent(ChatInput);
        const pinia = getActivePinia();
        onTestFinished(() => pinia && disposePinia(pinia));
        return wrapper;
    }
    return mount(ChatInput, {
        props: {
            modelValue: "",
            busy: false,
            ...scenario.args,
            ...props,
        },
        global: { stubs },
    });
}

enableAutoUnmount(afterEach);
afterEach(async () => {
    // Let the real mention dropdown finish positioning before its owned wrapper is unmounted.
    await flushPromises();
});

describe("ChatInput", () => {
    it("resumes sending the draft when the busy state clears", async () => {
        const wrapper = mountInput({ modelValue: "Explain this workflow", busy: true }, undefined, true);
        const button = wrapper.get("button");
        await button.trigger("click");
        expect(wrapper.emitted("submit")).toBeUndefined();

        await wrapper.setProps({ busy: false });
        await button.trigger("click");
        expect(wrapper.emitted("submit")).toHaveLength(1);
    });

    it.each([
        { modelValue: "" },
        { modelValue: "hello" },
        { modelValue: "hello", busy: true },
        { modelValue: "hello", disabled: true },
    ])("names the send action in state %j", (props) => {
        const wrapper = mountInput(props);
        expect(wrapper.get("button").element).toHaveAccessibleName("Send message");
    });

    describe("rendering", () => {
        it("has accessible label", () => {
            const wrapper = mountInput();
            expect(wrapper.find("label[for='chat-input']").exists()).toBe(true);
            expect(wrapper.get("textarea").attributes("id")).toBe("chat-input");
            expect(wrapper.get("label[for='chat-input']").text()).toBe("Chat message");
        });
    });

    describe("events", () => {
        it("emits update:modelValue on textarea input", async () => {
            const wrapper = mountInput();
            const textarea = wrapper.get<HTMLTextAreaElement>("textarea");
            expect(textarea.element.value).toBe("");
            await textarea.setValue("hello");
            expect(wrapper.emitted("update:modelValue")).toBeTruthy();
            expect(emittedArg(wrapper, "update:modelValue", -1)).toBe("hello");
            expect(wrapper.emitted("update:modelValue")).toHaveLength(1);
        });

        it("emits submit on send button click", async () => {
            const wrapper = mountInput({ modelValue: "hello" });
            expect(wrapper.get<HTMLTextAreaElement>("textarea").element.value).toBe("hello");
            expect(wrapper.getComponent(GButton).props("disabled")).toBe(false);
            await wrapper.getComponent(GButton).trigger("click");
            expect(wrapper.emitted("submit")).toBeTruthy();
            expect(wrapper.emitted("submit")).toHaveLength(1);
        });

        it("emits submit on Enter key (without Shift)", async () => {
            const wrapper = mountInput({ modelValue: "hello" });
            expect(wrapper.get<HTMLTextAreaElement>("textarea").element.value).toBe("hello");
            expect(wrapper.getComponent(GButton).props("disabled")).toBe(false);
            await wrapper.get<HTMLTextAreaElement>("textarea").trigger("keydown", { key: "Enter" });
            expect(wrapper.emitted("submit")).toBeTruthy();
            expect(wrapper.emitted("submit")).toHaveLength(1);
        });

        it("does not emit submit on Shift+Enter", async () => {
            const wrapper = mountInput({ modelValue: "hello" });
            expect(wrapper.get<HTMLTextAreaElement>("textarea").element.value).toBe("hello");
            expect(wrapper.getComponent(GButton).props("disabled")).toBe(false);
            await wrapper.get<HTMLTextAreaElement>("textarea").trigger("keydown", { key: "Enter", shiftKey: true });
            expect(wrapper.emitted("submit")).toBeFalsy();
        });

        it("emits submit on Enter when the mention dropdown has no matches", async () => {
            const value = "@dataset:nope";
            const wrapper = mountInput({ modelValue: value }, { FontAwesomeIcon: true, LoadingSpan: true });
            const textarea = wrapper.get<HTMLTextAreaElement>("textarea");
            const el = textarea.element;
            expect(el.value).toBe(value);
            el.selectionStart = value.length;
            el.selectionEnd = value.length;

            await textarea.trigger("input");
            await textarea.trigger("keydown", { key: "Enter" });

            expect(wrapper.emitted("submit")).toBeTruthy();
            expect(wrapper.emitted("submit")).toHaveLength(1);
        });

        it("closes an empty mention dropdown on Escape", async () => {
            const value = "@dataset:nope";
            const wrapper = mountInput({ modelValue: value }, { FontAwesomeIcon: true, LoadingSpan: true });
            const textarea = wrapper.get<HTMLTextAreaElement>("textarea");
            const el = textarea.element;
            expect(el.value).toBe(value);
            el.selectionStart = value.length;
            el.selectionEnd = value.length;

            await textarea.trigger("input");
            expect(wrapper.get(".mention-dropdown").attributes("style") ?? "").not.toContain("display: none");

            await textarea.trigger("keydown", { key: "Escape" });

            expect(wrapper.get(".mention-dropdown").attributes("style") ?? "").toContain("display: none");
        });
    });

    describe("auto-resize", () => {
        function mockScrollHeight(el: HTMLTextAreaElement, value: number) {
            Object.defineProperty(el, "scrollHeight", { configurable: true, value });
        }

        it("does not set height on mount when value is empty", () => {
            const wrapper = mountInput({ modelValue: "" });
            const el = wrapper.get<HTMLTextAreaElement>("textarea").element;
            expect(el.style.height).toBe("");
        });

        it("sizes the textarea to its content on mount when value is non-empty", () => {
            // onMounted resizes synchronously, so mock scrollHeight on the
            // prototype before mounting and restore it afterwards.
            const proto = window.HTMLTextAreaElement.prototype;
            const original = Object.getOwnPropertyDescriptor(proto, "scrollHeight");
            onTestFinished(() => {
                if (original) {
                    Object.defineProperty(proto, "scrollHeight", original);
                } else {
                    Reflect.deleteProperty(proto, "scrollHeight");
                }
            });
            Object.defineProperty(proto, "scrollHeight", { configurable: true, get: () => 96 });
            const wrapper = mountInput({ modelValue: "line one\nline two\nline three" });
            const el = wrapper.get<HTMLTextAreaElement>("textarea").element;
            expect(el.style.height).toBe("96px");
        });

        it("grows when the value changes (typing / mention insert)", async () => {
            const wrapper = mountInput({ modelValue: "short" }, undefined, true);
            const el = wrapper.get<HTMLTextAreaElement>("textarea").element;

            mockScrollHeight(el, 120);
            await wrapper.setProps({ modelValue: "much\nlonger\ncontent\nhere" });
            await wrapper.vm.$nextTick();

            expect(el.style.height).toBe("120px");
        });

        it("resets height to '' when value is cleared (e.g. after submit)", async () => {
            const wrapper = mountInput({ modelValue: "a\nb\nc\nd\ne" }, undefined, true);
            const el = wrapper.get<HTMLTextAreaElement>("textarea").element;

            mockScrollHeight(el, 140);
            await wrapper.setProps({ modelValue: "a\nb\nc\nd\ne\nf" });
            await wrapper.vm.$nextTick();
            expect(el.style.height).toBe("140px");

            await wrapper.setProps({ modelValue: "" });
            await wrapper.vm.$nextTick();
            expect(el.style.height).toBe("");
        });
    });

    describe("busy state UI", () => {
        it("shows spinner icon when busy", () => {
            const wrapper = mountInput({ busy: true });
            const buttonIcon = wrapper.getComponent(GButton).getComponent(FontAwesomeIcon);
            expect(buttonIcon.classes()).toContain("fa-spinner");
            expect(buttonIcon.classes()).toContain("fa-spin");
            expect(buttonIcon.classes()).not.toContain("fa-paper-plane");
        });

        it("shows send icon when not busy", () => {
            const wrapper = mountInput({ busy: false });
            const buttonIcon = wrapper.getComponent(GButton).getComponent(FontAwesomeIcon);
            expect(buttonIcon.classes()).toContain("fa-paper-plane");
            expect(buttonIcon.classes()).not.toContain("fa-spinner");
            expect(buttonIcon.classes()).not.toContain("fa-spin");
        });
    });
});
