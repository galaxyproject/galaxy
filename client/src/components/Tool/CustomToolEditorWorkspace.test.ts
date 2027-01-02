import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import CustomToolEditorWorkspace from "./CustomToolEditorWorkspace.vue";
import DraggableSeparator from "@/components/Common/DraggableSeparator.vue";

const isCompact = ref(false);
const isNarrowTouch = ref(false);
vi.mock("@/composables/useCompactViewport", () => ({
    useCompactViewport: () => ({ isCompact }),
    useNarrowTouchViewport: () => ({ isNarrowTouch }),
}));

describe("CustomToolEditorWorkspace", () => {
    beforeEach(() => {
        isCompact.value = false;
        isNarrowTouch.value = false;
    });

    function mountWorkspace() {
        return mount(CustomToolEditorWorkspace, {
            props: {
                documentationVisible: false,
            },
            slots: {
                editor: '<textarea data-description="tool yaml editor" />',
                documentation: '<article data-description="tool documentation" />',
            },
            // happy-dom only resolves getComputedStyle() (what isVisible() reads) for
            // elements attached to the document, so mount into the body.
            attachTo: document.body,
        });
    }

    it("starts with documentation hidden", () => {
        const wrapper = mountWorkspace();

        expect(wrapper.find('[data-description="tool yaml editor"]').isVisible()).toBe(true);
        expect(wrapper.find('[data-description="tool documentation"]').exists()).toBe(false);
    });

    it("shows the editor and documentation side by side", async () => {
        const wrapper = mountWorkspace();

        await wrapper.setProps({ documentationVisible: true });

        expect(wrapper.find('[data-description="tool yaml editor"]').isVisible()).toBe(true);
        expect(wrapper.find('[data-description="tool documentation"]').isVisible()).toBe(true);
    });

    it("expands documentation across the full workspace", async () => {
        const wrapper = mountWorkspace();
        await wrapper.setProps({ documentationVisible: true });

        await wrapper.find('[data-description="toggle expanded documentation"]').trigger("click");

        expect(wrapper.find('[data-description="tool yaml editor"]').isVisible()).toBe(false);
        expect(wrapper.find('[data-description="tool documentation"]').isVisible()).toBe(true);
        expect(wrapper.find("#custom-tool-documentation-panel").classes()).toContain("documentation-only");
    });

    it("keeps both views mounted and restores split view after reopening documentation", async () => {
        const wrapper = mountWorkspace();
        const editor = wrapper.find('[data-description="tool yaml editor"]');

        await wrapper.setProps({ documentationVisible: true });
        const documentation = wrapper.find('[data-description="tool documentation"]');
        await wrapper.find('[data-description="toggle expanded documentation"]').trigger("click");
        await wrapper.setProps({ documentationVisible: false });
        await wrapper.setProps({ documentationVisible: true });

        expect(wrapper.find('[data-description="tool yaml editor"]').element).toBe(editor.element);
        expect(wrapper.find('[data-description="tool documentation"]').element).toBe(documentation.element);
        expect(editor.isVisible()).toBe(true);
        expect(documentation.isVisible()).toBe(true);
    });

    it.each([
        ["a phone", isCompact],
        ["an upright tablet", isNarrowTouch],
    ])("swaps the editor for the documentation on %s", async (_device, isNarrow) => {
        isNarrow.value = true;
        const wrapper = mountWorkspace();
        const editor = wrapper.find<HTMLTextAreaElement>('[data-description="tool yaml editor"]');
        await editor.setValue("class: GalaxyUserTool");

        await wrapper.setProps({ documentationVisible: true });
        expect(editor.isVisible()).toBe(false);
        expect(wrapper.find('[data-description="tool documentation"]').isVisible()).toBe(true);
        expect(wrapper.find('[data-description="toggle expanded documentation"]').exists()).toBe(false);

        await wrapper.setProps({ documentationVisible: false });
        const reopened = wrapper.find<HTMLTextAreaElement>('[data-description="tool yaml editor"]');
        expect(reopened.element).toBe(editor.element);
        expect(reopened.isVisible()).toBe(true);
        expect(reopened.element.value).toBe("class: GalaxyUserTool");
    });

    it("shows both again when the viewport becomes wide", async () => {
        isCompact.value = true;
        const wrapper = mountWorkspace();
        await wrapper.setProps({ documentationVisible: true });

        isCompact.value = false;
        await nextTick();

        expect(wrapper.find('[data-description="tool yaml editor"]').isVisible()).toBe(true);
        expect(wrapper.find('[data-description="tool documentation"]').isVisible()).toBe(true);
    });

    it("moves the focus from the hidden editor to the documentation", async () => {
        isCompact.value = true;
        const wrapper = mountWorkspace();
        wrapper.find<HTMLTextAreaElement>('[data-description="tool yaml editor"]').element.focus();

        await wrapper.setProps({ documentationVisible: true });
        await nextTick();

        expect(document.activeElement).toBe(wrapper.find('[aria-label="Tool documentation"]').element);
    });

    it("leaves the focus alone when it is outside the editor", async () => {
        isCompact.value = true;
        const toggle = document.body.appendChild(document.createElement("button"));
        const wrapper = mountWorkspace();
        toggle.focus();

        await wrapper.setProps({ documentationVisible: true });
        await nextTick();

        expect(document.activeElement).toBe(toggle);
        toggle.remove();
    });

    it("resizes documentation from the drag separator", async () => {
        const wrapper = mountWorkspace();
        await wrapper.setProps({ documentationVisible: true });

        wrapper.findComponent(DraggableSeparator).vm.$emit("positionChanged", 620);
        await wrapper.vm.$nextTick();

        expect(wrapper.find("#custom-tool-documentation-panel").attributes("style")).toContain("--width: 620px");
    });
});
