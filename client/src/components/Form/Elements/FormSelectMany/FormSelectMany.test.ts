import "./worker/__mocks__/selectMany";

import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, nth } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import type { SelectOption, SelectValue } from "./worker/selectMany";

import FormSelectMany from "./FormSelectMany.vue";

const pinia = createTestingPinia({ createSpy: vi.fn });
const localVue = getLocalVue();

vi.mock("@/components/Form/Elements/FormSelectMany/worker/selectMany");

function mountSelectMany(props: Partial<InstanceType<typeof FormSelectMany>["$props"]>) {
    return mount(FormSelectMany as any, {
        props: { options: [], modelValue: [], ...props },
        pinia,
        global: localVue,
    });
}

const selectors = {
    unselectedOptions: ".options-list.unselected .option-button",
    unselectedHighlighted: ".options-list.unselected > .option-row.highlighted .option-button",
    selectedOptions: ".options-list:not(.unselected) .option-button",
    selectedHighlighted: ".options-list:not(.unselected) > .option-row.highlighted .option-button",
    selectAll: ".selection-button.select",
    deselectAll: ".selection-button.deselect",
    selectedCount: ".selected-count",
    unselectedCount: ".unselected-count",
    search: "input[type=search]",
    caseSensitivity: ".toggle-button.case-sensitivity",
    useRegex: ".toggle-button.use-regex",
} as const;

function generateOptionsFromArrays(matrix: Array<Array<string>>): SelectOption[] {
    const combineTwo = (a: string[], b: string[]) => {
        const combined = [] as string[];

        a.forEach((aValue) => {
            b.forEach((bValue) => {
                combined.push(`${aValue}${bValue}`);
            });
        });

        return combined;
    };

    const combined = matrix.reduce((accumulator, current) => combineTwo(accumulator, current), [""]);

    return combined.map((v) => ({ label: v, value: v }));
}

/** gets the latest input event value and reflects it to props */
async function emittedInput(wrapper: ReturnType<typeof mountSelectMany>) {
    const emittedEvents = wrapper.emitted("update:modelValue");

    if (!emittedEvents) {
        return undefined;
    }

    const latestValue = emittedEvents.at(-1)?.[0] as SelectValue[] | undefined;

    if (latestValue === undefined) {
        return undefined;
    }

    await wrapper.setProps({ ...wrapper.props(), modelValue: latestValue });
    return latestValue;
}

// circumvent input debounce
vi.useFakeTimers();

async function search(wrapper: ReturnType<typeof mountSelectMany>, value: string) {
    const searchInput = wrapper.find(selectors.search);
    await searchInput.setValue(value);
    vi.runAllTimers();
}

describe("FormSelectMany", () => {
    it("keeps custom label actions beside the option button", async () => {
        const wrapper = mount(FormSelectMany as any, {
            props: { options: [{ label: "Dataset", value: "dataset" }], modelValue: [] },
            slots: { "label-area": '<button class="rename" @click.stop>Rename dataset</button>' },
            pinia,
            global: localVue,
        });
        const select = wrapper.get(".option-button");
        expect(select.attributes("aria-label")).toBe("Select Dataset");
        expect(select.find(".rename").exists()).toBe(false);
        await wrapper.get(".rename").trigger("click");
        expect(wrapper.emitted("update:modelValue")).toBeUndefined();
        await select.trigger("click");
        expect(wrapper.emitted("update:modelValue")?.[0]).toEqual([["dataset"]]);
    });

    // Dataset column metadata arrives as integers. A prop type warning would fail this test.
    it("shows a single number as selected", () => {
        const wrapper = mountSelectMany({
            options: [1, 2, 3].map((column) => ({ label: `Column ${column}`, value: column })),
            modelValue: 2,
        });
        expect(wrapper.findAll(selectors.selectedOptions).map((option) => option.text())).toEqual(["Column 2"]);
    });

    it("displays all options", async () => {
        const options = generateOptionsFromArrays([["foo", "bar", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options });

        const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
        expect(unselectedOptions.length).toBe(6);

        options.forEach((option, i) => {
            expect(nth(unselectedOptions, i).text()).toBe(option.label);
        });
    });

    it("emits selected options", async () => {
        const options = generateOptionsFromArrays([["foo", "bar", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);

        const wrapper = mountSelectMany({ options });

        {
            const firstOption = nth(wrapper.findAll(selectors.unselectedOptions), 0);
            await firstOption.trigger("click");

            const emitted = await emittedInput(wrapper);
            expect(emitted).toEqual(["foo@galaxy.com"]);
        }

        {
            const firstOption = nth(wrapper.findAll(selectors.unselectedOptions), 0);
            await firstOption.trigger("click");

            const emitted = await emittedInput(wrapper);
            expect(emitted).toEqual(["foo@galaxy.com", "foo@galaxy.org"]);
        }
    });

    it("displays selected values in the selected column", async () => {
        const options = generateOptionsFromArrays([["foo", "bar", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options, modelValue: ["foo@galaxy.com", "foo@galaxy.org"] });

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(2);
            expect(nth(selectedOptions, 0).text()).toBe("foo@galaxy.com");
            expect(nth(selectedOptions, 1).text()).toBe("foo@galaxy.org");

            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            unselectedOptions.forEach((unselectedOption) => {
                expect(unselectedOption.text()).not.toBe("foo@galaxy.com");
                expect(unselectedOption.text()).not.toBe("foo@galaxy.org");
            });
        }

        const firstOption = nth(wrapper.findAll(selectors.unselectedOptions), 0);
        await firstOption.trigger("click");
        const emitted = await emittedInput(wrapper);

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(3);
            expect(nth(selectedOptions, 2).text()).toBe(nth(emitted, 2));

            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            unselectedOptions.forEach((unselectedOption) => {
                expect(unselectedOption.text()).not.toBe(nth(emitted, 2));
            });
        }
    });

    it("shows the amount of selected options", async () => {
        const options = generateOptionsFromArrays([["foo", "bar", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options, modelValue: ["foo@galaxy.com", "foo@galaxy.org"] });

        {
            const selectedCount = wrapper.find(selectors.selectedCount);
            const unselectedCount = wrapper.find(selectors.unselectedCount);

            expect(selectedCount.text()).toBe("(2)");
            expect(unselectedCount.text()).toBe("(4)");
        }

        const firstOption = nth(wrapper.findAll(selectors.unselectedOptions), 0);
        await firstOption.trigger("click");
        await emittedInput(wrapper);

        {
            const selectedCount = wrapper.find(selectors.selectedCount);
            const unselectedCount = wrapper.find(selectors.unselectedCount);

            expect(selectedCount.text()).toBe("(3)");
            expect(unselectedCount.text()).toBe("(3)");
        }
    });

    it("selects all options", async () => {
        const options = generateOptionsFromArrays([["foo", "bar", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options, modelValue: ["foo@galaxy.com", "foo@galaxy.org"] });

        const selectAllButton = wrapper.find(selectors.selectAll);
        await selectAllButton.trigger("click");
        await emittedInput(wrapper);

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);

            expect(unselectedOptions.length).toBe(0);
            expect(selectedOptions.length).toBe(6);
        }

        const deselectAllButton = wrapper.find(selectors.deselectAll);
        await deselectAllButton.trigger("click");
        await emittedInput(wrapper);

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);

            expect(unselectedOptions.length).toBe(6);
            expect(selectedOptions.length).toBe(0);
        }
    });

    it("filters options", async () => {
        const options = generateOptionsFromArrays([["foo", "BAR", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options });

        await search(wrapper, "bar");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(2);

            const unselectedCount = wrapper.find(selectors.unselectedCount);
            expect(unselectedCount.text()).toBe("(2)");
        }

        const caseSensitivityButton = wrapper.find(selectors.caseSensitivity);
        await caseSensitivityButton.trigger("click");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(0);
        }

        await search(wrapper, "BAR");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(2);
        }

        const useRegexButton = wrapper.find(selectors.useRegex);
        await useRegexButton.trigger("click");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(2);
        }

        await search(wrapper, "^[a-z]+@");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(4);
        }

        await caseSensitivityButton.trigger("click");

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(6);
        }
    });

    it("selects filtered", async () => {
        const options = generateOptionsFromArrays([["foo", "BAR", "baz"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options });

        await search(wrapper, "bar");

        const selectAllButton = wrapper.find(selectors.selectAll);
        await selectAllButton.trigger("click");
        await emittedInput(wrapper);

        await search(wrapper, "");

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(2);
        }

        await search(wrapper, ".org");

        const deselectAllButton = wrapper.find(selectors.deselectAll);
        await deselectAllButton.trigger("click");
        await emittedInput(wrapper);

        await search(wrapper, "");

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(1);
        }
    });

    it("allows for highlighting ranges", async () => {
        const options = generateOptionsFromArrays([["foo", "BAR", "baz", "bar"], ["@"], ["galaxy"], [".com", ".org"]]);
        const wrapper = mountSelectMany({ options });

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            await nth(unselectedOptions, 0).trigger("click", { shiftKey: true });
            await nth(unselectedOptions, 7).trigger("click", { shiftKey: true });

            {
                const highlightedOptions = wrapper.findAll(selectors.unselectedHighlighted);
                expect(highlightedOptions.length).toBe(8);
            }

            await nth(unselectedOptions, 1).trigger("click", { ctrlKey: true });
            await nth(unselectedOptions, 2).trigger("click", { ctrlKey: true });

            {
                const highlightedOptions = wrapper.findAll(selectors.unselectedHighlighted);
                expect(highlightedOptions.length).toBe(6);
            }
        }

        const selectAllButton = wrapper.find(selectors.selectAll);
        await selectAllButton.trigger("click");
        await emittedInput(wrapper);

        {
            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(6);

            await nth(selectedOptions, 0).trigger("click", { shiftKey: true });
            await nth(selectedOptions, 5).trigger("click", { shiftKey: true });

            {
                const highlightedOptions = wrapper.findAll(selectors.selectedHighlighted);
                expect(highlightedOptions.length).toBe(6);
            }

            await nth(selectedOptions, 2).trigger("click", { shiftKey: true, ctrlKey: true });
            await nth(selectedOptions, 5).trigger("click", { shiftKey: true, ctrlKey: true });

            {
                const highlightedOptions = wrapper.findAll(selectors.selectedHighlighted);
                expect(highlightedOptions.length).toBe(2);
            }
        }

        const deselectAllButton = wrapper.find(selectors.deselectAll);
        await deselectAllButton.trigger("click");
        await emittedInput(wrapper);

        {
            const unselectedOptions = wrapper.findAll(selectors.unselectedOptions);
            expect(unselectedOptions.length).toBe(4);

            const selectedOptions = wrapper.findAll(selectors.selectedOptions);
            expect(selectedOptions.length).toBe(4);
        }
    });
});
