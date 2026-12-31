import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { shallowMount, type Wrapper } from "@vue/test-utils";
import type { Pinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type Vue from "vue";

import { useEventStore } from "@/stores/eventStore";

import TextEditor from "./TextEditor.vue";

vi.mock("@/components/Markdown/MarkdownToolBox.vue", () => ({
    default: {
        name: "MarkdownToolBox",
        template: "<div />",
    },
}));

vi.mock("@/components/Panels/FlexPanel.vue", () => ({
    default: {
        name: "FlexPanel",
        template: "<div><slot /></div>",
    },
}));

const localVue = getLocalVue();

let pinia: Pinia;
let eventStore: ReturnType<typeof useEventStore>;

function mountComponent(
    propsOverrides: Partial<{ markdownText: string; mode: string; title: string; hideToolbox: boolean }> = {},
    mountOptions: { attachTo?: HTMLElement } = {},
) {
    return shallowMount(TextEditor as object, {
        localVue,
        propsData: {
            markdownText: "",
            mode: "page",
            title: "Test",
            ...propsOverrides,
        },
        pinia,
        ...mountOptions,
    });
}

function getTextarea(wrapper: Wrapper<Vue>) {
    return wrapper.find("textarea");
}

function makeDragEvent(type: string): DragEvent {
    const event = new Event(type, { bubbles: true, cancelable: true });
    return event as DragEvent;
}

function setDatasetDragItem(hid: number) {
    eventStore.setDragData({ hid, history_content_type: "dataset", id: "abc123", name: "test.txt" });
}

function setCollectionDragItem(hid: number) {
    eventStore.setDragData({ hid, history_content_type: "dataset_collection", id: "col123", name: "list" });
}

function setNonHistoryDragItem() {
    eventStore.setDragData({ id: "wf1", name: "workflow", hid: 1 });
}

async function dropAndGetUpdate(wrapper: Wrapper<Vue>): Promise<string> {
    const textarea = getTextarea(wrapper);
    textarea.element.dispatchEvent(makeDragEvent("drop"));
    await wrapper.vm.$nextTick();
    const updates = wrapper.emitted("update");
    expect(updates).toBeTruthy();
    return updates![updates!.length - 1]![0] as string;
}

async function applyHighlight(wrapper: Wrapper<Vue>) {
    const textarea = getTextarea(wrapper);
    textarea.element.dispatchEvent(makeDragEvent("dragenter"));
    await wrapper.vm.$nextTick();
    expect(textarea.classes()).toContain("page-dragover-success");
}

describe("TextEditor toolbox visibility", () => {
    beforeEach(() => {
        pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        eventStore = useEventStore();
        vi.clearAllMocks();
    });

    it("renders MarkdownToolBox when hideToolbox is not set", () => {
        const wrapper = mountComponent();
        expect(wrapper.findComponent({ name: "MarkdownToolBox" }).exists()).toBe(true);
        expect(wrapper.findComponent({ name: "FlexPanel" }).exists()).toBe(true);
    });

    it("renders MarkdownToolBox when hideToolbox is false", () => {
        const wrapper = mountComponent({ hideToolbox: false });
        expect(wrapper.findComponent({ name: "MarkdownToolBox" }).exists()).toBe(true);
        expect(wrapper.findComponent({ name: "FlexPanel" }).exists()).toBe(true);
    });

    it("hides MarkdownToolBox when hideToolbox is true", () => {
        const wrapper = mountComponent({ hideToolbox: true });
        expect(wrapper.findComponent({ name: "MarkdownToolBox" }).exists()).toBe(false);
        expect(wrapper.findComponent({ name: "FlexPanel" }).exists()).toBe(false);
    });
});

describe("TextEditor debounced update", () => {
    let wrapper: Wrapper<Vue>;

    beforeEach(() => {
        pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        vi.useFakeTimers();
    });

    afterEach(() => {
        wrapper.destroy();
        vi.useRealTimers();
    });

    it("emits typed content once typing pauses", async () => {
        wrapper = mountComponent({ markdownText: "# Starter" });
        await getTextarea(wrapper).setValue("# Typed");
        expect(wrapper.emitted("update")).toBeFalsy();

        vi.advanceTimersByTime(300);
        expect(wrapper.emitted("update")).toEqual([["# Typed"]]);
    });

    it("emits pending content at once when the textarea loses focus", async () => {
        wrapper = mountComponent({ markdownText: "# Starter" });
        const textarea = getTextarea(wrapper);
        await textarea.setValue("# Typed just before leaving");
        expect(wrapper.emitted("update")).toBeFalsy();

        await textarea.trigger("blur");
        expect(wrapper.emitted("update")).toEqual([["# Typed just before leaving"]]);

        // The flushed update is not sent a second time.
        vi.advanceTimersByTime(300);
        expect(wrapper.emitted("update")).toHaveLength(1);
    });

    it("emits pending content when it is unmounted", async () => {
        wrapper = mountComponent({ markdownText: "# Starter" });
        await getTextarea(wrapper).setValue("# Typed just before unmount");
        expect(wrapper.emitted("update")).toBeFalsy();

        wrapper.destroy();
        expect(wrapper.emitted("update")).toEqual([["# Typed just before unmount"]]);
    });

    it("leaves the focus where it is when the parent hands the emitted content back", async () => {
        const other = document.createElement("button");
        document.body.appendChild(other);
        wrapper = mountComponent({ markdownText: "# Starter" }, { attachTo: document.body });
        const textarea = getTextarea(wrapper);
        (textarea.element as HTMLTextAreaElement).focus();
        await textarea.setValue("# Typed");

        // Moving the focus flushes the update; the parent then passes the same text back down.
        other.focus();
        expect(wrapper.emitted("update")).toEqual([["# Typed"]]);
        await wrapper.setProps({ markdownText: "# Typed" });
        await wrapper.vm.$nextTick();

        expect(document.activeElement).toBe(other);
        other.remove();
    });

    it("takes over content that the parent changes", async () => {
        wrapper = mountComponent({ markdownText: "# Starter" });
        await wrapper.setProps({ markdownText: "# Restored revision" });
        await wrapper.vm.$nextTick();

        expect((getTextarea(wrapper).element as HTMLTextAreaElement).value).toBe("# Restored revision");
    });
});

describe("TextEditor drag-and-drop", () => {
    beforeEach(() => {
        pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        eventStore = useEventStore();
        vi.clearAllMocks();
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    describe("Drop insertion logic", () => {
        it("inserts history_dataset_display directive when dataset is dropped in page mode", async () => {
            const wrapper = mountComponent({ markdownText: "existing content" });
            setDatasetDragItem(3);

            const content = await dropAndGetUpdate(wrapper);
            expect(content).toContain("history_dataset_display(history_dataset_id=abc123)");
            expect(content).toContain("```galaxy");
        });

        it("inserts history_dataset_collection_display directive when collection is dropped", async () => {
            const wrapper = mountComponent({ markdownText: "" });
            setCollectionDragItem(5);

            const content = await dropAndGetUpdate(wrapper);
            expect(content).toContain("history_dataset_collection_display(history_dataset_collection_id=col123)");
        });

        it("does not insert anything when mode is 'report'", async () => {
            const wrapper = mountComponent({ mode: "report" });
            setDatasetDragItem(3);

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("drop"));
            await wrapper.vm.$nextTick();

            expect(wrapper.emitted("update")).toBeFalsy();
        });

        it("does not insert anything when eventStore has no drag data", async () => {
            const wrapper = mountComponent();

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("drop"));
            await wrapper.vm.$nextTick();

            expect(wrapper.emitted("update")).toBeFalsy();
        });

        it("does not insert anything when dragged item is not a history item", async () => {
            const wrapper = mountComponent();
            setNonHistoryDragItem();

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("drop"));
            await wrapper.vm.$nextTick();

            expect(wrapper.emitted("update")).toBeFalsy();
        });
    });

    describe("Visual feedback", () => {
        it("applies success highlight class on dragenter with valid item", async () => {
            const wrapper = mountComponent();
            setDatasetDragItem(1);

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("dragenter"));
            await wrapper.vm.$nextTick();

            expect(textarea.classes()).toContain("page-dragover-success");
        });

        it("does not apply highlight class on dragenter when mode is 'report'", async () => {
            const wrapper = mountComponent({ mode: "report" });
            setDatasetDragItem(1);

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("dragenter"));
            await wrapper.vm.$nextTick();

            expect(textarea.classes()).not.toContain("page-dragover-success");
        });

        it("removes highlight class on dragleave", async () => {
            const wrapper = mountComponent();
            setDatasetDragItem(1);
            await applyHighlight(wrapper);

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("dragleave"));
            await wrapper.vm.$nextTick();
            expect(textarea.classes()).not.toContain("page-dragover-success");
        });

        it("removes highlight class after drop", async () => {
            const wrapper = mountComponent();
            setDatasetDragItem(1);
            await applyHighlight(wrapper);

            const textarea = getTextarea(wrapper);
            textarea.element.dispatchEvent(makeDragEvent("drop"));
            await wrapper.vm.$nextTick();
            expect(textarea.classes()).not.toContain("page-dragover-success");
        });
    });
});
