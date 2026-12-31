import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import GCard from "./GCard.vue";

const localVue = getLocalVue();

const DESCRIPTION = 'Trimmed <b onclick="alert(1)">paired</b> reads<script>alert(1)</script>';

function mountCard(propsData: Record<string, unknown> = {}) {
    const wrapper = mount(GCard as object, {
        propsData: { id: "card", title: "Card", description: DESCRIPTION, ...propsData },
        localVue,
        pinia: createTestingPinia({ createSpy: vi.fn }),
        stubs: { FontAwesomeIcon: true },
    });
    return wrapper.find(".g-card-description");
}

describe("GCard", () => {
    it("renders a summarized description as text by default", () => {
        const description = mountCard();

        expect(description.find("b").exists()).toBe(false);
        expect(description.find(".html-paragraph").text()).toBe(DESCRIPTION);
    });

    it("renders a summarized HTML description without event handlers or scripts", () => {
        const description = mountCard({ descriptionIsHtml: true });

        expect(description.find("b").text()).toBe("paired");
        expect(description.find("b").attributes("onclick")).toBeUndefined();
        expect(description.find("script").exists()).toBe(false);
    });
});
