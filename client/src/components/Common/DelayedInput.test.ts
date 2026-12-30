import { composeStories } from "@storybook/vue3-vite";
import { useStoryMount } from "@tests/vitest/stories";
import { describe, expect, it } from "vitest";

import * as DelayedInputStories from "./DelayedInput.stories";

import DelayedInput from "./DelayedInput.vue";

const stories = composeStories(DelayedInputStories);
const mountStory = useStoryMount();

describe("DelayedInput.vue", () => {
    // The ClearsSearch play covers the emptied field and its focus.
    it("reports the cleared search to its parent at once", async () => {
        const input = mountStory(stories.WithQuery).getComponent(DelayedInput);

        await input.get("button.search-clear").trigger("click");

        expect(input.emitted("update:modelValue")?.at(-1)).toEqual([""]);
        expect(input.emitted("change")?.at(-1)).toEqual([""]);
    });
});
