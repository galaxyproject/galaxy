import { faCog, faCopy, faFilter, faFolder } from "@fortawesome/free-solid-svg-icons";
import { createTestingPinia } from "@pinia/testing";
import { deferred } from "@tests/vitest/deferred";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { Toast } from "@/composables/toast";
import type { GalaxyConfiguration } from "@/stores/configurationStore";
import Filtering, { equals } from "@/utils/filtering";

import type { GridConfig, RowData } from "./configs/types";

import GridList from "./GridList.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

vi.useFakeTimers();

setupMockConfig({ disabled: false, enabled: true });

vi.mock("@/composables/toast");

const SELECTORS = {
    FILTER_INPUT: "[data-description='filter text input']",
    INITIAL_LOADING: "[data-description='grid initial loading']",
    TEST_ACTION: "[data-description='grid action test']",
    TITLE: "[data-description='grid title']",
    SORT_DESC: "[data-description='grid sort desc']",
    SORT_ASC: "[data-description='grid sort asc']",
    DROPDOWN_ITEM: ".dropdown-item",
    ALERT: ".alert",
    PAGE_3_BUTTON: "[data-description='grid pager'] button[data-page='3']",
    TABLE: ".grid-table",
    LINK_FILTER: "[data-description='grid column filter link']",
    LINK_FILTER_CHIP: "[data-description='grid active column filter link']",
    COLUMN_FILTER_COUNT: "[data-description='grid column filter count']",
    COLUMN_FILTER_LIMIT: "[data-description='grid column filter limit']",
    COLUMN_FILTER_SEARCH: "[data-description='grid column filter search']",
};

const FIRST_PAGE_REQUEST = { offset: 0, limit: 25, search: "", sortBy: "id", sortDesc: true };

function createTestGrid(): GridConfig {
    return {
        id: "test-grid",
        actions: [
            {
                title: "test",
                icon: faCopy,
                handler: vi.fn(),
            },
        ],
        fields: [
            {
                key: "id",
                title: "id",
                type: "text",
            },
            {
                key: "link",
                title: "link",
                type: "link",
            },
            {
                key: "operation",
                title: "operation",
                type: "operations",
                condition: vi.fn(() => true),
                operations: [
                    {
                        title: "operation-title-1",
                        icon: faCog,
                        condition: (_: RowData, config: GalaxyConfiguration) => config.value.enabled,
                        handler: vi.fn(),
                    },
                    {
                        title: "operation-title-2",
                        icon: faFilter,
                        condition: (_: RowData, config: GalaxyConfiguration) => config.value.disabled,
                        handler: vi.fn(),
                    },
                    {
                        title: "operation-title-3",
                        icon: faFolder,
                        condition: (_: RowData, config: GalaxyConfiguration) => config.value.enabled,
                        handler: async () => ({
                            status: "success",
                            message: "Operation-3 has been executed.",
                        }),
                    },
                ],
            },
        ],
        filtering: new Filtering({}, undefined, false),
        getData: vi.fn(async (offset: number, limit: number): Promise<[RowData[], number]> => {
            const data: RowData[] = [];
            for (let i = offset; i < offset + limit; i++) {
                data.push({
                    id: `id-${i + 1}`,
                    link: `link-${i + 1}`,
                    operation: `operation-${i + 1}`,
                });
            }
            return [data, 100];
        }),
        plural: "Tests",
        sortBy: "id",
        sortDesc: true,
        sortKeys: ["id"],
        title: "Test",
    };
}

/** The test grid with a column filter on its link column, which replaces a name filter */
function createTestGridWithLinkFilter() {
    const testGrid = createTestGrid();
    testGrid.filtering = new Filtering({
        link: { type: "MultiTags", handler: equals("link", "link"), menuItem: false },
        name: { handler: equals("name", "name"), menuItem: false },
    });
    const search = vi.fn(async () => [
        { id: "link-1", name: "Link one" },
        { id: "link-2", name: "Link two" },
    ]);
    testGrid.fields[1]!.filter = { key: "link", clears: ["name"], plural: "links", search };
    return { testGrid, search };
}

/** A grid of `rows` whose only column edits their tags */
function createTagsGrid(rows: RowData[], saveTags: (row: RowData) => Promise<void>): GridConfig {
    return {
        ...createTestGrid(),
        fields: [{ key: "tags", title: "tags", type: "tags", handler: saveTags }],
        getData: vi.fn(async (): Promise<[RowData[], number]> => [rows, rows.length]),
    };
}

function mountGridList(gridConfig: GridConfig, limit?: number) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    return mount(GridList as object, {
        global: withPlugins(getLocalVue(), pinia),
        props: { gridConfig, limit },
    });
}

async function mountLoadedGridList(gridConfig: GridConfig, limit?: number) {
    const wrapper = mountGridList(gridConfig, limit);
    await flushPromises();
    return wrapper;
}

/** Each `getData` request so far, without the trailing `extraProps` */
function dataRequests(gridConfig: GridConfig) {
    return vi.mocked(gridConfig.getData).mock.calls.map(([offset, limit, search, sortBy, sortDesc]) => ({
        offset,
        limit,
        search,
        sortBy,
        sortDesc,
    }));
}

function cell(wrapper: VueWrapper, row: number, column: number) {
    return wrapper.find(`[data-description='grid cell ${row}-${column}']`);
}

function header(wrapper: VueWrapper, column: number) {
    return wrapper.find(`[data-description='grid header ${column}']`);
}

async function enterFilterText(wrapper: VueWrapper, text: string) {
    await wrapper.find(SELECTORS.FILTER_INPUT).setValue(text);
    vi.runAllTimers();
    await flushPromises();
}

function filterText(wrapper: VueWrapper) {
    return wrapper.find<HTMLInputElement>(SELECTORS.FILTER_INPUT).element.value;
}

async function openLinkFilter(wrapper: VueWrapper) {
    await wrapper.find(`${SELECTORS.LINK_FILTER} button`).trigger("click");
    await flushPromises();
}

function linkFilterOption(wrapper: VueWrapper, id: string) {
    return wrapper.find<HTMLInputElement>(`input[data-description='grid column filter option ${id}']`);
}

async function pickLinkFilterOption(wrapper: VueWrapper, id: string) {
    await linkFilterOption(wrapper, id).setValue(true);
    await flushPromises();
}

enableAutoUnmount(afterEach);

describe("GridList", () => {
    beforeEach(() => {
        vi.mocked(Toast.error).mockClear();
    });

    it("shows the initial loading state while the first page is requested", async () => {
        const testGrid = createTestGrid();
        const wrapper = mountGridList(testGrid);

        expect(wrapper.find(SELECTORS.INITIAL_LOADING).exists()).toBe(true);
        expect(dataRequests(testGrid)).toEqual([FIRST_PAGE_REQUEST]);

        await flushPromises();

        expect(wrapper.find(SELECTORS.INITIAL_LOADING).exists()).toBe(false);
    });

    it("renders the title, the filter placeholder and a working action", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid);

        expect(wrapper.find(SELECTORS.TITLE).text()).toBe("Test");
        expect(wrapper.find(SELECTORS.FILTER_INPUT).attributes("placeholder")).toBe("search tests");

        const action = wrapper.find(SELECTORS.TEST_ACTION);
        expect(action.text()).toBe("test");
        expect(action.find("svg").exists()).toBe(true);
        await action.trigger("click");
        expect(testGrid.actions![0]!.handler).toHaveBeenCalledTimes(1);
        expect(dataRequests(testGrid)).toEqual([FIRST_PAGE_REQUEST]);
    });

    it("renders the text and link cells of the first page", async () => {
        const wrapper = await mountLoadedGridList(createTestGrid());

        expect(cell(wrapper, 0, 0).text()).toBe("id-1");
        expect(cell(wrapper, 1, 0).text()).toBe("id-2");
        expect(cell(wrapper, 0, 1).find("button").text()).toBe("link-1");
        expect(cell(wrapper, 1, 1).find("button").text()).toBe("link-2");
    });

    it("titles each column header after its field", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid);

        testGrid.fields.forEach((field, column) => {
            expect(header(wrapper, column).text()).toBe(field.title);
        });
    });

    it("reverses the sort order when the sorted column's header is clicked", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid);
        const sortedHeader = header(wrapper, 0);
        expect(sortedHeader.find("button").text()).toBe("id");
        expect(sortedHeader.find(SELECTORS.SORT_DESC).exists()).toBe(true);

        await sortedHeader.find("button").trigger("click");
        await flushPromises();

        expect(dataRequests(testGrid)).toEqual([FIRST_PAGE_REQUEST, { ...FIRST_PAGE_REQUEST, sortDesc: false }]);
        expect(sortedHeader.find(SELECTORS.SORT_DESC).exists()).toBe(false);
        expect(sortedHeader.find(SELECTORS.SORT_ASC).exists()).toBe(true);
        expect(header(wrapper, 1).find(SELECTORS.SORT_DESC).exists()).toBe(false);
        expect(header(wrapper, 1).find(SELECTORS.SORT_ASC).exists()).toBe(false);
    });

    it("lists only the operations whose condition holds for the configuration", async () => {
        const wrapper = await mountLoadedGridList(createTestGrid());

        const operations = cell(wrapper, 0, 2).findAll(SELECTORS.DROPDOWN_ITEM);
        expect(operations.map((operation) => operation.text())).toEqual(["operation-title-1", "operation-title-3"]);
    });

    it("runs an operation's handler with its row", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid);

        await cell(wrapper, 0, 2).findAll(SELECTORS.DROPDOWN_ITEM)[0]!.trigger("click");

        const handler = testGrid.fields[2]!.operations![0]!.handler;
        expect(handler).toHaveBeenCalledExactlyOnceWith({ id: "id-1", link: "link-1", operation: "operation-1" });
    });

    it("shows an operation's result message until it times out", async () => {
        const wrapper = await mountLoadedGridList(createTestGrid());

        await cell(wrapper, 0, 2).findAll(SELECTORS.DROPDOWN_ITEM)[1]!.trigger("click");
        await flushPromises();
        expect(wrapper.find(SELECTORS.ALERT).text()).toBe("Operation-3 has been executed.");

        await vi.runAllTimersAsync();
        await flushPromises();
        expect(wrapper.find(SELECTORS.ALERT).exists()).toBe(false);
    });

    it("requests matching rows once the filter text settles", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid);

        await enterFilterText(wrapper, "filter query");

        expect(dataRequests(testGrid)).toEqual([FIRST_PAGE_REQUEST, { ...FIRST_PAGE_REQUEST, search: "filter query" }]);
    });

    it("filters by the options picked in a column filter, replacing the filters it clears", async () => {
        const { testGrid, search } = createTestGridWithLinkFilter();
        const wrapper = await mountLoadedGridList(testGrid);
        await enterFilterText(wrapper, "name:foo");

        await openLinkFilter(wrapper);
        expect(search).toHaveBeenCalledWith("");

        await pickLinkFilterOption(wrapper, "link-2");
        expect(filterText(wrapper)).toBe("link:link-2");
        expect(dataRequests(testGrid).at(-1)).toEqual({ ...FIRST_PAGE_REQUEST, search: "link:link-2" });

        await pickLinkFilterOption(wrapper, "link-1");
        expect(filterText(wrapper)).toBe("link:link-2 link:link-1");
    });

    it("removes a picked column filter option when its chip is clicked", async () => {
        const { testGrid } = createTestGridWithLinkFilter();
        const wrapper = await mountLoadedGridList(testGrid);
        await openLinkFilter(wrapper);
        await pickLinkFilterOption(wrapper, "link-2");
        await pickLinkFilterOption(wrapper, "link-1");
        const chips = wrapper.findAll(SELECTORS.LINK_FILTER_CHIP);
        expect(chips.map((chip) => chip.text())).toEqual(["link: Link two", "link: Link one"]);

        await chips[0]!.trigger("click");
        await flushPromises();

        expect(filterText(wrapper)).toBe("link:link-1");
        expect(wrapper.find(SELECTORS.COLUMN_FILTER_COUNT).text()).toBe("1");
    });

    it("stops offering column filter options at the grid's limit", async () => {
        const { testGrid } = createTestGridWithLinkFilter();
        testGrid.maxColumnFilterPicks = 1;
        const wrapper = await mountLoadedGridList(testGrid);
        await openLinkFilter(wrapper);
        expect(linkFilterOption(wrapper, "link-2").element.disabled).toBe(false);

        await pickLinkFilterOption(wrapper, "link-1");

        expect(linkFilterOption(wrapper, "link-1").element.disabled).toBe(false);
        expect(linkFilterOption(wrapper, "link-2").element.disabled).toBe(true);
        expect(wrapper.find(SELECTORS.COLUMN_FILTER_LIMIT).text()).toContain("up to 1 items");
    });

    it("keeps column filters available when a pick matches nothing", async () => {
        const { testGrid } = createTestGridWithLinkFilter();
        const wrapper = await mountLoadedGridList(testGrid);
        await openLinkFilter(wrapper);
        vi.mocked(testGrid.getData).mockResolvedValue([[], 0]);

        await pickLinkFilterOption(wrapper, "link-1");

        expect(wrapper.text()).toContain("Nothing found with:");
        expect(wrapper.findAll("[data-description='grid item']")).toHaveLength(0);
        expect(wrapper.find(SELECTORS.LINK_FILTER).exists()).toBe(true);
        expect(wrapper.find(SELECTORS.COLUMN_FILTER_SEARCH).exists()).toBe(true);
    });

    it("hides the table when there is no data and no filter", async () => {
        const { testGrid } = createTestGridWithLinkFilter();
        vi.mocked(testGrid.getData).mockResolvedValue([[], 0]);

        const wrapper = await mountLoadedGridList(testGrid);

        expect(wrapper.find(SELECTORS.TABLE).exists()).toBe(false);
        expect(wrapper.text()).toContain("No data available.");
    });

    it("ignores a response that arrives after a newer one", async () => {
        const { testGrid } = createTestGridWithLinkFilter();
        const wrapper = await mountLoadedGridList(testGrid);
        const slow = deferred<[RowData[], number]>();
        const fast = deferred<[RowData[], number]>();
        vi.mocked(testGrid.getData).mockReturnValueOnce(slow.promise).mockReturnValueOnce(fast.promise);
        await enterFilterText(wrapper, "link:slow");
        await enterFilterText(wrapper, "link:fast");

        fast.resolve([[{ id: "fast-row", link: "link-fast", operation: "operation-fast" }], 1]);
        await flushPromises();
        slow.resolve([[{ id: "slow-row", link: "link-slow", operation: "operation-slow" }], 1]);
        await flushPromises();

        expect(cell(wrapper, 0, 0).text()).toBe("fast-row");
    });

    it.each([
        { rowKind: "with an id", row: { id: "id-1", tags: ["a"] } },
        { rowKind: "without an id", row: { tags: ["a"] } },
    ])("saves the tag edits of a row $rowKind one after another", async ({ row }) => {
        const firstSave = deferred<void>();
        const secondSave = deferred<void>();
        const saveTags = vi
            .fn<(row: RowData) => Promise<void>>()
            .mockReturnValueOnce(firstSave.promise)
            .mockReturnValueOnce(secondSave.promise);
        const wrapper = await mountLoadedGridList(createTagsGrid([row], saveTags));
        const tags = wrapper.findComponent(StatelessTags);

        tags.vm.$emit("update:modelValue", ["first"]);
        tags.vm.$emit("update:modelValue", ["first", "second"]);
        await flushPromises();
        expect(saveTags).toHaveBeenCalledTimes(1);
        expect(saveTags.mock.calls[0]![0].tags).toEqual(["first"]);
        expect(tags.props("modelValue")).toEqual(["first", "second"]);

        firstSave.resolve();
        await flushPromises();
        expect(saveTags).toHaveBeenCalledTimes(2);
        expect(saveTags.mock.calls[1]![0].tags).toEqual(["first", "second"]);

        secondSave.resolve();
        await flushPromises();
        expect(tags.props("modelValue")).toEqual(["first", "second"]);
    });

    it("reports a failed tag save and reloads the grid", async () => {
        const saveTags = vi.fn(async (_row: RowData) => {
            throw new Error("save failed");
        });
        const testGrid = createTagsGrid([{ id: "id-1", tags: [] }], saveTags);
        const wrapper = await mountLoadedGridList(testGrid);
        expect(testGrid.getData).toHaveBeenCalledTimes(1);

        wrapper.findComponent(StatelessTags).vm.$emit("update:modelValue", ["first"]);
        await flushPromises();

        expect(saveTags).toHaveBeenCalledTimes(1);
        expect(Toast.error).toHaveBeenCalledWith("Failed to save tags: save failed");
        expect(testGrid.getData).toHaveBeenCalledTimes(2);
    });

    it("keeps the tags of rows without an id apart", async () => {
        const testGrid = createTagsGrid([{ tags: ["a"] }, { tags: ["b"] }], async () => {});
        const wrapper = await mountLoadedGridList(testGrid);

        const [firstTags, secondTags] = wrapper.findAllComponents(StatelessTags);
        secondTags!.vm.$emit("update:modelValue", ["b", "edited"]);
        await flushPromises();

        expect(firstTags!.props("modelValue")).toEqual(["a"]);
        expect(secondTags!.props("modelValue")).toEqual(["b", "edited"]);
    });

    it("shows the rows of the page picked in the pager", async () => {
        const testGrid = createTestGrid();
        const wrapper = await mountLoadedGridList(testGrid, 2);

        await wrapper.find(SELECTORS.PAGE_3_BUTTON).trigger("click");
        await flushPromises();

        expect(dataRequests(testGrid).at(-1)).toEqual({ ...FIRST_PAGE_REQUEST, offset: 4, limit: 2 });
        expect(cell(wrapper, 0, 0).text()).toBe("id-5");
        expect(cell(wrapper, 1, 0).text()).toBe("id-6");
    });
});
