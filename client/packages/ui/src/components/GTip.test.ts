import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";

import { vSanitizeHtml } from "../directives/vSanitizeHtml";

import GTip from "./GTip.vue";

enableAutoUnmount(afterEach);

describe("GTip", () => {
    it("separates the label from the tip text", () => {
        const wrapper = mount(GTip, {
            props: { tips: ["Use the search."], autoRotateMs: 0 },
            global: { directives: { sanitizeHtml: vSanitizeHtml } },
        });

        // Browsers collapse whitespace runs, so compare text the way it renders.
        expect(wrapper.get(".tip-item").text().replace(/\s+/g, " ")).toBe("Tip: Use the search.");
    });
});
