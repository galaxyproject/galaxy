import { composeStories } from "@storybook/vue3-vite";
import { createTestRouter } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import flushPromises from "flush-promises";
import { describe, expect, it } from "vitest";

import * as ToolCardStories from "./ToolCard.stories";

const stories = composeStories(ToolCardStories);
const mountStory = useStoryMount();

const SELECTORS = {
    DESCRIPTION: "span[itemprop='description']",
    OPTIONS_DROPDOWN: ".tool-dropdown",
    BACKDROP: ".portlet-backdrop",
    NEWER_VERSION_BADGE: "[data-description='newer tool version']",
    HEADER_BUTTON: "[data-description='run notifications button']",
    RUN_TOOL_BUTTON: "[data-description='run tool button']",
};

/** Mounts a story and waits for the configuration the card waits on. */
async function mountToolCard(story, options) {
    const wrapper = mountStory(story, options);
    await flushPromises();
    return wrapper;
}

describe("ToolCard", () => {
    it("marks up the tool's description", async () => {
        const wrapper = await mountToolCard(stories.LatestVersion);

        expect(wrapper.find(SELECTORS.DESCRIPTION).text()).toBe("Read Quality reports");
    });

    it("titles the tool options menu", async () => {
        const wrapper = await mountToolCard(stories.LatestVersion);

        expect(wrapper.find(SELECTORS.OPTIONS_DROPDOWN).attributes("title")).toBe("Options");
    });

    it("covers the card with a backdrop while disabled", async () => {
        const wrapper = await mountToolCard(stories.WithRunButton);
        expect(wrapper.findAll(SELECTORS.BACKDROP)).toHaveLength(0);

        await wrapper.find(SELECTORS.RUN_TOOL_BUTTON).trigger("click");

        expect(wrapper.findAll(SELECTORS.BACKDROP)).toHaveLength(1);
    });

    it("navigates to the latest version from the newer version badge", async () => {
        const router = createTestRouter();
        const wrapper = await mountToolCard(stories.NewerVersionAvailable, { router });

        await wrapper.find(SELECTORS.NEWER_VERSION_BADGE).trigger("click");
        await flushPromises();

        expect(router.currentRoute.value.fullPath).toBe(
            "/?tool_id=toolshed.g2.bx.psu.edu%2Frepos%2Fdevteam%2Ffastqc%2Ffastqc%2F0.73%2Bgalaxy0&version=latest",
        );
    });

    it("offers a single focusable toggle for each tool menu", async () => {
        const wrapper = await mountToolCard(stories.LatestVersion);
        for (const menu of [".tool-dropdown", ".tool-versions"]) {
            const toggle = wrapper.get(`${menu} button.dropdown-toggle`);
            expect(toggle.find("button, a, [tabindex]").exists()).toBe(false);
            expect(toggle.attributes("aria-label")).toBeTruthy();
            await toggle.trigger("keydown", { key: "ArrowDown" });
            await flushPromises();
            expect(toggle.attributes("aria-expanded")).toBe("true");
            await toggle.trigger("keydown", { key: "Escape" });
        }
    });

    it("renders header buttons inside the tool button group", async () => {
        const wrapper = await mountToolCard(stories.WithRunButton);

        const group = wrapper.get(".tool-card-buttons");
        expect(group.find(SELECTORS.HEADER_BUTTON).exists()).toBe(true);
        expect(group.find(SELECTORS.OPTIONS_DROPDOWN).exists()).toBe(true);
    });
});
