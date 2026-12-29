import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import FormUpload from "./FormUpload.vue";

const localVue = getLocalVue();

describe("FormUpload", () => {
    const mountFormUpload = (props) =>
        mount(FormUpload, {
            props: props,
            global: localVue,
        });

    it("should display selected file in disabled textarea", async () => {
        const v = "H1, H2, H3\nv1, v2, v3";
        const wrapper = mountFormUpload({ modelValue: v });
        const el = wrapper.find("textarea");
        expect(el.element.value).toEqual(v);
        expect(el.element.disabled).toBe(true);
    });

    it("names the preview and gives the file input the field's id", () => {
        const wrapper = mountFormUpload({ id: "samples", modelValue: "a,b" });
        expect(wrapper.get("input[type='file']").attributes("id")).toBe("samples");
        expect(wrapper.get("textarea").attributes("aria-label")).toBe("File contents");
    });

    it("should not display text box if file has not been selected", async () => {
        const wrapper = mountFormUpload({ modelValue: null });
        const el = wrapper.find("textarea");
        // happy-dom's getComputedStyle doesn't reflect inline styles reliably, so
        // isVisible() (which relies on it) can't be used here -- check the v-show
        // style directly instead.
        expect(el.element.style.display).toBe("none");
        expect(el.text()).toBe("");
        const noInput = wrapper.find("label");
        expect(noInput.text()).toBe("No file chosen");
    });
});
