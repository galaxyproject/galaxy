import { composeStories } from "@storybook/vue3-vite";
import { useStoryMount } from "@tests/vitest/stories";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import { sanitizeHtml } from "@/directives/sanitizeHtml";

import * as HistoryExportWizardStories from "./HistoryExportWizard.stories";

import HistoryExportWizard from "./HistoryExportWizard.vue";

const stories = composeStories(HistoryExportWizardStories);
const mountStory = useStoryMount();

// The stories' play functions cover what a user sees. The sanitizer
// profile isn't visible, and only the unit project can spy on the sanitizer.
describe("HistoryExportWizard.vue", () => {
    it("renders format and destination descriptions through v-sanitize-html with the links profile", async () => {
        vi.mocked(sanitizeHtml).mockClear();
        const wizard = mountStory(stories.DownloadOnly).getComponent(HistoryExportWizard);
        await flushPromises();

        const formatCalls = vi.mocked(sanitizeHtml).mock.calls;
        expect(formatCalls.length).toBeGreaterThan(0);
        expect(formatCalls.every(([, profile]) => profile === "links")).toBe(true);

        await wizard.find(".go-next-btn").trigger("click");

        const downloadCall = vi
            .mocked(sanitizeHtml)
            .mock.calls.find(([html]) => html?.includes("download it directly to your computer"));
        expect(downloadCall?.[1]).toBe("links");
        expect(wizard.find('[data-history-export-destination="download"]').text()).toContain(
            "download it directly to your computer",
        );
    });
});
