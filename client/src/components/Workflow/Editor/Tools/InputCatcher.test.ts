import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";

import { type InputCatcherEvent, useWorkflowEditorToolbarStore } from "@/stores/workflowEditorToolbarStore";

import InputCatcher from "./InputCatcher.vue";

const WORKFLOW_ID = "input-catcher-test";

enableAutoUnmount(afterEach);

describe("InputCatcher", () => {
    let wrapper: ReturnType<typeof mount>;
    let toolbarStore: ReturnType<typeof useWorkflowEditorToolbarStore>;
    let received: InputCatcherEvent["type"][];

    beforeEach(async () => {
        const pinia = createPinia();
        setActivePinia(pinia);
        toolbarStore = useWorkflowEditorToolbarStore(WORKFLOW_ID);
        received = [];
        toolbarStore.onInputCatcherEvent((event) => received.push(event.type));
        wrapper = mount(InputCatcher as object, {
            props: { transform: { x: 0, y: 0, k: 1 } },
            global: { ...withPlugins(getLocalVue(), pinia), provide: { workflowId: WORKFLOW_ID } },
            attachTo: document.body,
        });
        toolbarStore.currentTool = "box_select";
        await nextTick();
    });

    it("covers the canvas only while a tool receives input", async () => {
        expect(wrapper.find(".input-catcher").exists()).toBe(true);
        toolbarStore.inputCatcherTemporarilyDisabled = true;
        await nextTick();
        expect(wrapper.find(".input-catcher").exists()).toBe(false);
        toolbarStore.inputCatcherTemporarilyDisabled = false;
        toolbarStore.currentTool = "pointer";
        await nextTick();
        expect(wrapper.find(".input-catcher").exists()).toBe(false);
    });

    it.each([
        ["pointerup", "pointerup"],
        ["pointercancel", "interrupt"],
    ])("ends a drag once on %s, on and outside of the canvas", async (type, expected) => {
        const catcher = wrapper.get(".input-catcher").element;
        for (const target of [catcher, document.body]) {
            received = [];
            target.dispatchEvent(new PointerEvent(type, { bubbles: true }));
            expect(received).toEqual([]);

            catcher.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
            target.dispatchEvent(new PointerEvent(type, { bubbles: true }));
            expect(received).toEqual(["pointerdown", expected]);
            expect(toolbarStore.inputCatcherPressed).toBe(false);
        }
    });
});
