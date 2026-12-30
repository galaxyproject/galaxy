import { emittedArg, getLocalVue } from "@tests/vitest/helpers";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import { afterEach, describe, expect, it } from "vitest";

import GDateTime from "./GDateTime.vue";

const localVue = getLocalVue(true);
enableAutoUnmount(afterEach);

function mountDateTime(modelValue: Date) {
    return mount(GDateTime, { props: { modelValue }, global: localVue });
}

describe("GDateTime.vue", () => {
    it.each([
        { field: "date", inputValue: "2023-08-30", expectedValue: "2023-08-30T00:00:00" },
        { field: "time", inputValue: "12:30", expectedValue: "1970-01-01T12:30:00" },
    ])("emits the updated $field when its input changes", async ({ field, inputValue, expectedValue }) => {
        const wrapper = mountDateTime(new Date("1970-01-01T00:00:00"));
        await wrapper.get(`input[type="${field}"]`).setValue(inputValue);

        expect(wrapper.emitted()).toHaveProperty("update:modelValue");
        expect(emittedArg(wrapper, "update:modelValue")).toEqual(new Date(expectedValue));
    });

    it("names the date and time inputs", () => {
        const wrapper = mountDateTime(new Date("2024-03-05T14:07:00"));

        expect(wrapper.get('input[type="date"]').attributes("aria-label")).toBe("Date");
        expect(wrapper.get('input[type="time"]').attributes("aria-label")).toBe("Time");
    });

    it("keeps the time when only the date changes", async () => {
        const wrapper = mountDateTime(new Date("2024-03-05T14:07:00"));
        await wrapper.get('input[type="date"]').setValue("2023-08-30");

        expect(emittedArg(wrapper, "update:modelValue")).toEqual(new Date("2023-08-30T14:07:00"));
    });

    it("shows the model's date and time and follows parent updates", async () => {
        const wrapper = mountDateTime(new Date("2024-03-05T14:07:00"));
        const dateInput = wrapper.get<HTMLInputElement>('input[type="date"]').element;
        const timeInput = wrapper.get<HTMLInputElement>('input[type="time"]').element;
        expect(dateInput.value).toBe("2024-03-05");
        expect(timeInput.value).toBe("14:07");

        await wrapper.setProps({ modelValue: new Date("2025-12-31T09:45:00") });

        expect(dateInput.value).toBe("2025-12-31");
        expect(timeInput.value).toBe("09:45");
    });
});
