import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import PublishedItem from "./PublishedItem.vue";

const isNarrowTouch = ref(false);
vi.mock("@/composables/useCompactViewport", () => ({ useNarrowTouchViewport: () => ({ isNarrowTouch }) }));
vi.mock("@/composables/useCompactShell", () => ({ useCompactShell: () => ({ isCompact: ref(false) }) }));
vi.mock("@/components/ActivityBar/ActivityBar.vue", () => ({ default: { name: "ActivityBar", render: () => null } }));
vi.mock("./PublishedItemAbout.vue", () => ({ default: { name: "PublishedItemAbout", render: () => null } }));

function mountItem(narrow: boolean) {
    isNarrowTouch.value = narrow;
    const wrapper = mount(PublishedItem as object);
    const rotate = async (toNarrow: boolean) => {
        isNarrowTouch.value = toNarrow;
        await nextTick();
    };
    return { wrapper, rotate, isShown: () => wrapper.find("#right").exists() };
}

describe("PublishedItem", () => {
    it("shows the details next to the item only where both side panels fit", async () => {
        const { rotate, isShown } = mountItem(true);
        expect(isShown()).toBe(false);

        await rotate(false);
        expect(isShown()).toBe(true);

        await rotate(true);
        expect(isShown()).toBe(false);
    });

    it("leaves the details closed when the user closed them", async () => {
        const { wrapper, rotate, isShown } = mountItem(false);
        await wrapper.find("[title='Close panel']").trigger("click");

        await rotate(true);
        await rotate(false);
        expect(isShown()).toBe(false);
    });
});
