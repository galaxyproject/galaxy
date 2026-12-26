import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import BuildFileSetWizard from "./BuildFileSetWizard.vue";

describe("BuildFileSetWizard", () => {
    it("opens the file browser when the workbook upload icon in the title is clicked", async () => {
        const wrapper = mount(BuildFileSetWizard as object, {
            props: { fileSourcesConfigured: false, mode: "standalone" },
            global: getLocalVue(),
        });
        const fileInput = wrapper.get<HTMLInputElement>('[data-description="workbook shortcut file input"]');
        const openFileBrowser = vi.spyOn(fileInput.element, "click").mockImplementation(() => {});

        await wrapper.get("svg.workbook-upload-helper").trigger("click");

        expect(openFileBrowser).toHaveBeenCalledTimes(1);
    });
});
