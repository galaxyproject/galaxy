import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import ListingLayout from "./ListingLayout.vue";

const localVue = getLocalVue();

// jsdom does not implement scrolling.
Element.prototype.scrollTo = vi.fn();

function rowElement(wrapper: ReturnType<typeof mount>, hid: number) {
    return wrapper
        .findAll(".listing-layout-item")
        .filter((row) => row.text() === `${hid}`)
        .at(0)!.element;
}

function mountListing(items: object[]) {
    return mount(ListingLayout as object, {
        global: localVue,
        props: { items, queryKey: "history-a", dataKey: "hid" },
        slots: { item: `<template #item="{ item }"><span>{{ item.hid }}</span></template>` },
    });
}

async function updateItemsScrolledTo(wrapper: ReturnType<typeof mount>, scrollTop: number, items: object[]) {
    Object.defineProperty(wrapper.element, "scrollTop", { value: scrollTop, configurable: true });
    await wrapper.setProps({ items });
    await flushPromises();
}

describe("ListingLayout", () => {
    it("keeps the rendered rows when items of the same listing change", async () => {
        const wrapper = mountListing([{ hid: 2 }, { hid: 1 }]);
        await flushPromises();
        const row = rowElement(wrapper, 1);

        // A new dataset arrives on top. The browser can only keep the scroll position
        // anchored to rows that stay in the DOM.
        await wrapper.setProps({ items: [{ hid: 3 }, { hid: 2 }, { hid: 1 }] } as object);
        await flushPromises();
        expect(wrapper.findAll(".listing-layout-item").length).toBe(3);
        expect(rowElement(wrapper, 1)).toBe(row);

        // Another listing gets fresh rows, so the IntersectionObserver reports them anew.
        await wrapper.setProps({ items: [{ hid: 2 }, { hid: 1 }], queryKey: "history-b" } as object);
        await flushPromises();
        expect(wrapper.findAll(".listing-layout-item").length).toBe(2);
        expect(rowElement(wrapper, 1)).not.toBe(row);
    });

    it("shows new items at the top to a user scrolled only a few pixels down", async () => {
        const wrapper = mountListing([{ hid: 2 }, { hid: 1 }]);
        await flushPromises();
        const scrollTo = vi.spyOn(wrapper.element, "scrollTo");

        await updateItemsScrolledTo(wrapper, 20, [{ hid: 3 }, { hid: 2 }, { hid: 1 }]);
        expect(scrollTo).toHaveBeenCalledWith({ top: 0 });

        // Only the state of an item changed, nothing new to show.
        scrollTo.mockClear();
        await updateItemsScrolledTo(wrapper, 20, [{ hid: 3, state: "ok" }, { hid: 2 }, { hid: 1 }]);
        expect(scrollTo).not.toHaveBeenCalled();

        // Further down the user keeps reading the rows in view.
        await updateItemsScrolledTo(wrapper, 300, [{ hid: 4 }, { hid: 3 }, { hid: 2 }, { hid: 1 }]);
        expect(scrollTo).not.toHaveBeenCalled();
    });
});
