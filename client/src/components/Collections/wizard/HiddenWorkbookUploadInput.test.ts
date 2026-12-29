import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import HiddenWorkbookUploadInput from "./HiddenWorkbookUploadInput.vue";

describe("HiddenWorkbookUploadInput", () => {
    it("forgets the last file before browsing, so choosing it again is a change", () => {
        const wrapper = mount(HiddenWorkbookUploadInput as object, { props: { dataDescription: "workbook input" } });
        const input = wrapper.find("input").element as HTMLInputElement;
        const transfer = new DataTransfer();
        transfer.items.add(new File(["URI"], "samples.tsv"));
        input.files = transfer.files;
        expect(input.value).toContain("samples.tsv");

        let valueWhenOpened: string | undefined;
        vi.spyOn(input, "click").mockImplementation(() => {
            valueWhenOpened = input.value;
        });
        (wrapper.vm as unknown as { browse: () => void }).browse();

        expect(valueWhenOpened).toBe("");
    });
});
