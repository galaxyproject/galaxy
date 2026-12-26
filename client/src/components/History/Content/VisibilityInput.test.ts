import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";
import { defineComponent, nextTick } from "vue";

import VisibilityInput from "./VisibilityInput.vue";

async function mountInput(visible: boolean) {
    const item = { id: "item-id", hid: 1, history_content_type: "dataset", visible, name: "item" };
    const parent = defineComponent({
        components: { VisibilityInput },
        data: () => ({ item, visible: undefined as boolean | undefined }),
        template: `<VisibilityInput v-model="visible" :item="item" />`,
    });
    const wrapper = mount(parent, { global: getLocalVue() });
    await nextTick();
    const checked = () => (wrapper.find("input").element as HTMLInputElement).checked;
    return { wrapper, checked };
}

describe("VisibilityInput", () => {
    it.each([true, false])("shows the item's visibility without calling it a change (%s)", async (visible) => {
        const { wrapper, checked } = await mountInput(visible);
        expect(checked()).toBe(visible);
        expect(wrapper.vm.visible).toBeUndefined();
    });

    it("follows the item when it is unhidden elsewhere", async () => {
        const { wrapper, checked } = await mountInput(false);
        await wrapper.setData({ item: { visible: true } });
        expect(checked()).toBe(true);
        expect(wrapper.vm.visible).toBeUndefined();
    });

    it("keeps the user's unsaved choice when the item changes", async () => {
        const { wrapper, checked } = await mountInput(false);
        await wrapper.find("input").setValue(true);
        await wrapper.setData({ item: { visible: true } });
        await wrapper.setData({ item: { visible: false } });
        expect(checked()).toBe(true);
        expect(wrapper.vm.visible).toBe(true);
    });
});
