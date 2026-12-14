import { faStar } from "@fortawesome/free-solid-svg-icons";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import GHeading from "../Common/Heading.vue";

describe("heading icon", () => {
    // Truncated and clamped headings are not flex containers, so the icon needs a space to keep it off the text.
    it.each(["truncate", "clamp"])("keeps a space between the icon and the text (%s)", (variant) => {
        const wrapper = mount(GHeading, {
            global: getLocalVue(),
            props: { icon: faStar, h2: true, [variant]: variant === "clamp" ? 2 : true },
            slots: { default: "Title" },
        });

        expect(wrapper.element.textContent).toBe(" Title");
        wrapper.unmount();
    });
});

describe("collapsible headings", () => {
    it.each([false, true])("names the toggle and keeps its state in sync (separator=%s)", async (separator) => {
        const wrapper = mount(GHeading, {
            global: getLocalVue(),
            props: { collapse: "closed", separator },
            slots: { default: "Installation options" },
        });
        const toggle = wrapper.get("button");
        expect(toggle.attributes("aria-label")).toBe("Expand section");
        expect(toggle.attributes("aria-expanded")).toBe("false");
        await toggle.trigger("click");
        expect(wrapper.emitted("click")).toHaveLength(1);
        await wrapper.setProps({ collapse: "open" });
        expect(toggle.attributes("aria-label")).toBe("Collapse section");
        expect(toggle.attributes("aria-expanded")).toBe("true");
        wrapper.unmount();
    });
});
