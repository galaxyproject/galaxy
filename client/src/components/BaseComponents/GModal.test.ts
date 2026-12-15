import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import GModal from "./GModal.vue";

const localVue = getLocalVue();

describe("GModal", () => {
    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("does not open an already open dialog again", async () => {
        const showModal = vi.spyOn(HTMLDialogElement.prototype, "showModal");
        const wrapper = mount(GModal, {
            global: localVue,
            props: { show: true, title: "Title" },
            attachTo: document.body,
        });
        await flushPromises();
        expect(showModal).toHaveBeenCalledOnce();
        expect(wrapper.get("button.g-modal-close-button").attributes("aria-label")).toBe("Close dialog");
        (wrapper.vm as unknown as { showModal: () => void }).showModal();
        expect(showModal).toHaveBeenCalledOnce();
        wrapper.unmount();
    });

    it("separates the confirm buttons", async () => {
        const wrapper = mount(GModal, {
            global: localVue,
            props: { show: true, confirm: true },
            attachTo: document.body,
        });
        await flushPromises();
        // Browsers collapse whitespace runs, so compare text the way it renders.
        expect(wrapper.get(".g-modal-confirm-buttons").text().replace(/\s+/g, " ")).toBe("Cancel Ok");
        wrapper.unmount();
    });
});
