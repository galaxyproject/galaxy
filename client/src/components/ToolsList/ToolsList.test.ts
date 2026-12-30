import { createTestingPinia, type TestingOptions } from "@pinia/testing";
import { composeStories } from "@storybook/vue3-vite";
import { getFakeTool } from "@tests/test-data/tools";
import { createTestRouter, getLocalVue } from "@tests/vitest/helpers";
import { useStoryMount } from "@tests/vitest/stories";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { disposePinia, getActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import type * as VueRouter from "vue-router";

import { useToolStore } from "@/stores/toolStore";
import { ensureDefined } from "@/utils/assertions";

import { CATALOG_TOOLS } from "./test_fixtures";
import * as ToolsListStories from "./ToolsList.stories";

import FilterMenu from "../Common/FilterMenu.vue";
import ToolFilterChip from "./ToolFilterChip.vue";
import ToolsList from "./ToolsList.vue";
import ToolsListSectionFilters from "./ToolsListSectionFilters.vue";
import ToolsListTable from "./ToolsListTable.vue";
import ToolsListTagFilter from "./ToolsListTagFilter.vue";

type ToolsListProps = InstanceType<typeof ToolsList>["$props"];

const stories = composeStories(ToolsListStories);
const mountStory = useStoryMount();

const FILTER_INPUTS = {
    "[placeholder='any name']": "name-filter",
    "[placeholder='any EDAM ontology']": "ontology-filter",
    "[placeholder='any id']": "id-filter",
    "[placeholder='any repository owner']": "owner-filter",
    "[placeholder='any help text']": "help-filter",
};
const FILTER_SETTINGS = {
    name: "name-filter",
    ontology: "ontology-filter",
    id: "id-filter",
    owner: "owner-filter",
    help: "help-filter",
};
// Expected Whoosh queries are hard-coded so a regression in `createWhooshQuery`
// can't make both sides of the assertion wrong simultaneously. The canonical
// `createWhooshQuery` test lives in `../Panels/utilities.test.ts`.
const WHOOSH_QUERY =
    "(name:(name-filter) name_exact:(name-filter) description:(name-filter))" +
    " AND (ontology:(ontology-filter) AND id_exact:(id-filter) AND owner:(owner-filter) AND help:(help-filter))";
const TAG_FILTER_SETTINGS = {
    tag: ["collection_ops", "data cleanup"],
};
const TAG_WHOOSH_QUERY = '(tool_tags:(collection_ops) AND tool_tags:("data cleanup"))';
const RAW_TAG_SEARCH = 'tag:"data cleanup" OR tag:collection_ops';
const RAW_TAG_WHOOSH_QUERY = 'tool_tags:("data cleanup") OR tool_tags:(collection_ops)';
const MIXED_TAG_SEARCH = 'tag:"data cleanup" trim';
const MIXED_TAG_WHOOSH_QUERY = '(trim) AND (tool_tags:("data cleanup"))';
const MIXED_TAG_AND_ONTOLOGY_SEARCH = 'tag:"Join, Subtract and Group" ontology:"operation_3695"';
const MIXED_TAG_AND_ONTOLOGY_FILTER_SETTINGS = {
    tag: ["Join, Subtract and Group"],
    ontology: '"operation_3695"',
};
const MIXED_TAG_AND_ONTOLOGY_WHOOSH_QUERY =
    '(tool_tags:("join, subtract and group") AND edam_operations:("operation_3695"))';
const routerPushMock = vi.fn();

// Keep real router exports for mounted RouterLinks while observing useRouter pushes.
vi.mock("vue-router", async (importOriginal) => {
    const actual = await importOriginal<typeof VueRouter>();
    return {
        ...actual,
        useRouter: () => ({
            push: routerPushMock,
        }),
    };
});

const CLEAR_ALL_FILTERS = "[data-description='clear-all-tool-filters']";

// Exact query/payload tests retain the original controlled actions.
const CONTROLLED_ACTIONS = ["fetchTools", "fetchToolSections", "fetchToolTagsMapping", "fetchHelpForId"];

/** The page chains on the promises of its requests, so controlled actions have to resolve. */
const createSpy: TestingOptions["createSpy"] = (action) =>
    action ? vi.fn(action) : vi.fn().mockResolvedValue(undefined);

const router = createTestRouter();

describe("ToolsList", () => {
    let fetchToolsMock: ReturnType<typeof useToolStore>["fetchTools"];
    beforeEach(() => {
        routerPushMock.mockClear();
    });

    afterEach(() => {
        if (vi.isFakeTimers()) {
            vi.clearAllTimers();
        }
        vi.useRealTimers();
        vi.restoreAllMocks();
        routerPushMock.mockClear();
    });
    afterEach(async () => {
        // Settle child/store work before unmounting and disposing the stores it uses.
        await flushPromises();
    });

    async function mountToolsList(
        props: ToolsListProps = {},
        { story = stories.ToolCatalog, stubActions = CONTROLLED_ACTIONS } = {},
    ) {
        const wrapper = mountStory(story, { props, router, pinia: { createSpy, stubActions } });
        const pinia = ensureDefined(getActivePinia());
        onTestFinished(() => disposePinia(pinia));
        await vi.waitFor(() => expect(wrapper.findComponent(ToolsList).exists()).toBe(true));
        fetchToolsMock = useToolStore(pinia).fetchTools;
        await flushPromises();
        return wrapper.getComponent(ToolsList);
    }

    /** Mounts the page itself, for tests whose route changes: a story can't change a live mount's props. */
    async function mountToolsListRoute(query: ToolsListProps) {
        const pinia = createTestingPinia({ createSpy, stubActions: CONTROLLED_ACTIONS });
        onTestFinished(() => disposePinia(pinia));
        const toolStore = useToolStore(pinia);
        toolStore.saveAllTools(CATALOG_TOOLS);
        fetchToolsMock = toolStore.fetchTools;
        const wrapper = mount(ToolsList, { global: getLocalVue(), pinia, router, props: query });
        onTestFinished(() => wrapper.unmount());
        await flushPromises();
        return wrapper;
    }

    function searchText(wrapper: Pick<VueWrapper, "get">) {
        return wrapper.get<HTMLInputElement>("input.search-query").element.value;
    }

    /** Lands a route on the mounted page, which the router passes its query to as props. */
    async function landRoute(wrapper: Awaited<ReturnType<typeof mountToolsListRoute>>, query: ToolsListProps) {
        await wrapper.setProps(query);
        await flushPromises();
    }

    it.each(["#favorites", "fastqc #favs", RAW_TAG_SEARCH, "tag:alpha OR tag:beta"])(
        "keeps unrepresentable search %s out of the structured pickers",
        async (search) => {
            const wrapper = await mountToolsList({ search });
            expect(wrapper.getComponent(ToolsListTagFilter).props("selectedTags")).toEqual([]);
            expect(wrapper.getComponent(ToolsListTagFilter).props("disabled")).toBe(true);
            expect(wrapper.get(".tool-tags-dropdown button.dropdown-toggle").attributes("disabled")).toBeDefined();
            expect(wrapper.get(".tool-section-dropdown button.dropdown-toggle").attributes("disabled")).toBeDefined();
            expect(wrapper.find('button[title^="Remove tag"]').exists()).toBe(false);
            expect(wrapper.text()).not.toContain("Tools must match all selected tags.");
            expect(wrapper.text()).toContain("Edit this search in the search field to preserve its conditions.");
            expect(searchText(wrapper)).toBe(search);
            await wrapper.get(CLEAR_ALL_FILTERS).trigger("click");
            await flushPromises();
            expect(wrapper.getComponent(ToolsListTagFilter).props("disabled")).toBe(false);
        },
    );

    it.each([
        ["fastqc", [], 'fastqc tag:"data cleanup"', '(fastqc) AND (tool_tags:("data cleanup"))'],
        [
            "owner:devteam fastqc",
            [],
            'fastqc owner:devteam tag:"data cleanup"',
            '(fastqc) AND ((owner:(devteam) AND tool_tags:("data cleanup")))',
        ],
        [
            "tag:collection_ops fastqc",
            ["collection_ops"],
            'fastqc tag:collection_ops tag:"data cleanup"',
            '(fastqc) AND ((tool_tags:(collection_ops) AND tool_tags:("data cleanup")))',
        ],
        [MIXED_TAG_SEARCH, ["data cleanup"], "trim", "trim"],
        ["unknown:term", [], 'unknown:term tag:"data cleanup"', '(unknown:term) AND (tool_tags:("data cleanup"))'],
    ])(
        "keeps the free text of %s when toggling a tag with the picker",
        async (search, selectedTags, expectedSearch, expectedQuery) => {
            const wrapper = await mountToolsList({ search });
            const selector = wrapper.getComponent(ToolsListTagFilter);
            expect(selector.props("disabled")).toBe(false);
            expect(selector.props("selectedTags")).toEqual(selectedTags);
            expect(wrapper.text()).not.toContain("Edit this search in the search field to preserve its conditions.");
            selector.vm.$emit("toggle-tag", "data cleanup");
            await flushPromises();
            expect(searchText(wrapper)).toBe(expectedSearch);
            expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list", query: { search: expectedSearch } });
            expect(fetchToolsMock).toHaveBeenLastCalledWith(expectedQuery);
        },
    );

    it.each([
        ["fastqc name:foo name:bar", 'fastqc name:foo name:bar tag:"data cleanup"'],
        ['fastqc help:"format: SAM"', 'fastqc help:"format: SAM" tag:"data cleanup"'],
        ['fastqc tag:"Data Cleanup" owner:devteam', "fastqc owner:devteam"],
    ])("keeps every other condition of %s when toggling a tag with the picker", async (search, expectedSearch) => {
        const wrapper = await mountToolsList({ search });
        wrapper.getComponent(ToolsListTagFilter).vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(searchText(wrapper)).toBe(expectedSearch);
    });

    it("keeps the free text when choosing an ontology with the picker", async () => {
        const wrapper = await mountToolsList({ search: "fastqc" });
        expect(wrapper.get(".tool-section-dropdown button.dropdown-toggle").attributes("disabled")).toBeUndefined();
        wrapper.getComponent(ToolsListSectionFilters).vm.$emit("apply-filter", "ontology", '"operation_1"');
        await flushPromises();
        expect(searchText(wrapper)).toBe('fastqc ontology:"operation_1"');
        expect(fetchToolsMock).toHaveBeenLastCalledWith("(fastqc) AND (edam_operations:(operation_1))");
    });

    it("pushes each tag pick to the URL once and takes the route catching up as that push", async () => {
        const wrapper = await mountToolsListRoute({ search: "fastqc" });
        routerPushMock.mockClear();
        vi.mocked(fetchToolsMock).mockClear();
        const selector = wrapper.getComponent(ToolsListTagFilter);

        selector.vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(routerPushMock).toHaveBeenCalledTimes(1);
        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { search: 'fastqc tag:"data cleanup"' },
        });
        await landRoute(wrapper, { search: 'fastqc tag:"data cleanup"' });

        selector.vm.$emit("toggle-tag", "collection_ops");
        await flushPromises();
        await landRoute(wrapper, { search: 'fastqc tag:"data cleanup" tag:collection_ops' });
        expect(routerPushMock).toHaveBeenCalledTimes(2);
        expect(fetchToolsMock).toHaveBeenCalledTimes(2);
        expect(fetchToolsMock).toHaveBeenLastCalledWith(
            '(fastqc) AND ((tool_tags:("data cleanup") AND tool_tags:(collection_ops)))',
        );
        expect(selector.props("selectedTags")).toEqual(["data cleanup", "collection_ops"]);
    });

    it("pushes an unpick made before the pick's route lands", async () => {
        const wrapper = await mountToolsList({ search: "fastqc" });
        routerPushMock.mockClear();
        const selector = wrapper.getComponent(ToolsListTagFilter);

        selector.vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        selector.vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(routerPushMock).toHaveBeenCalledTimes(2);
        expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list", query: { search: "fastqc" } });

        // No route lands: the real router cancels the pick's navigation once the unpick's push starts
        expect(searchText(wrapper)).toBe("fastqc");
        expect(selector.props("selectedTags")).toEqual([]);
        expect(routerPushMock).toHaveBeenCalledTimes(2);
    });

    it("follows the route query back and forward without pushing it again", async () => {
        const wrapper = await mountToolsListRoute({ tag: ["data cleanup"] });
        routerPushMock.mockClear();
        const firstSearch = searchText(wrapper);

        await landRoute(wrapper, { tag: ["data cleanup", "collection_ops"] });
        expect(wrapper.getComponent(ToolsListTagFilter).props("selectedTags")).toEqual([
            "data cleanup",
            "collection_ops",
        ]);
        expect(fetchToolsMock).toHaveBeenLastCalledWith('(tool_tags:("data cleanup") AND tool_tags:(collection_ops))');

        await landRoute(wrapper, { tag: ["data cleanup"] });
        expect(searchText(wrapper)).toBe(firstSearch);
        expect(fetchToolsMock).toHaveBeenLastCalledWith('(tool_tags:("data cleanup"))');

        await landRoute(wrapper, { tag: undefined, search: "fastqc" });
        expect(searchText(wrapper)).toBe("fastqc");
        expect(fetchToolsMock).toHaveBeenLastCalledWith("fastqc");
        expect(routerPushMock).not.toHaveBeenCalled();
    });

    it("keeps a search as typed when the route catches up with it", async () => {
        const wrapper = await mountToolsListRoute({ search: "fastqc" });
        routerPushMock.mockClear();

        wrapper.getComponent(FilterMenu).vm.$emit("update:filter-text", "tag:collection_ops owner:devteam");
        await flushPromises();
        expect(routerPushMock).toHaveBeenCalledTimes(1);
        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { tag: ["collection_ops"], owner: "devteam" },
        });
        await landRoute(wrapper, { search: "", owner: "devteam", tag: "collection_ops" });
        expect(searchText(wrapper)).toBe("tag:collection_ops owner:devteam");
        expect(routerPushMock).toHaveBeenCalledTimes(1);
    });

    it("does not push a legacy section route it follows", async () => {
        const wrapper = await mountToolsListRoute({ search: "fastqc" });
        routerPushMock.mockClear();

        await landRoute(wrapper, { search: "", section: "collection_ops" });
        expect(wrapper.getComponent(ToolsListTagFilter).props("selectedTags")).toEqual(["collection_ops"]);
        expect(fetchToolsMock).toHaveBeenLastCalledWith("(tool_tags:(collection_ops))");
        expect(routerPushMock).not.toHaveBeenCalled();
    });

    it("labels the reset button by what it clears", async () => {
        const wrapper = await mountToolsList({ search: "fastqc" });
        expect(wrapper.get(CLEAR_ALL_FILTERS).text()).toBe("Clear search");
        wrapper.getComponent(ToolsListTagFilter).vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(wrapper.get(CLEAR_ALL_FILTERS).text()).toBe("Clear all filters");
    });

    it("reports a failed tag catalog request in the tag picker", async () => {
        const wrapper = await mountToolsList(
            {},
            {
                story: stories.TagCatalogUnavailable,
                stubActions: CONTROLLED_ACTIONS.filter((action) => action !== "fetchToolTagsMapping"),
            },
        );
        const selector = wrapper.getComponent(ToolsListTagFilter);
        await vi.waitFor(() => expect(selector.props("loading")).toBe(false));
        await wrapper.get(".tool-tags-dropdown button.dropdown-toggle").trigger("click");
        expect(selector.text()).toContain("Could not load tags/categories.");
        expect(selector.text()).not.toContain("No tags available.");
    });

    it("only offers to favorite ontology filters that are EDAM terms", async () => {
        const wrapper = await mountToolsList({ ontology: "foo" });
        const chip = wrapper.getComponent(ToolFilterChip);
        expect(chip.find('button[title="Remove ontology foo"]').exists()).toBe(true);
        expect(chip.findAll("button")).toHaveLength(1);

        const edamWrapper = await mountToolsList({ ontology: '"topic_0003"' });
        expect(edamWrapper.getComponent(ToolFilterChip).findAll("button")).toHaveLength(2);
    });

    it("supports a structured tag with AND in its quoted name", async () => {
        const wrapper = await mountToolsList({ tag: ["DNA AND RNA"] });
        expect(wrapper.getComponent(ToolsListTagFilter).props("selectedTags")).toEqual(["DNA AND RNA"]);
        expect(wrapper.getComponent(ToolsListTagFilter).props("disabled")).toBe(false);
        expect(fetchToolsMock).toHaveBeenCalledWith('(tool_tags:("dna and rna"))');
    });

    it("explains tag matching and clears all filters, chips, and URL parameters", async () => {
        const wrapper = await mountToolsList({
            tag: ["data cleanup", "collection_ops"],
            ontology: '"operation_1"',
            owner: "devteam",
        });
        expect(wrapper.text()).toContain("Tools must match all selected tags.");
        expect(wrapper.find('button[title="Remove ontology operation_1"]').exists()).toBe(true);
        await wrapper.get(CLEAR_ALL_FILTERS).trigger("click");
        await flushPromises();
        expect(searchText(wrapper)).toBe("");
        expect(wrapper.getComponent(ToolsListTagFilter).props("selectedTags")).toEqual([]);
        expect(wrapper.find('button[title="Remove ontology operation_1"]').exists()).toBe(false);
        expect(wrapper.find(CLEAR_ALL_FILTERS).exists()).toBe(false);
        expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list" });
        expect(fetchToolsMock).toHaveBeenLastCalledWith("");
    });

    it("helps recover from empty results and hides the empty state while loading", async () => {
        const wrapper = await mountToolsList({ owner: "missing" });
        const toolStore = useToolStore();
        expect(wrapper.text()).toContain("No tools match your search.");
        toolStore.loading = true;
        await flushPromises();
        expect(wrapper.text()).not.toContain("No tools match your search.");
        toolStore.loading = false;
        await flushPromises();
        const reset = wrapper.findAll("button").find((button) => button.text() === "Clear filters and show all tools")!;
        await reset.trigger("click");
        await flushPromises();
        expect(wrapper.text()).not.toContain("No tools match your search.");
        expect(wrapper.findComponent(ToolsListTable).exists()).toBe(true);
        expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list" });
    });

    it("keeps the tag picker enabled while the results of a pick load", async () => {
        const wrapper = await mountToolsList({ search: "fastqc" });
        const toolStore = useToolStore();
        toolStore.loading = true;
        await flushPromises();
        expect(wrapper.getComponent(ToolsListTagFilter).props("disabled")).toBe(false);
        expect(wrapper.get(".tool-tags-dropdown button.dropdown-toggle").attributes("disabled")).toBeUndefined();
    });

    it("keeps the ontology chip visible during ontology search and removes only that filter", async () => {
        const wrapper = await mountToolsList({ ontology: '"operation_1"', tag: ["data cleanup"] });
        useToolStore().toolSections["ontology:edam_operations"] = {
            operation_1: { id: "operation_1", name: "Quality control", model_class: "ToolSection", tools: ["fastqc"] },
        };
        await flushPromises();
        await wrapper.get(".tool-section-dropdown button.dropdown-toggle").trigger("click");
        await wrapper.get('input[aria-label="Search ontologies"]').setValue("unrelated search");
        const chip = wrapper.get('button[title="Remove ontology Quality control"]');
        expect(chip.classes()).toContain("g-outline");
        await chip.trigger("click");
        await flushPromises();
        expect(wrapper.find('button[title="Remove ontology Quality control"]').exists()).toBe(false);
        expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list", query: { tag: ["data cleanup"] } });
    });

    it("populates the selector from the tag mapping even if cached tools have no tags", async () => {
        const wrapper = await mountToolsList();
        const toolStore = useToolStore();
        toolStore.saveAllTools([getFakeTool({ id: "fastqc", name: "FastQC" })]);
        toolStore.toolTagsById = { uncached_tool: ["Quality Control", "Get Data"] };
        await flushPromises();
        expect(wrapper.getComponent(ToolsListTagFilter).props("tags")).toEqual(["Get Data", "Quality Control"]);
    });

    it("round-trips picker tags containing quotes", async () => {
        const wrapper = await mountToolsList({ search: "fastqc" });
        const selector = wrapper.getComponent(ToolsListTagFilter);
        selector.vm.$emit("toggle-tag", "it's");
        await flushPromises();
        expect(searchText(wrapper)).toBe(`fastqc tag:"it's"`);
        expect(selector.props("selectedTags")).toEqual(["it's"]);
        selector.vm.$emit("toggle-tag", "it's");
        await flushPromises();
        expect(searchText(wrapper)).toBe("fastqc");
    });

    it("synchronizes tag selection and removal with search text, URL, and backend queries", async () => {
        const wrapper = await mountToolsList({ owner: "devteam" });
        const selector = wrapper.getComponent(ToolsListTagFilter);
        selector.vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(selector.props("selectedTags")).toEqual(["data cleanup"]);
        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { owner: "devteam", tag: ["data cleanup"] },
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith('(owner:(devteam) AND tool_tags:("data cleanup"))');

        selector.vm.$emit("toggle-tag", "data cleanup");
        await flushPromises();
        expect(selector.props("selectedTags")).toEqual([]);
        expect(routerPushMock).toHaveBeenLastCalledWith({ path: "/tools/list", query: { owner: "devteam" } });
        expect(fetchToolsMock).toHaveBeenLastCalledWith("(owner:(devteam))");
    });

    it("performs an advanced search with a router push", async () => {
        const wrapper = await mountToolsList();

        // By default, no search text, fetch tools is still called but without a query
        expect(fetchToolsMock).toHaveBeenCalledWith("");

        expect(wrapper.find("[data-description='toggle advanced search']").exists()).toBe(true);

        await wrapper.get("[data-description='toggle advanced search']").trigger("click");

        expect(wrapper.find("[data-description='advanced filters']").exists()).toBe(true);

        // Now add all filters in the advanced menu. BFormInput isn't stubbed, so
        // `find()` here returns the real <input> DOM element, not a component wrapper.
        for (const [selector, value] of Object.entries(FILTER_INPUTS)) {
            const filterInput = wrapper.find<HTMLInputElement>(selector);
            expect(filterInput.exists()).toBe(true);
            expect(filterInput.attributes("type")).toBe("text");
            await filterInput.setValue(value);
        }

        // Test: we route to the list with filters
        await wrapper.get("[data-description='apply filters']").trigger("click");

        expect(routerPushMock).toHaveBeenCalledWith({
            path: "/tools/list",
            query: FILTER_SETTINGS,
        });
    });

    it("detects filters in the route and searches the backend", async () => {
        await mountToolsList(FILTER_SETTINGS);

        expect(fetchToolsMock).toHaveBeenCalledWith(WHOOSH_QUERY);
    });

    it("detects repeated tag filters in the route and searches the backend", async () => {
        await mountToolsList(TAG_FILTER_SETTINGS);

        expect(fetchToolsMock).toHaveBeenCalledWith(TAG_WHOOSH_QUERY);
    });

    it("emits repeated tag filters to the router query", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue('tag:collection_ops tag:"data cleanup"');
        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: TAG_FILTER_SETTINGS,
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith(TAG_WHOOSH_QUERY);
    });

    it("autocompletes multi-word tags in the main search bar", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue("tag:dat");
        await flushPromises();

        const suggestions = wrapper.find("[data-description='search-autocomplete']");
        expect(suggestions.exists()).toBe(true);
        expect(suggestions.text()).toContain('tag:"data cleanup"');

        await suggestions.find("button").trigger("mousedown");
        await flushPromises();

        expect(input.element.value).toBe('tag:"data cleanup" ');

        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { tag: ["data cleanup"] },
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith('(tool_tags:("data cleanup"))');
    });

    it("does not re-open autocomplete for a complete multi-word tag missing only the closing quote", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue('tag:"data cleanup');
        await flushPromises();

        expect(wrapper.find("[data-description='search-autocomplete']").exists()).toBe(false);

        await input.trigger("keydown", { key: "Enter" });
        await flushPromises();

        expect(input.element.value).toBe('tag:"data cleanup');
    });

    it("quotes multi-word tag filters when a tool card tag is clicked", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        wrapper.getComponent(ToolsListTable).vm.$emit("apply-filter", "tag", "data cleanup");
        await flushPromises();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        expect(input.element.value).toBe('tag:"data cleanup"');

        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { tag: ["data cleanup"] },
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith('(tool_tags:("data cleanup"))');
    });

    it("renders route-provided multi-word tags with quotes in the search bar", async () => {
        const wrapper = await mountToolsList({ tag: ["data cleanup"] });

        await flushPromises();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        expect(input.element.value).toBe('tag:"data cleanup"');
    });

    it("treats legacy ?section= URLs as tag filters for backwards compatibility", async () => {
        // Old links from before the section-to-tag migration shouldn't render an
        // empty page. We fold `section=Get Data` into the tag filter; if no tag
        // exists with that name the result is empty (same as today), otherwise
        // the link keeps working.
        const wrapper = await mountToolsList({ section: "Get Data" });

        await flushPromises();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        expect(input.element.value).toBe('tag:"Get Data"');
    });

    it("passes explicit boolean tag expressions through as raw search", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue(RAW_TAG_SEARCH);
        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { search: RAW_TAG_SEARCH },
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith(RAW_TAG_WHOOSH_QUERY);
    });

    it("preserves mixed quoted-tag and free-text input as raw search text", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue(MIXED_TAG_SEARCH);
        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: { search: MIXED_TAG_SEARCH },
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith(MIXED_TAG_WHOOSH_QUERY);
    });

    it("translates mixed tag and ontology search into a valid whoosh query", async () => {
        const wrapper = await mountToolsList();
        vi.useFakeTimers();

        routerPushMock.mockClear();

        const input = wrapper.get<HTMLInputElement>("input.search-query");
        await input.setValue(MIXED_TAG_AND_ONTOLOGY_SEARCH);
        vi.advanceTimersByTime(400);
        await flushPromises();

        expect(routerPushMock).toHaveBeenLastCalledWith({
            path: "/tools/list",
            query: MIXED_TAG_AND_ONTOLOGY_FILTER_SETTINGS,
        });
        expect(fetchToolsMock).toHaveBeenLastCalledWith(MIXED_TAG_AND_ONTOLOGY_WHOOSH_QUERY);
    });
});
