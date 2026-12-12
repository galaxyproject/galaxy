import { getLocalVue } from "@tests/jest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";

import ListingLayout from "./ListingLayout.vue";

const localVue = getLocalVue();

// jsdom does not implement scrolling.
Element.prototype.scrollTo = jest.fn();

function rowElement(wrapper: ReturnType<typeof mount>, hid: number) {
    return wrapper
        .findAll(".listing-layout-item")
        .filter((row) => row.text() === `${hid}`)
        .at(0).element;
}

describe("ListingLayout", () => {
    it("keeps the rendered rows when items of the same listing change", async () => {
        const wrapper = mount(ListingLayout as object, {
            localVue,
            propsData: { items: [{ hid: 2 }, { hid: 1 }], queryKey: "history-a", dataKey: "hid" },
            scopedSlots: { item: "<span>{{ props.item.hid }}</span>" },
        });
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
});
