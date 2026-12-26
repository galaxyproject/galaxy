import { computed, nextTick, type Ref, ref } from "vue";

import { useCompactViewport } from "@/composables/useCompactViewport";

/** An element, or a component with an element as its root. */
type SearchElement = Element | { $el?: unknown } | null;

interface CollapsibleSearchOptions {
    /** The advanced search of the field, which shows the field and closes with it. */
    showAdvanced?: Ref<boolean>;
    /** False where nothing renders the toggle, so that the field is never out of reach. */
    enabled?: Ref<boolean>;
}

/**
 * A search field takes a row that most visits on a phone do not use. There it stays behind a
 * toggle (see `SearchToggle.vue`), which hides the field and keeps its query: the toggle is what
 * then says that the list is filtered.
 *
 * @param filterText the query of the field
 * @param searchElement the field, or an element or component around it
 */
export function useCollapsibleSearch(
    filterText: Ref<string>,
    searchElement: Readonly<Ref<SearchElement>>,
    options: CollapsibleSearchOptions = {},
) {
    const { isCompact } = useCompactViewport();
    const opened = ref(false);

    const searchCollapsible = computed(() => isCompact.value && (options.enabled?.value ?? true));

    const searchVisible = computed(
        () => !searchCollapsible.value || opened.value || Boolean(options.showAdvanced?.value),
    );

    /** Whether a query filters the list, whether or not the field shows it. */
    const searchActive = computed(() => Boolean(filterText.value));

    function searchInput() {
        const target = searchElement.value;
        const element = target instanceof Element ? target : target?.$el;
        return element instanceof Element ? element.querySelector("input") : null;
    }

    async function toggleSearch() {
        if (searchVisible.value) {
            opened.value = false;
            if (options.showAdvanced) {
                options.showAdvanced.value = false;
            }
        } else {
            opened.value = true;
            await nextTick();
            searchInput()?.focus();
        }
    }

    return { searchCollapsible, searchVisible, searchActive, toggleSearch };
}
