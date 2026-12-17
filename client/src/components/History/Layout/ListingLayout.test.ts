import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import ListingLayout from "./ListingLayout.vue";

const localVue = getLocalVue();

// jsdom does not implement scrolling.
Element.prototype.scrollTo = vi.fn();

let reportIntersections: (entries: { target: Element; isIntersecting: boolean }[]) => void;

global.IntersectionObserver = class {
    constructor(callback: IntersectionObserverCallback) {
        reportIntersections = (entries) => callback(entries as IntersectionObserverEntry[], this as any);
    }
    observe() {}
    unobserve() {}
    disconnect() {}
} as any;

function rowElement(wrapper: ReturnType<typeof mount>, hid: number) {
    return wrapper
        .findAll(".listing-layout-item")
        .filter((row) => row.text() === `${hid}`)
        .at(0).element;
}

function mountListing(items: object[]) {
    return mount(ListingLayout as object, {
        localVue,
        attachTo: document.body,
        propsData: { items, queryKey: "history-a", dataKey: "hid" },
        scopedSlots: { item: "<span>{{ props.item.hid }}</span>" },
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
        await wrapper.setProps({ items: [{ hid: 3 }, { hid: 2 }, { hid: 1 }] });
        await flushPromises();
        expect(wrapper.findAll(".listing-layout-item").length).toBe(3);
        expect(rowElement(wrapper, 1)).toBe(row);

        // Another listing gets fresh rows, so the IntersectionObserver reports them anew.
        await wrapper.setProps({ items: [{ hid: 2 }, { hid: 1 }], queryKey: "history-b" });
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

    it("reports the first row in view when other rows change visibility", async () => {
        const wrapper = mountListing([{ hid: 3 }, { hid: 2 }, { hid: 1 }]);
        await flushPromises();
        reportIntersections([
            { target: rowElement(wrapper, 3), isIntersecting: false },
            { target: rowElement(wrapper, 2), isIntersecting: true },
            { target: rowElement(wrapper, 1), isIntersecting: true },
        ]);
        await flushPromises();
        expect(wrapper.emitted("scroll")).toEqual([[1]]);

        // A new dataset is added above the rows in view, which move down by one index.
        await updateItemsScrolledTo(wrapper, 300, [{ hid: 4 }, { hid: 3 }, { hid: 2 }, { hid: 1 }]);
        reportIntersections([{ target: rowElement(wrapper, 4), isIntersecting: false }]);
        await flushPromises();
        expect(wrapper.emitted("scroll")).toEqual([[1], [2]]);

        // A row leaves the view without another one entering it.
        reportIntersections([{ target: rowElement(wrapper, 2), isIntersecting: false }]);
        await flushPromises();
        expect(wrapper.emitted("scroll")).toEqual([[1], [2], [3]]);
    });

    it("ignores the rows of the previous listing when reporting the first row in view", async () => {
        const wrapper = mountListing([{ hid: 2 }, { hid: 1 }]);
        await flushPromises();
        reportIntersections([{ target: rowElement(wrapper, 2), isIntersecting: true }]);

        await wrapper.setProps({ items: [{ hid: 2 }, { hid: 1 }], queryKey: "history-b" });
        await flushPromises();
        reportIntersections([
            { target: rowElement(wrapper, 2), isIntersecting: false },
            { target: rowElement(wrapper, 1), isIntersecting: true },
        ]);
        await flushPromises();
        expect(wrapper.emitted("scroll")).toEqual([[1]]);
    });
});
