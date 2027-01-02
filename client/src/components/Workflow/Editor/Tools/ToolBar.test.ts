import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it } from "vitest";
import { nextTick } from "vue";

import { EDITOR_TOOLS, useWorkflowEditorToolbarStore } from "@/stores/workflowEditorToolbarStore";

import ToolBar from "./ToolBar.vue";

const WORKFLOW_ID = "toolbar-test-workflow";

enableAutoUnmount(afterEach);

function mountToolBar() {
    const pinia = createPinia();
    setActivePinia(pinia);
    const toolbarStore = useWorkflowEditorToolbarStore(WORKFLOW_ID);
    toolbarStore.toolbarVisible = true;
    const wrapper = mount(ToolBar as object, {
        global: { ...withPlugins(getLocalVue(), pinia), provide: { workflowId: WORKFLOW_ID } },
    });
    return { wrapper, toolbarStore };
}

function rangeInput(wrapper: ReturnType<typeof mountToolBar>["wrapper"], option: string) {
    const input = wrapper.get(`[data-option='${option}']`);
    expect(input.element.tagName).toBe("INPUT");
    expect(input.classes()).toContain("g-form-input");
    expect(input.attributes("type")).toBe("range");
    return input;
}

describe("ToolBar", () => {
    it("sets the snapping distance from its range", async () => {
        const { wrapper, toolbarStore } = mountToolBar();
        toolbarStore.snapActive = false;
        await wrapper.vm.$nextTick();
        expect(wrapper.find("[data-option='snapping-distance']").exists()).toBe(false);
        toolbarStore.snapActive = true;
        await wrapper.vm.$nextTick();
        const input = rangeInput(wrapper, "snapping-distance");
        expect((input.element as HTMLInputElement).value).toBe("1");
        await input.setValue("3");
        expect(toolbarStore.snapDistance).toBe(50);
        expect(wrapper.text()).toContain("50 pixels");
    });

    it("sets the text comment size from its range", async () => {
        const { wrapper, toolbarStore } = mountToolBar();
        toolbarStore.currentTool = "text_comment";
        await wrapper.vm.$nextTick();
        const input = rangeInput(wrapper, "font-size");
        expect((input.element as HTMLInputElement).value).toBe("2");
        await input.setValue("4");
        expect(toolbarStore.commentOptions.textSize).toBe(4);
    });

    it("sets the freehand size and smoothing as numbers", async () => {
        const { wrapper, toolbarStore } = mountToolBar();
        toolbarStore.currentTool = "freehand_pen";
        await wrapper.vm.$nextTick();

        const thickness = rangeInput(wrapper, "line-thickness");
        expect((thickness.element as HTMLInputElement).value).toBe("5");
        await thickness.setValue("12");
        expect(toolbarStore.commentOptions.lineThickness).toBe(12);
        expect(wrapper.text()).toContain("12 pixels");

        const smoothing = rangeInput(wrapper, "smoothing");
        expect((smoothing.element as HTMLInputElement).value).toBe("2");
        await smoothing.setValue("7");
        expect(toolbarStore.commentOptions.smoothing).toBe(7);
    });

    it("has a button for every editor tool", async () => {
        const { wrapper, toolbarStore } = mountToolBar();
        for (const tool of EDITOR_TOOLS) {
            await wrapper.get(`[data-tool='${tool}']`).trigger("click");
            expect(toolbarStore.currentTool).toBe(tool);
        }
    });

    it("switches tools and toggles snapping from the buttons", async () => {
        const { wrapper, toolbarStore } = mountToolBar();
        const frame = wrapper.get("[data-tool='frame_comment']");
        expect(frame.attributes("data-title")).toBe("Frame comment (Ctrl + 5)");
        await frame.trigger("click");
        expect(toolbarStore.currentTool).toBe("frame_comment");
        expect(frame.attributes("aria-pressed")).toBe("true");

        toolbarStore.snapActive = false;
        await wrapper.vm.$nextTick();
        const snap = wrapper.get("[data-tool='toggle_snap']");
        expect(snap.attributes("data-title")).toBe("Activate snapping (Ctrl + 2)");
        await snap.trigger("click");
        expect(toolbarStore.snapActive).toBe(true);
        expect(snap.attributes("data-title")).toBe("Deactivate snapping (Ctrl + 2)");
    });

    it.each([
        ["pointer", ["snapping-distance"]],
        ["text_comment", ["snapping-distance", "toggle-bold", "toggle-italic", "color", "font-size"]],
        ["markdown_comment", ["snapping-distance", "color"]],
        ["frame_comment", ["snapping-distance", "color"]],
        ["freehand_pen", ["color", "line-thickness", "smoothing", "remove-freehand"]],
        ["freehand_eraser", ["remove-freehand"]],
        ["box_select", ["select-mode-add", "select-mode-remove"]],
    ] as const)("shows the options of %s", async (tool, options) => {
        const { wrapper, toolbarStore } = mountToolBar();
        toolbarStore.snapActive = true;
        toolbarStore.currentTool = tool;
        await wrapper.vm.$nextTick();
        const shown = wrapper
            .findAll("[data-option], .color-selector")
            .map((option) => option.attributes("data-option") ?? "color");
        expect(shown).toEqual(options);
    });
});

describe("ToolBar shortcuts", () => {
    async function pressShortcut(digit: string) {
        for (const type of ["keydown", "keyup"]) {
            for (const key of ["Control", digit]) {
                window.dispatchEvent(new KeyboardEvent(type, { key }));
                await nextTick();
            }
        }
    }

    function focusElement(html: string) {
        document.body.innerHTML = html;
        const element = document.body.firstElementChild as HTMLElement;
        element.focus();
        expect(document.activeElement).toBe(element);
    }

    afterEach(() => {
        document.body.innerHTML = "";
    });

    it.each([
        ["3", "text_comment"],
        ["4", "markdown_comment"],
        ["5", "frame_comment"],
        ["6", "freehand_pen"],
        ["7", "freehand_eraser"],
        ["8", "box_select"],
    ])("Ctrl + %s activates %s and Ctrl + 1 the pointer", async (digit, tool) => {
        const { toolbarStore } = mountToolBar();
        await pressShortcut(digit);
        expect(toolbarStore.currentTool).toBe(tool);
        await pressShortcut("1");
        expect(toolbarStore.currentTool).toBe("pointer");
    });

    it("Ctrl + 2 toggles snapping", async () => {
        const { toolbarStore } = mountToolBar();
        toolbarStore.snapActive = false;
        await pressShortcut("2");
        expect(toolbarStore.snapActive).toBe(true);
    });

    it.each(["<input type='text'>", "<textarea></textarea>", "<div contenteditable='true' tabindex='0'></div>"])(
        "ignores shortcuts while editing %s",
        async (html) => {
            const { toolbarStore } = mountToolBar();
            focusElement(html);
            await pressShortcut("5");
            expect(toolbarStore.currentTool).toBe("pointer");
        },
    );

    it("keeps shortcuts working after using a range option", async () => {
        const { toolbarStore } = mountToolBar();
        focusElement("<input type='range'>");
        await pressShortcut("5");
        expect(toolbarStore.currentTool).toBe("frame_comment");
    });

    it.each(["button", "shortcut"])("box select starts in add mode from its %s, also when active", async (source) => {
        const { wrapper, toolbarStore } = mountToolBar();
        const activate = () =>
            source === "button" ? wrapper.get("[data-tool='box_select']").trigger("click") : pressShortcut("8");
        toolbarStore.boxSelectMode = "remove";
        await activate();
        expect(toolbarStore.currentTool).toBe("box_select");
        expect(toolbarStore.boxSelectMode).toBe("add");

        toolbarStore.boxSelectMode = "remove";
        await activate();
        expect(toolbarStore.boxSelectMode).toBe("add");
    });
});
