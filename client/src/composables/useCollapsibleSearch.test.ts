import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import { useCollapsibleSearch } from "./useCollapsibleSearch";

const isCompact = ref(true);

vi.mock("@/composables/useCompactViewport", () => ({
    useCompactViewport: () => ({ isCompact }),
}));

function setup(options: { enabled?: boolean } = {}) {
    const element = document.createElement("div");
    const input = document.createElement("input");
    element.appendChild(input);
    document.body.appendChild(element);

    const filterText = ref("");
    const showAdvanced = ref(false);
    const search = useCollapsibleSearch(filterText, ref(element), {
        showAdvanced,
        enabled: ref(options.enabled ?? true),
    });
    return { filterText, showAdvanced, input, ...search };
}

describe("useCollapsibleSearch", () => {
    it("keeps the search in view on wide viewports", () => {
        isCompact.value = false;
        const { searchCollapsible, searchVisible } = setup();
        expect(searchCollapsible.value).toBe(false);
        expect(searchVisible.value).toBe(true);
        isCompact.value = true;
    });

    it("keeps the search in view where nothing shows the toggle", () => {
        const { searchCollapsible, searchVisible } = setup({ enabled: false });
        expect(searchCollapsible.value).toBe(false);
        expect(searchVisible.value).toBe(true);
    });

    it("opens the search with the focus in it", async () => {
        const { searchVisible, toggleSearch, input } = setup();
        expect(searchVisible.value).toBe(false);
        await toggleSearch();
        expect(searchVisible.value).toBe(true);
        expect(document.activeElement).toBe(input);
    });

    it("closes the search and keeps its query", async () => {
        const { filterText, showAdvanced, searchVisible, searchActive, toggleSearch } = setup();
        await toggleSearch();
        filterText.value = "name:foo";
        showAdvanced.value = true;
        await toggleSearch();
        expect(searchVisible.value).toBe(false);
        expect(showAdvanced.value).toBe(false);
        expect(filterText.value).toBe("name:foo");
        expect(searchActive.value).toBe(true);
    });

    it("stays closed when something else sets a query", () => {
        const { filterText, searchVisible, searchActive } = setup();
        expect(searchActive.value).toBe(false);
        filterText.value = "is:deleted";
        expect(searchVisible.value).toBe(false);
        expect(searchActive.value).toBe(true);
    });

    it("shows the search with its advanced search", () => {
        const { showAdvanced, searchVisible } = setup();
        showAdvanced.value = true;
        expect(searchVisible.value).toBe(true);
    });
});
