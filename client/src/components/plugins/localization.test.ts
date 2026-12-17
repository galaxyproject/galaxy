import { mount } from "@vue/test-utils";
import { describe, expect, it } from "vitest";

import { localizationPlugin } from "./localization";

import GBadge from "@/components/BaseComponents/GBadge.vue";

describe("localizationPlugin", () => {
    it("hands its localize function to galaxy-ui components", () => {
        const wrapper = mount(GBadge, {
            props: { variant: "danger" },
            global: { plugins: [[localizationPlugin, (text: string) => `localized<${text}>`]] },
        });

        expect(wrapper.get(".g-badge-sr-only").text()).toBe("localized<Danger:>");
    });
});
