import { composeStories } from "@storybook/vue3-vite";
import { useStoryMount } from "@tests/vitest/stories";
import { describe, expect, it } from "vitest";

import * as UploadFileRowStories from "./UploadFileRow.stories";

import CopyToClipboard from "@/components/CopyToClipboard.vue";

const { LinkQueued, ShowsCompositeParts } = composeStories(UploadFileRowStories);
const mountStory = useStoryMount();

const LINK = "https://zenodo.org/records/582600/files/mutant_R1.fastq";

describe("UploadFileRow", () => {
    it.each([
        { upload: "a single file", story: LinkQueued, clickable: false },
        { upload: "a composite dataset", story: ShowsCompositeParts, clickable: true },
    ])("makes the row for $upload clickable: $clickable", ({ story, clickable }) => {
        expect(mountStory(story).find(".g-card-click-target").exists()).toBe(clickable);
    });
});

describe("UploadFileRow source URL", () => {
    it("offers to copy the source URL", () => {
        const wrapper = mountStory(LinkQueued);

        const copyIcon = wrapper.findComponent(CopyToClipboard);
        expect(copyIcon.exists()).toBe(true);
        expect(copyIcon.props("text")).toBe(LINK);
    });
});
