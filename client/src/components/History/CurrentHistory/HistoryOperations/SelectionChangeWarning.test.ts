import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import SelectionChangeWarning from "./SelectionChangeWarning.vue";

function mountComponent() {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    return mount(SelectionChangeWarning, {
        props: { querySelectionBreak: false },
        global: withPlugins(getLocalVue(), pinia),
    });
}

describe("SelectionChangeWarning", () => {
    it("shows the time left before the notice closes as a named bar", async () => {
        const wrapper = mountComponent();
        expect(wrapper.find('[role="progressbar"]').exists()).toBe(false);

        await wrapper.setProps({ querySelectionBreak: true });
        await flushPromises();

        const bar = wrapper.get('[role="progressbar"]');
        expect(bar.attributes("aria-label")).toBe("Time left before this notice closes");
        expect(bar.attributes("aria-valuenow")).toBe("10");
        expect(bar.attributes("aria-valuemax")).toBe("10");
    });
});
