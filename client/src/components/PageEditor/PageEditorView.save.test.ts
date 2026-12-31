/**
 * Saving from the page editor with the real text editor, toolbar and store mounted. The
 * text editor debounces its updates, so these tests check that a save sends what the
 * textarea shows, not what the store last heard about.
 */
import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fetchHistoryPage, type HistoryPageDetails, updateHistoryPage } from "@/api/pages";
import { usePageEditorStore } from "@/stores/pageEditorStore";

import PageEditorView from "./PageEditorView.vue";

const PAGE_ID = "page-1";
const STARTER_CONTENT = "# Starter";
const TYPED_CONTENT = "# Full Round Trip\n\nContent from unified editor.";
/** The delay of the text editor's debounced update. */
const DEBOUNCE_MS = 300;

const SELECTORS = {
    TEXTAREA: "textarea",
    SAVE_BUTTON: '[data-description="page save button"]',
    UNSAVED_INDICATOR: '[data-description="page unsaved indicator"]',
};

const PAGE: HistoryPageDetails = {
    id: PAGE_ID,
    history_id: null,
    title: "My Page",
    slug: "my-page",
    source_invocation_id: null,
    published: false,
    importable: false,
    deleted: false,
    latest_revision_id: "revision-1",
    revision_ids: ["revision-1"],
    create_time: "2025-06-15T10:30:00Z",
    update_time: "2025-06-15T12:45:00Z",
    username: "test-owner",
    email_hash: "",
    author_deleted: false,
    model_class: "Page",
    tags: [],
    content: STARTER_CONTENT,
    content_editor: STARTER_CONTENT,
    content_format: "markdown",
    edit_source: "user",
    annotation: null,
};

vi.mock("@/api/pages", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    fetchHistoryPage: vi.fn(),
    updateHistoryPage: vi.fn(),
}));

vi.mock("vue-router/composables", () => ({
    useRouter: vi.fn(() => ({ push: vi.fn().mockResolvedValue(undefined) })),
    useRoute: vi.fn(() => ({ params: {} })),
    onBeforeRouteLeave: vi.fn(),
    onBeforeRouteUpdate: vi.fn(),
}));

vi.mock("@/stores/historyStore", () => ({
    useHistoryStore: vi.fn(() => ({ getHistoryById: vi.fn() })),
}));

vi.mock("@/stores/userStore", () => ({
    useUserStore: vi.fn(() => ({ matchesCurrentUsername: vi.fn(() => true) })),
}));

vi.mock("@/app", () => ({
    getGalaxyInstance: vi.fn(() => ({ frame: { active: false } })),
}));

// Not part of the save path, and they fetch on their own. The components are mounted in
// full here, without a template compiler, so the stand-ins need a render function.
function emptyComponent(name: string) {
    return { default: { name, render: (h: (tag: string) => unknown) => h("div") } };
}
vi.mock("./ObjectPermissionsModal.vue", () => emptyComponent("ObjectPermissionsModal"));
vi.mock("@/components/Markdown/MarkdownToolBox.vue", () => emptyComponent("MarkdownToolBox"));
vi.mock("@/components/Markdown/MarkdownHelp.vue", () => emptyComponent("MarkdownHelp"));

const localVue = getLocalVue();

function mountEditor() {
    return mount(PageEditorView as object, {
        localVue,
        propsData: { pageId: PAGE_ID },
        pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        attachTo: document.body,
    });
}

describe("PageEditorView saving typed content", () => {
    let wrapper: ReturnType<typeof mountEditor>;
    let store: ReturnType<typeof usePageEditorStore>;

    beforeEach(async () => {
        vi.useFakeTimers();
        vi.mocked(fetchHistoryPage).mockResolvedValue(PAGE);
        // Like the API, answer with the content that was sent.
        vi.mocked(updateHistoryPage).mockImplementation(async (_id, payload) => ({
            ...PAGE,
            content: payload.content ?? null,
            content_editor: payload.content ?? null,
        }));
        wrapper = mountEditor();
        store = usePageEditorStore();
        await flushPromises();
    });

    afterEach(() => {
        wrapper.destroy();
        vi.useRealTimers();
        vi.clearAllMocks();
    });

    function getTextarea() {
        const textarea = wrapper.find(SELECTORS.TEXTAREA);
        return { textarea, element: textarea.element as HTMLTextAreaElement };
    }

    /** What a mouse click does: the button takes the focus, then gets the click. */
    async function clickSave() {
        const saveButton = wrapper.find(SELECTORS.SAVE_BUTTON);
        (saveButton.element as HTMLElement).focus();
        await wrapper.vm.$nextTick();
        await saveButton.trigger("click");
        await flushPromises();
    }

    function savedContents() {
        return vi.mocked(updateHistoryPage).mock.calls.map(([, payload]) => payload.content);
    }

    it("loads the page into the textarea", () => {
        expect(getTextarea().element.value).toBe(STARTER_CONTENT);
        expect(wrapper.find(SELECTORS.UNSAVED_INDICATOR).exists()).toBe(false);
    });

    it("saves text typed right before the click on Save", async () => {
        const { textarea, element } = getTextarea();
        element.focus();
        await textarea.setValue(TYPED_CONTENT);

        await clickSave();

        expect(savedContents()).toEqual([TYPED_CONTENT]);
        vi.advanceTimersByTime(DEBOUNCE_MS);
        await flushPromises();
        expect(store.isDirty).toBe(false);
        expect(wrapper.find(SELECTORS.UNSAVED_INDICATOR).exists()).toBe(false);
    });

    it("saves the latest text when an earlier update already made the page unsaved", async () => {
        const { textarea, element } = getTextarea();
        element.focus();

        // The browser test clears the textarea, then types. When the typing starts late,
        // the editor reports the empty text first and the page shows as unsaved.
        await textarea.setValue("");
        vi.advanceTimersByTime(DEBOUNCE_MS);
        await flushPromises();
        expect(store.currentContent).toBe("");
        expect(wrapper.find(SELECTORS.UNSAVED_INDICATOR).exists()).toBe(true);

        await textarea.setValue(TYPED_CONTENT);
        await clickSave();

        expect(savedContents()).toEqual([TYPED_CONTENT]);
        vi.advanceTimersByTime(DEBOUNCE_MS);
        await flushPromises();
        expect(store.isDirty).toBe(false);
        expect(wrapper.find(SELECTORS.UNSAVED_INDICATOR).exists()).toBe(false);
        expect(getTextarea().element.value).toBe(TYPED_CONTENT);
    });
});
