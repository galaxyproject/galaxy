import "@/composables/__mocks__/filter";

import { createTestingPinia } from "@pinia/testing";
import { composeStories } from "@storybook/vue3-vite";
import { emittedArg, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import { mount } from "@vue/test-utils";
import { describe, expect, it, onTestFinished, vi } from "vitest";

import * as FormSelectionStories from "./FormSelection.stories";

import FormSelect from "./FormSelect.vue";
import FormSelection from "./FormSelection.vue";

const stories = composeStories(FormSelectionStories);
const mountStory = useStoryMount();

/** Mounts a story, whose harness passes every emitted value back as `modelValue`, as a v-model parent does. */
function mountFormSelection(story) {
    return mountStory(story).getComponent(FormSelection);
}

/** vue-multiselect renders its option list only while open, and picking a single option closes it. */
async function openMultiselect(wrapper) {
    if (!wrapper.find(".multiselect__content-wrapper").exists()) {
        await wrapper.find(".multiselect__select").trigger("mousedown");
    }
}

async function selectedLabels(wrapper) {
    await openMultiselect(wrapper);
    return wrapper.findAll(".multiselect__option--selected").map((option) => option.text());
}

async function clickOption(wrapper, label) {
    await openMultiselect(wrapper);
    const option = wrapper.findAll(".multiselect__option").find((candidate) => candidate.text() === label);
    if (!option) {
        throw new Error(`No option labelled "${label}".`);
    }
    await option.trigger("click");
}

describe("FormSelect", () => {
    describe("single select", () => {
        it("selects the first option when a required select has no value", async () => {
            // A plain mount, without the story's harness, so the select is seen before its parent passes the value back.
            const wrapper = mount(FormSelection, {
                global: getLocalVue(),
                props: stories.Required.args,
            });
            onTestFinished(() => wrapper.unmount());

            expect(emittedArg(wrapper, "update:modelValue")).toBe("hg38");
            expect(await selectedLabels(wrapper)).toEqual([]);

            await wrapper.setProps({ modelValue: "hg38" });

            expect(await selectedLabels(wrapper)).toEqual(["Human (hg38)"]);
        });

        it("selects 'Nothing selected' without emitting while an optional select has no value", async () => {
            const wrapper = mountFormSelection(stories.Optional);

            expect(await selectedLabels(wrapper)).toEqual(["Nothing selected"]);
            expect(wrapper.emitted("update:modelValue")).toBeUndefined();
        });

        it("emits null when an optional select is cleared by picking 'Nothing selected'", async () => {
            const wrapper = mountFormSelection(stories.OptionalSelected);
            expect(await selectedLabels(wrapper)).toEqual(["Human (hg38)"]);

            await clickOption(wrapper, "Nothing selected");

            expect(emittedArg(wrapper, "update:modelValue")).toBe(null);
        });
    });

    describe("multi-select", () => {
        it("emits null when a required multi-select is fully cleared", async () => {
            const wrapper = mountFormSelection(stories.MultipleRequired);
            expect(await selectedLabels(wrapper)).toEqual(["Human (hg38)"]);

            await clickOption(wrapper, "Human (hg38)");

            expect(emittedArg(wrapper, "update:modelValue")).toBe(null);
        });

        it("emits the remaining values as options are deselected, null once none are left, and reselects", async () => {
            const wrapper = mountFormSelection(stories.MultipleOptional);
            expect(await selectedLabels(wrapper)).toEqual(["Human (hg38)", "Unspecified", "Custom build 99"]);

            await clickOption(wrapper, "Human (hg38)");
            expect(emittedArg(wrapper, "update:modelValue")).toEqual(["", 99]);

            await clickOption(wrapper, "Unspecified");
            expect(emittedArg(wrapper, "update:modelValue", 1)).toEqual([99]);

            await clickOption(wrapper, "Custom build 99");
            expect(emittedArg(wrapper, "update:modelValue", 2)).toBe(null);

            await clickOption(wrapper, "Human (hg38)");
            expect(emittedArg(wrapper, "update:modelValue", 3)).toEqual(["hg38"]);
        });
    });
});

describe("FormSelect numeric values", () => {
    // Dataset column metadata arrives as integers. A prop type warning would fail this test.
    it("selects and emits a number", async () => {
        const wrapper = mount(FormSelect, {
            global: withPlugins(getLocalVue(), createTestingPinia({ createSpy: vi.fn })),
            props: {
                options: [1, 2, 3].map((column) => ({ label: `Column ${column}`, value: column })),
                modelValue: 2,
            },
        });
        expect(wrapper.find(".multiselect__single").text()).toBe("Column 2");
        await openMultiselect(wrapper);
        await wrapper.findAll(".multiselect__option")[2].trigger("click");
        expect(emittedArg(wrapper, "update:modelValue")).toBe(3);
    });
});

describe("FormSelect accessible names", () => {
    it("does not name the search input after its id", () => {
        const wrapper = mountFormSelection(stories.Required);
        const input = wrapper.find("input.multiselect__input");
        expect(input.exists()).toBe(true);
        expect(input.attributes("aria-label")).toBeUndefined();
    });

    it("gives each instance its own default id", () => {
        // FormSelection passes its own id, so mount FormSelect itself to reach the default
        const options = [{ label: "label_1", value: "value_1" }];
        const ids = [0, 1].map(() => {
            const wrapper = mount(FormSelect, { global: getLocalVue(true), props: { options } });
            onTestFinished(() => wrapper.unmount());
            return wrapper.find("input.multiselect__input").attributes("id");
        });
        expect(ids[0]).toMatch(/^form-select-/);
        expect(ids[0]).not.toBe(ids[1]);
    });
});
