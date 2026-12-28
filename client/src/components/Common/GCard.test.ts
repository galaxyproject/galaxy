import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/jest/helpers";
import { mount } from "@vue/test-utils";

import GCard from "./GCard.vue";

const localVue = getLocalVue();

describe("GCard", () => {
    it("renders a summarized description as HTML without event handlers or scripts", () => {
        const wrapper = mount(GCard as object, {
            propsData: {
                id: "card",
                title: "Card",
                description: 'Trimmed <b onclick="alert(1)">paired</b> reads<script>alert(1)</script>',
            },
            localVue,
            pinia: createTestingPinia(),
            stubs: { FontAwesomeIcon: true },
        });

        const description = wrapper.find(".g-card-description");
        expect(description.find("b").text()).toBe("paired");
        expect(description.find("b").attributes("onclick")).toBeUndefined();
        expect(description.find("script").exists()).toBe(false);
    });
});
