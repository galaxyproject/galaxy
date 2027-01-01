import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";
import { h } from "vue";

import FormNumber from "./FormNumber.vue";

const localVue = getLocalVue();

describe("FormNumber", () => {
    const mountFormNumber = async (props) =>
        await mount(FormNumber, {
            props: props,
            global: localVue,
        });

    const getInput = async (wrapper) => await wrapper.find("input[type='number']");
    const getInputRange = async (wrapper) => await wrapper.find("input[type='range']");
    const getAlert = async (wrapper) => await wrapper.find(".alert");
    const lastEmittedValue = (wrapper) => wrapper.emitted("update:modelValue").at(-1);

    it("renders a number input with appropriate type", async () => {
        const wrapperFloat = await mountFormNumber({ modelValue: 1, type: "float" });
        const inputFloat = await getInput(wrapperFloat);
        expect(inputFloat.exists()).toBe(true);
        wrapperFloat.unmount();

        const wrapperInteger = await mountFormNumber({ modelValue: 1, type: "integer" });
        const inputInteger = await getInput(wrapperInteger);
        expect(inputInteger.exists()).toBe(true);
        wrapperInteger.unmount();
    });

    it("renders a range input only when both min and max are defined and max > min", async () => {
        const assertRange = async (props, shouldExist) => {
            const wrapper = await mountFormNumber(props);

            const inputRange = await getInputRange(wrapper);
            expect(inputRange.exists()).toBe(shouldExist);
            wrapper.unmount();
        };

        const props = { modelValue: 50, type: "float" };
        // if min or max is not defined, range shouldn't be rendered
        await assertRange(props, false);
        props.min = 1;
        await assertRange(props, false);
        props.max = 100;
        await assertRange(props, true);
        // test usecase: range should be rendered on 0
        props.min = 0;
        await assertRange(props, true);
        // test usecase: if max < min range shouldn't be rendered
        props.max = -100;
        await assertRange(props, false);
    });

    it("names the slider, which the field's label doesn't reach", async () => {
        const wrapper = await mountFormNumber({ id: "cutoff", modelValue: 5, type: "integer", min: 0, max: 10 });
        const slider = await getInputRange(wrapper);
        expect(slider.attributes("aria-label")).toBe("Slider");
        expect(slider.attributes("id")).not.toBe("cutoff");
        wrapper.unmount();
    });

    it("shows an alert when the entered value is outside the defined min/max range", async () => {
        const checkOutOfRangeAlert = async (number) => {
            const props = { modelValue: 50, type: "float", min: 10, max: 100 };
            const wrapper = await mountFormNumber(props);
            const input = await getInput(wrapper);
            await input.setValue(number);
            await input.trigger("change");
            const alert = await getAlert(wrapper);
            expect(alert.exists()).toBeTruthy();
            expect(alert.text().includes(`${number} is out`)).toBeTruthy();
            wrapper.unmount();
        };

        const numberBiggerThanRange = [110, Number.MAX_VALUE];
        const numberSmallerThanRange = [1, 0, -1, Number.MIN_VALUE];

        //alert should be shown
        for (const value of numberSmallerThanRange) {
            await checkOutOfRangeAlert(value);
        }
        for (const value of numberBiggerThanRange) {
            await checkOutOfRangeAlert(value);
        }
    });

    it("counts the clamp alert down on a progress bar", async () => {
        vi.useFakeTimers();
        try {
            const wrapper = await mountFormNumber({ modelValue: 50, type: "float", min: 10, max: 100 });
            const input = await getInput(wrapper);
            await input.setValue(110);
            await input.trigger("change");

            const bar = () => wrapper.find('[role="progressbar"]');
            expect(bar().attributes("aria-valuemax")).toBe("4");
            expect(bar().attributes("aria-valuenow")).toBe("4");

            vi.advanceTimersByTime(1000);
            await flushPromises();
            expect(bar().attributes("aria-valuenow")).toBe("3");

            // each tick schedules the next one after a render, so step second by second
            for (let second = 0; second < 3; second++) {
                vi.advanceTimersByTime(1000);
                await flushPromises();
            }
            expect(bar().exists()).toBe(false);
            wrapper.unmount();
        } finally {
            vi.useRealTimers();
        }
    });

    it("warns about and corrects values beyond a single defined bound", async () => {
        const checkSingleBound = async (props, number, expectedAlert, expectedValue) => {
            const wrapper = await mountFormNumber({ modelValue: "", type: "integer", ...props });
            const input = await getInput(wrapper);
            await input.setValue(number);
            await input.trigger("change");
            const alert = await getAlert(wrapper);
            expect(alert.text()).toContain(expectedAlert);
            expect(lastEmittedValue(wrapper)).toEqual([expectedValue]);
            expect((await getInputRange(wrapper)).exists()).toBe(false);
            wrapper.unmount();
        };

        await checkSingleBound({ min: null, max: 5 }, 7, "7 is out of range! (7 > 5)", 5);
        await checkSingleBound({ min: 5, max: null }, 3, "3 is out of range! (3 < 5)", 5);
    });

    it("lets a bounded field be cleared without snapping to a bound", async () => {
        // Required fields are left empty too; the form's required-value check reports them instead.
        for (const optional of [true, false]) {
            const wrapper = await mountFormNumber({ modelValue: 3, type: "integer", optional, min: 1, max: 5 });
            const input = await getInput(wrapper);
            await input.setValue("");
            await input.trigger("change");
            expect((await getAlert(wrapper)).exists()).toBe(false);
            expect(lastEmittedValue(wrapper)).toEqual([""]);
            wrapper.unmount();
        }
    });

    it("shows a validation alert when entering a decimal for integer type", async () => {
        const checkFractionsAlert = async (key) => {
            const wrapper = await mountFormNumber(props);
            const input = await getInput(wrapper);

            await input.trigger("keypress", {
                key: key,
            });

            await flushPromises();

            const alert = await getAlert(wrapper);
            expect(alert.exists()).toBeTruthy();
            wrapper.unmount();
        };

        const props = { modelValue: 50, type: "integer", min: 10, max: 100 };
        const keys = ["."];

        for (const key of keys) {
            await checkFractionsAlert(key);
        }
    });

    it("blocks '.' for integer type", async () => {
        const integerWrapper = await mountFormNumber({ modelValue: "", type: "integer" });
        const integerInput = await getInput(integerWrapper);

        const preventDefaultInteger = vi.fn();
        await integerInput.trigger("keypress", {
            key: ".",
            preventDefault: preventDefaultInteger,
        });

        expect(preventDefaultInteger).toHaveBeenCalled();
        integerWrapper.unmount();
    });

    it("allows '.' for float type", async () => {
        const floatWrapper = await mountFormNumber({ modelValue: "", type: "float" });
        const floatInput = await getInput(floatWrapper);

        const preventDefaultFloat = vi.fn();
        await floatInput.trigger("keypress", {
            key: ".",
            preventDefault: preventDefaultFloat,
        });

        expect(preventDefaultFloat).not.toHaveBeenCalled();
        floatWrapper.unmount();
    });

    it("allows typing '-' when negative numbers are permitted", async () => {
        const props = { modelValue: "", type: "float" };
        const wrapper = await mountFormNumber(props);
        const input = await getInput(wrapper);

        const preventDefault = vi.fn();
        await input.trigger("keypress", {
            key: "-",
            preventDefault,
        });

        expect(preventDefault).not.toHaveBeenCalled();
        wrapper.unmount();
    });

    it("blocks typing '-' when min is non-negative", async () => {
        const props = { modelValue: "", type: "float", min: 0, max: 100 };
        const wrapper = await mountFormNumber(props);
        const input = await getInput(wrapper);

        const preventDefault = vi.fn();
        await input.trigger("keypress", {
            key: "-",
            preventDefault,
        });

        expect(preventDefault).toHaveBeenCalled();
        wrapper.unmount();
    });

    it("computes the correct step value based on float precision", async () => {
        const expectStep = async (value, expectedStep) => {
            const props = { modelValue: value, type: "float", min: 0, max: 1 };
            const wrapper = await mountFormNumber(props);
            expect(wrapper.vm.step).toBe(expectedStep);
        };

        //minimum step 0.1 - maximum step 0.001
        const testValues = [
            { value: undefined, step: 0.1 },
            { value: "", step: 0.1 },
            { value: 0, step: 0.1 },
            { value: 0.5, step: 0.1 },
            { value: 0.55, step: 0.01 },
            { value: 0.555, step: 0.001 },
            { value: 0.5555, step: 0.001 },
            { value: 25e-100, step: 0.001 },
        ];
        for (let index = 0; index < testValues.length; index++) {
            expectStep(testValues[index].value, testValues[index].step);
        }
    });

    it.each([
        ["above max", { modelValue: 10, type: "integer", min: 1, max: 5 }, "10 is out of range! (10 > 5)"],
        ["below min", { modelValue: -2, type: "integer", min: 1, max: 5 }, "-2 is out of range! (-2 < 1)"],
        ["below min-only bound", { modelValue: 3, type: "integer", min: 5, max: null }, "3 is out of range! (3 < 5)"],
        ["above max-only bound", { modelValue: 7, type: "integer", min: null, max: 5 }, "7 is out of range! (7 > 5)"],
        ["0 below min", { modelValue: 0, type: "integer", min: 1, max: 5 }, "0 is out of range! (0 < 1)"],
        ["float above max", { modelValue: 3.5, type: "float", min: 0.5, max: 2.5 }, "3.5 is out of range! (3.5 > 2.5)"],
        ["above equal bounds", { modelValue: 7, type: "integer", min: 5, max: 5 }, "7 is out of range! (7 > 5)"],
        ["below equal bounds", { modelValue: 3, type: "integer", min: 5, max: 5 }, "3 is out of range! (3 < 5)"],
    ])("shows a persistent warning on mount without clamping when %s", async (_label, props, expectedMessage) => {
        vi.useFakeTimers();
        try {
            const wrapper = await mountFormNumber(props);
            const input = await getInput(wrapper);

            expect(input.element.value).toBe(String(props.modelValue));
            expect(wrapper.emitted("update:modelValue")).toBeUndefined();

            const alerts = wrapper.findAll(".alert");
            expect(alerts).toHaveLength(1);
            expect(alerts[0].classes()).toContain("alert-warning");
            expect(alerts[0].text()).toContain(expectedMessage);
            expect(wrapper.find('[role="progressbar"]').exists()).toBe(false);

            vi.advanceTimersByTime(10000);
            await flushPromises();

            const persistedAlert = await getAlert(wrapper);
            expect(persistedAlert.exists()).toBe(true);
            expect(persistedAlert.text()).toContain(expectedMessage);
            expect(wrapper.emitted("update:modelValue")).toBeUndefined();
            wrapper.unmount();
        } finally {
            vi.useRealTimers();
        }
    });

    it.each([
        ["0 within bounds", { modelValue: 0, type: "integer", min: 0, max: 5 }],
        ["equal bounds matching value", { modelValue: 5, type: "integer", min: 5, max: 5 }],
        ["empty string", { modelValue: "", type: "integer", min: 1, max: 5 }],
        ["null", { modelValue: null, type: "integer", min: 1, max: 5 }],
        ["undefined", { modelValue: undefined, type: "integer", min: 1, max: 5 }],
        [
            "workflow parameter expression",
            { modelValue: "${foo}", type: "integer", min: 1, max: 5, workflowBuildingMode: true },
        ],
        ["non-numeric string", { modelValue: "abc", type: "float", min: 1, max: 5, workflowBuildingMode: true }],
        ["inverted bounds with value inside", { modelValue: 3, type: "integer", min: 5, max: 1 }],
        ["inverted bounds with value outside", { modelValue: 7, type: "integer", min: 5, max: 1 }],
    ])("does not show a load warning for %s", async (_label, props) => {
        const wrapper = await mountFormNumber(props);
        expect((await getAlert(wrapper)).exists()).toBe(false);
        expect(wrapper.emitted("update:modelValue")).toBeUndefined();
        wrapper.unmount();
    });

    it("clears the persistent warning when modelValue or bounds become valid", async () => {
        const wrapper = await mountFormNumber({ modelValue: 10, type: "integer", min: 1, max: 5 });
        expect((await getAlert(wrapper)).text()).toContain("10 is out of range! (10 > 5)");

        await wrapper.setProps({ modelValue: 3 });
        expect((await getAlert(wrapper)).exists()).toBe(false);

        await wrapper.setProps({ max: 2 });
        expect((await getAlert(wrapper)).text()).toContain("3 is out of range! (3 > 2)");
        expect(wrapper.emitted("update:modelValue")).toBeUndefined();

        await wrapper.setProps({ max: 10 });
        expect((await getAlert(wrapper)).exists()).toBe(false);
        wrapper.unmount();
    });

    it("does not render duplicate alerts when @change clamps an already out-of-range value", async () => {
        const wrapper = await mountFormNumber({ modelValue: 10, type: "integer", min: 1, max: 5 });
        expect(wrapper.findAll(".alert")).toHaveLength(1);

        const input = await getInput(wrapper);
        await input.trigger("change");

        const alerts = wrapper.findAll(".alert");
        expect(alerts).toHaveLength(1);
        expect(alerts[0].text()).toContain("10 is out of range! (10 > 5)");
        expect(lastEmittedValue(wrapper)).toEqual([5]);
        wrapper.unmount();
    });

    it("suppresses the out-of-range warning while typing and restores it on blur if still out of range", async () => {
        const wrapper = await mount(
            {
                data: () => ({ value: 50 }),
                render() {
                    return h(FormNumber, {
                        modelValue: this.value,
                        type: "integer",
                        min: 10,
                        max: 100,
                        "onUpdate:modelValue": (val) => {
                            this.value = val;
                        },
                    });
                },
            },
            { global: localVue },
        );
        const input = await getInput(wrapper);

        input.element.value = "";
        await input.trigger("input");
        expect((await getAlert(wrapper)).exists()).toBe(false);

        input.element.value = "1";
        await input.trigger("input");
        expect(wrapper.vm.value).toBe("1");
        expect((await getAlert(wrapper)).exists()).toBe(false);

        await input.trigger("blur");
        const alertAfterBlur = await getAlert(wrapper);
        expect(alertAfterBlur.exists()).toBe(true);
        expect(alertAfterBlur.classes()).toContain("alert-warning");
        expect(alertAfterBlur.text()).toContain("1 is out of range! (1 < 10)");

        input.element.value = "15";
        await input.trigger("input");
        expect((await getAlert(wrapper)).exists()).toBe(false);

        await input.trigger("change");
        expect(wrapper.vm.value).toBe("15");
        expect((await getAlert(wrapper)).exists()).toBe(false);
        wrapper.unmount();
    });

    it("leaves the value untouched on change when bounds are inverted", async () => {
        const wrapper = await mountFormNumber({ modelValue: 7, type: "integer", min: 10, max: 5 });
        const input = await getInput(wrapper);

        await input.trigger("change");

        expect(wrapper.emitted("update:modelValue")).toBeUndefined();
        expect((await getAlert(wrapper)).exists()).toBe(false);
        wrapper.unmount();
    });
});
