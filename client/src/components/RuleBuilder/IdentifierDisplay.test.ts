import { composeStories } from "@storybook/vue3-vite";
import { useStoryMount } from "@tests/vitest/stories";
import { describe, expect, it, vi } from "vitest";

import * as IdentifierDisplayStories from "./IdentifierDisplay.stories";

const stories = composeStories(IdentifierDisplayStories);
const mountStory = useStoryMount();

describe("IdentifierDisplay", () => {
    // The rule builder highlights a mapping's columns while the pointer is over it.
    it("passes mouseenter and mouseleave on to the parent", async () => {
        const { onMouseenter, onMouseleave } = IdentifierDisplayStories.default.args;
        vi.mocked(onMouseenter).mockClear();
        vi.mocked(onMouseleave).mockClear();
        const wrapper = mountStory(stories.SampleIdentifiers);

        await wrapper.get("li").trigger("mouseenter");
        await wrapper.get("li").trigger("mouseleave");

        expect(onMouseenter).toHaveBeenCalledTimes(1);
        expect(onMouseleave).toHaveBeenCalledTimes(1);
    });
});
