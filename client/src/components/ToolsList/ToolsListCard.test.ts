import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";
import { nextTick } from "vue";

import { sanitizeHtml } from "@/directives/sanitizeHtml";
import { useToolStore } from "@/stores/toolStore";
import { useUserStore } from "@/stores/userStore";

import ToolsListCard from "./ToolsListCard.vue";

vi.mock("./useToolsListCardActions", () => ({
    useToolsListCardActions: () => ({
        favoriteToolAction: {
            label: "Favorite Tool",
            title: "Add to Favorites",
            handler: vi.fn(),
        },
        toolsListCardPrimaryActions: [],
        toolsListCardSecondaryActions: [],
        openUploadIfNeeded: vi.fn(),
    }),
}));

const localVue = getLocalVue();

function mountCard(options?: {
    attachTo?: HTMLElement;
    currentUser?: any;
    favorites?: { tools: string[]; tags: string[]; edam_operations: string[]; edam_topics: string[] };
    propsData?: Record<string, unknown>;
}) {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    const toolStore = useToolStore();
    const userStore = useUserStore();
    // userStore is a setup-syntax store, so @pinia/testing's automatic action
    // spying (which relies on the options-API `actions` map) doesn't apply --
    // spy on the actions this file asserts against explicitly.
    vi.spyOn(userStore, "removeFavoriteTag");
    vi.spyOn(userStore, "addFavoriteTag");
    toolStore.toolSections = {
        "ontology:edam_operations": {
            operation_2409: {
                model_class: "ToolSection",
                id: "operation_2409",
                name: "Data handling",
                tools: ["__FILTER_FAILED_DATASETS__"],
            },
        },
        "ontology:edam_topics": {
            topic_0091: {
                model_class: "ToolSection",
                id: "topic_0091",
                name: "Data formats",
                tools: ["__FILTER_FAILED_DATASETS__"],
            },
        },
    };
    userStore.currentUser =
        options?.currentUser ??
        ({
            id: "anonymous",
            isAnonymous: true,
        } as any);
    userStore.currentPreferences = {
        favorites: options?.favorites ?? { tools: [], tags: [], edam_operations: [], edam_topics: [] },
    };

    return {
        pinia,
        wrapper: mount(ToolsListCard as object, {
            attachTo: options?.attachTo,
            localVue,
            pinia,
            propsData: {
                id: "__FILTER_FAILED_DATASETS__",
                name: "Filter failed",
                edamOperations: ["operation_2409"],
                edamTopics: ["topic_0091"],
                toolTags: ["collection_ops", "data_cleanup"],
                workflowCompatible: true,
                local: true,
                fetching: false,
                ...options?.propsData,
            },
        }),
    };
}

describe("ToolsListCard", () => {
    it("puts the tool in a heading one level below the page's", () => {
        const { wrapper } = mountCard();
        expect(wrapper.findAll("h1, h2, h3, h4").map((heading) => heading.element.tagName)).toEqual(["H2"]);
    });

    it("renders Markdown tool help", async () => {
        const { wrapper } = mountCard({
            propsData: {
                help: "**Important** tool help",
                helpFormat: "markdown",
            },
        });

        await wrapper.find('[data-description="tools list toggle tool help"]').trigger("click");

        const help = wrapper.find('[data-description="tools list tool help"]');
        expect(help.find("strong").text()).toBe("Important");
        expect(help.text()).not.toContain("**Important**");
    });

    it("serves relative help images from the tool's help images", async () => {
        const { wrapper } = mountCard({
            propsData: { help: "![a](a.png)", helpFormat: "markdown", version: "1.0.0" },
        });

        await wrapper.find('[data-description="tools list toggle tool help"]').trigger("click");

        const src = wrapper.find('[data-description="tools list tool help"] img').attributes("src");
        expect(src).toBe("/api/tools/__FILTER_FAILED_DATASETS__/help_image?path=a.png&tool_version=1.0.0");
    });

    it("names the icon-only button that opens the version popover", () => {
        const { wrapper } = mountCard({ propsData: { version: "1.0.0" } });

        expect(wrapper.find("#tools-list-__FILTER_FAILED_DATASETS__").attributes("aria-label")).toBe("Tool info");
    });

    it("keeps the version popover open when its keyboard-focused button is activated", async () => {
        const mountPoint = document.createElement("div");
        document.body.appendChild(mountPoint);
        const { wrapper } = mountCard({ attachTo: mountPoint, propsData: { version: "1.0.0" } });
        await nextTick();
        await nextTick();
        const button = wrapper.find("#tools-list-__FILTER_FAILED_DATASETS__");
        // Other tests leave relocated popovers in the body, so find this card's one through its trigger.
        const popover = document.getElementById(button.attributes("aria-describedby")!)!;
        const isShown = () => popover.style.display !== "none";

        (button.element as HTMLElement).focus();
        await nextTick();
        expect(isShown()).toBe(true);

        await button.trigger("click");
        expect(isShown()).toBe(true);

        wrapper.unmount();
        document.body.innerHTML = "";
    });

    it("renders tool tags and emits an exact tag filter when a tag is clicked", async () => {
        const { wrapper } = mountCard();

        const tags = wrapper.findAll(".curated-tag");
        expect(tags).toHaveLength(2);
        expect(tags.at(0)?.text()).toContain("collection_ops");
        expect(tags.at(1)?.text()).toContain("data_cleanup");

        await tags.at(0)?.find(".g-link").trigger("click");

        expect(wrapper.emitted("apply-filter")).toEqual([["tag", "collection_ops"]]);
    });

    const SIGNED_IN_USER = {
        id: "user-id",
        username: "test-user",
        email: "test@example.org",
        isAnonymous: false,
    } as any;

    it("adds and removes favorite tags for signed-in users", async () => {
        const { wrapper } = mountCard({
            currentUser: SIGNED_IN_USER,
            favorites: { tools: [], tags: ["collection_ops"], edam_operations: ["operation_2409"], edam_topics: [] },
        });
        const userStore = useUserStore();

        const favoriteButtons = wrapper.findAll(".inline-tag-button");
        await favoriteButtons.at(0)?.trigger("click");
        await favoriteButtons.at(1)?.trigger("click");

        expect(userStore.removeFavoriteTag).toHaveBeenCalledWith("collection_ops");
        expect(userStore.addFavoriteTag).toHaveBeenCalledWith("data_cleanup");
    });

    // EDAM operations and topics share their entire dispatch path (`useToolsListCardActions`),
    // so verify one button per dispatch target with a parameterized test rather
    // than repeating the setup.
    it.each([
        {
            label: "EDAM operations",
            favorites: { tools: [], tags: [], edam_operations: ["operation_2409"], edam_topics: [] },
            selector: ".inline-ontology-button",
            visibleSectionLabel: "Data handling",
            action: "removeFavoriteEdamOperation" as const,
            actionArg: "operation_2409",
        },
        {
            label: "EDAM topics",
            favorites: { tools: [], tags: [], edam_operations: [], edam_topics: ["topic_0091"] },
            selector: '[data-description="favorite-edam-topic-button"]',
            visibleSectionLabel: "Data formats",
            action: "removeFavoriteEdamTopic" as const,
            actionArg: "topic_0091",
        },
    ])(
        "removes a favorite $label entry for signed-in users",
        async ({ favorites, selector, visibleSectionLabel, action, actionArg }) => {
            const { wrapper } = mountCard({ currentUser: SIGNED_IN_USER, favorites });
            const userStore = useUserStore() as any;
            expect(wrapper.text()).toContain(visibleSectionLabel);
            await wrapper.find(selector).trigger("click");
            expect(userStore[action]).toHaveBeenCalledWith(actionArg);
        },
    );

    it("shows a login affordance for anonymous users", async () => {
        const { wrapper } = mountCard();

        const favoriteButton = wrapper.find(".inline-tag-button");
        expect(favoriteButton.attributes("aria-disabled")).toBe("true");
        expect(favoriteButton.attributes("title")).toBe("Login or Register to Favorite Tags");

        const ontologyButton = wrapper.find(".inline-ontology-button");
        expect(ontologyButton.attributes("aria-disabled")).toBe("true");
        expect(ontologyButton.attributes("title")).toBe("Login or Register to Favorite EDAM Operations");

        const topicButton = wrapper.find('[data-description="favorite-edam-topic-button"]');
        expect(topicButton.attributes("aria-disabled")).toBe("true");
        expect(topicButton.attributes("title")).toBe("Login or Register to Favorite EDAM Topics");
    });

    it("renders multi-word curated tags for tools with spaced ids", async () => {
        const pinia = createTestingPinia({ createSpy: vi.fn });
        setActivePinia(pinia);
        const userStore = useUserStore();
        userStore.currentUser = {
            id: "anonymous",
            isAnonymous: true,
        } as any;
        userStore.currentPreferences = {
            favorites: { tools: [], tags: [], edam_operations: [], edam_topics: [] },
        };

        const wrapper = mount(ToolsListCard as object, {
            localVue,
            pinia,
            propsData: {
                id: "Remove beginning1",
                name: "Remove beginning",
                edamOperations: [],
                edamTopics: [],
                toolTags: ["Text Manipulation"],
                workflowCompatible: true,
                local: true,
                fetching: false,
            },
        });

        const tags = wrapper.findAll(".curated-tag");
        expect(tags).toHaveLength(1);
        expect(tags.at(0)?.text()).toContain("Text Manipulation");
    });

    it("renders the help summary through v-sanitize-html", () => {
        vi.mocked(sanitizeHtml).mockClear();
        const summary = "Filters <em>failed</em> datasets";
        const { wrapper } = mountCard({ propsData: { summary } });
        expect(sanitizeHtml).toHaveBeenCalledWith(summary, "default");
        expect(wrapper.find("em").text()).toBe("failed");
    });
});
