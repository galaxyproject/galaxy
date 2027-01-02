import { createTestingPinia, type TestingOptions } from "@pinia/testing";
import { setProjectAnnotations } from "@storybook/vue3-vite";
import { mount, type MountingOptions, type VueWrapper } from "@vue/test-utils";
import type { MswParameter } from "msw-storybook-addon/csf3";
import { afterEach, vi } from "vitest";
import type { FunctionalComponent } from "vue";
import type { Router } from "vue-router";

import { useServerMock } from "@/api/client/__mocks__";
import { appHandlers } from "@/api/client/__mocks__/http";

import { getLocalVue } from "./helpers";

// As in Storybook's preview, so composeStories() merges a story's own handlers with these
// by name. The rest of the preview is for the browser and doesn't apply to unit tests.
setProjectAnnotations({ parameters: { msw: { handlers: appHandlers } } });

/** A story from `composeStories()`: a functional component carrying the story's parameters. */
type ComposedStory = FunctionalComponent & { parameters?: { msw?: MswParameter } };

/** Any story from `composeStories(Stories)`, for helpers that mount one of several. */
export type StoryOf<Stories> = Stories[keyof Stories];

/** `mount()` options that make sense for a story, which sets up everything else itself. */
export interface StoryMountOptions {
    /** Attach to a real DOM parent for visibility/focus checks. */
    attachTo?: MountingOptions<unknown>["attachTo"];
    /** Props on top of the story's args. */
    props?: Record<string, unknown>;
    /** Components to stub, by name. */
    stubs?: Record<string, unknown>;
    /** A router with the routes the test needs, used instead of the default one. */
    router?: Router;
    /** Testing pinia options. Actions run by default, as they do in the story. */
    pinia?: Partial<TestingOptions>;
    /** Wrap plugin-localized text (`v-localize`, `l()`) as `test_localized<...>`, for `toBeLocalizationOf`. */
    instrumentLocalization?: boolean;
}

function storyHandlers({ parameters }: ComposedStory) {
    const msw = parameters?.msw ?? [];
    return Object.values(Array.isArray(msw) ? msw : (msw.handlers ?? [])).flat();
}

/**
 * Mounts composed Storybook stories in a unit test: the app-wide handlers plus the
 * story's own answer the API, and each mount gets a fresh testing pinia whose actions
 * run. The story's loaders, `beforeEach` and play don't run. Mounts are unmounted after
 * each test. Call at module level, as it registers the mock server's lifecycle hooks.
 */
export function useStoryMount() {
    const { server } = useServerMock();
    const mounted: VueWrapper[] = [];
    afterEach(() => mounted.splice(0).forEach((wrapper) => wrapper.unmount()));
    return function mountStory(
        story: ComposedStory,
        { pinia, instrumentLocalization, ...options }: StoryMountOptions = {},
    ) {
        server.use(...storyHandlers(story));
        const wrapper = mount(story, {
            ...options,
            global: getLocalVue(instrumentLocalization),
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false, ...pinia }),
        });
        mounted.push(wrapper);
        return wrapper;
    };
}
