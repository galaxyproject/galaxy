<script setup lang="ts">
import { faBars, faGripVertical, faSitemap, faStar } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import { useRouter } from "vue-router";

import { useCompactViewport } from "@/composables/useCompactViewport";
import { type FilterSettings, type Tool, useToolStore } from "@/stores/toolStore";
import { type ListViewMode, useUserStore } from "@/stores/userStore";
import Filtering, { contains, type ValidFilter } from "@/utils/filtering";
import localize from "@/utils/localization";

import {
    buildToolTagClause,
    createWhooshQuery,
    escapeQuotedWhooshToken,
    FAVORITES_KEYS,
    normalizeToolTagValue,
    quoteToolTagValue,
} from "../Panels/utilities";

import GAlert from "../BaseComponents/GAlert.vue";
import GButton from "../BaseComponents/GButton.vue";
import GButtonGroup from "../BaseComponents/GButtonGroup.vue";
import FilterMenu from "../Common/FilterMenu.vue";
import Heading from "../Common/Heading.vue";
import ToolsListSectionFilters from "./ToolsListSectionFilters.vue";
import ToolsListTable from "./ToolsListTable.vue";
import ToolsListTagFilter from "./ToolsListTagFilter.vue";

interface Props {
    name?: string;
    ontology?: string;
    id?: string;
    owner?: string;
    help?: string;
    tag?: string | string[];
    /**
     * Deprecated: `?section=` URLs from before tools-as-tags. Treated as an
     * additional `tag:` filter so existing bookmarks still resolve. Will be
     * removed in a future release once admins have time to update saved links.
     */
    section?: string | string[];
    search?: string;
}

const props = withDefaults(defineProps<Props>(), {
    name: "",
    ontology: "",
    id: "",
    owner: "",
    help: "",
    search: "",
});

const { isCompact } = useCompactViewport();

const router = useRouter();

const userStore = useUserStore();
const { isAnonymous, currentListViewPreferences } = storeToRefs(userStore);

const currentListViewMode = computed(() => currentListViewPreferences.value["tools"] || "list");

const toolStore = useToolStore();
const { loading } = storeToRefs(toolStore);

// Filtering Classes and Definitions
const ontologyList = computed(() =>
    toolStore.sectionDatalist("ontology:edam_topics").concat(toolStore.sectionDatalist("ontology:edam_operations")),
);
const tagAutocompleteValues = computed(() => toolStore.toolTagNames);

function normalizeInlineFilterValue(value: string) {
    const normalized = value
        .trim()
        .replace(/^"(.*)"$/, "$1")
        .replace(/^'(.*)'$/, "$1");
    return /[\s,]/.test(normalized) ? `"${escapeQuotedWhooshToken(normalized)}"` : normalized;
}

function buildInlineWhooshClause(key: string, value: string) {
    const normalizedValue = normalizeInlineFilterValue(value);

    if (key === "tag") {
        return buildToolTagClause(value);
    }
    if (key === "ontology") {
        if (value.includes("operation")) {
            return `edam_operations:(${normalizedValue})`;
        }
        if (value.includes("topic")) {
            return `edam_topics:(${normalizedValue})`;
        }
    }
    if (key === "id") {
        return `id_exact:(${normalizedValue})`;
    }
    if (key === "name") {
        return `(name:(${normalizedValue}) name_exact:(${normalizedValue}) description:(${normalizedValue}))`;
    }

    return `${key}:(${normalizedValue})`;
}

type InlineFilterClause = {
    key: string;
    value: string;
    /** The clause as written, e.g. `tag:"data cleanup"` */
    text: string;
};

function parseInlineFilterClauses(searchText: string) {
    const clauses: InlineFilterClause[] = [];
    const filterClause = /(^|\s)((tag|ontology|id|owner|help|name):(?:"([^"]*)"|'([^']*)'|([^\s"']+)))/g;
    let consumedText = "";
    let cursor = 0;
    let match;

    while ((match = filterClause.exec(searchText)) !== null) {
        const [fullMatch, leadingWhitespace = "", text = "", key = "", quotedDouble, quotedSingle, unquotedValue] =
            match;
        const clauseStart = match.index + leadingWhitespace.length;
        const clauseLength = fullMatch.length - leadingWhitespace.length;
        const value = quotedDouble ?? quotedSingle ?? unquotedValue;

        if (value) {
            clauses.push({ key, value, text });
        }

        consumedText += searchText.slice(cursor, clauseStart);
        consumedText += " ".repeat(clauseLength);
        cursor = clauseStart + clauseLength;
    }

    if (clauses.length === 0) {
        return null;
    }

    consumedText += searchText.slice(cursor);
    const remainder = consumedText.replace(/\s+/g, " ").trim();

    return {
        remainder,
        clauses,
    };
}

function hasExplicitBooleanQuery(searchText: string) {
    const outsideQuotes = searchText.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'/g, "");
    return /\b(?:AND|OR|NOT)\b/.test(outsideQuotes);
}

function translateInlineStructuredSearch(searchText: string) {
    return searchText.replace(
        /(^|\s)((tag|ontology|id|owner|help|name):(?:"([^"]*)"|'([^']*)'|([^\s"']+)))/g,
        (_fullMatch, leadingWhitespace = "", _clause, key = "", quotedDouble, quotedSingle, unquotedValue) => {
            const value = quotedDouble ?? quotedSingle ?? unquotedValue;
            return `${leadingWhitespace}${buildInlineWhooshClause(key, value)}`;
        },
    );
}

function buildMixedStructuredWhooshQuery(searchText: string) {
    const parsed = parseInlineFilterClauses(searchText);
    if (!parsed || !parsed.remainder) {
        return null;
    }

    const translatedClauses = parsed.clauses.map(({ key, value }) => buildInlineWhooshClause(key, value));
    const filtersClause = translatedClauses.length > 1 ? `(${translatedClauses.join(" AND ")})` : translatedClauses[0];
    return `(${parsed.remainder}) AND (${filtersClause})`;
}

const validFilters = computed<Record<string, ValidFilter<string | string[]>>>(() => {
    return {
        name: { placeholder: "name", type: String, handler: contains("name"), menuItem: true },
        ontology: {
            placeholder: "EDAM ontology",
            type: String,
            handler: contains("ontology"),
            datalist: ontologyList.value,
            menuItem: true,
        },
        id: { placeholder: "id", type: String, handler: contains("id"), menuItem: true },
        owner: { placeholder: "repository owner", type: String, handler: contains("owner"), menuItem: true },
        help: { placeholder: "help text", type: String, handler: contains("help"), menuItem: true },
        tag: {
            placeholder: "tag",
            type: "MultiTags",
            handler: contains<string | string[]>("tag", undefined, quoteToolTagValue),
            menuItem: false,
        },
    };
});
// TODO: We need to use double quotes as opposed to the default single quotes in the Filtering class
// (will need to implement this in the Filtering class). We need this because the whoosh query
// requires double quotes for phrases.
// See: https://whoosh.readthedocs.io/en/latest/querylang.html#query
// For now, I've changed the `quoteStrings` param to `false` to avoid issues with the quotes, and added
// a "hint" to the `FilterMenu` help text.
const ToolFilters = computed<Filtering<string | string[]>>(() => new Filtering(validFilters.value, undefined, false));

function normalizePropsToFilterSettings(routeProps: Props): FilterSettings {
    const filters: FilterSettings = {};
    const stringFilters: Array<keyof Pick<Props, "name" | "ontology" | "id" | "owner" | "help">> = [
        "name",
        "ontology",
        "id",
        "owner",
        "help",
    ];

    for (const key of stringFilters) {
        const value = routeProps[key];
        if (value) {
            filters[key] = value;
        }
    }

    const collectStrings = (raw: string | string[] | undefined) =>
        Array.isArray(raw) ? raw.filter(Boolean) : raw ? [raw] : [];

    // Old `?section=…` URLs predate the section→tag migration. Fold them into
    // the `tag` filter so existing bookmarks keep working; if no tag of that
    // name exists the page renders empty just like today.
    const tags = [...collectStrings(routeProps.tag), ...collectStrings(routeProps.section)];
    if (tags.length > 0) {
        filters.tag = tags;
    }

    return filters;
}

function normalizeFilterSettings(settings: FilterSettings): FilterSettings {
    const normalized: FilterSettings = { ...settings };

    if (Array.isArray(normalized.tag)) {
        const tags = normalized.tag.filter(Boolean).map(normalizeToolTagValue);
        if (tags.length > 0) {
            normalized.tag = tags;
        } else {
            delete normalized.tag;
        }
    } else {
        delete normalized.tag;
    }

    return normalized;
}

/** The filters derived from the `filterText` via the `Filtering` class. */
const filterSettings = computed<FilterSettings>(() =>
    normalizeFilterSettings(
        Object.fromEntries(ToolFilters.value.getFiltersForText(filterText.value)) as FilterSettings,
    ),
);

// `FilterMenu` Component Props
const showAdvanced = ref(false);
/** The search the route asks for; the router passes its query as props. */
const routeFilterText = computed(
    () =>
        ToolFilters.value.applyFiltersToText(
            normalizePropsToFilterSettings(props) as Record<string, string | string[]>,
            "",
        ) || props.search,
);
const filterText = ref(routeFilterText.value);
const toolFilterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
const initialFocusDone = ref(false);

// Focus the input element, so that it is ready for user input (user can continue typing as results are filtered)
watch(
    () => toolFilterMenu.value,
    (newVal) => {
        if (newVal && !initialFocusDone.value) {
            newVal.$el?.querySelector("input")?.focus();
            initialFocusDone.value = true;
        }
    },
    { immediate: true },
);

const showFavorites = computed(() => FAVORITES_KEYS.includes(filterText.value.trim()));
const favoritesButtonTitle = computed(() => (showFavorites.value ? "Hide favorite tools" : "Show favorite tools"));
const translatedBooleanWhooshQuery = computed(() =>
    hasExplicitBooleanQuery(filterText.value) ? translateInlineStructuredSearch(filterText.value.trim()) : null,
);
const mixedStructuredWhooshQuery = computed(() =>
    translatedBooleanWhooshQuery.value ? null : buildMixedStructuredWhooshQuery(filterText.value.trim()),
);
const structuredFilterText = computed(() =>
    Object.keys(filterSettings.value).length
        ? ToolFilters.value.applyFiltersToText(filterSettings.value as Record<string, string | string[]>, "").trim()
        : "",
);
const shouldPreserveRawSearchText = computed(
    () =>
        (translatedBooleanWhooshQuery.value || mixedStructuredWhooshQuery.value) &&
        structuredFilterText.value !== filterText.value.trim(),
);

/** The search split into its free text and its structured filters, which the pickers edit
 * while the free text is kept as written. `null` if a picker would change what the search means:
 * boolean expressions and favorites searches only work as a whole. */
const pickerSearch = computed(() => {
    const searchText = filterText.value.trim();
    if (hasExplicitBooleanQuery(searchText)) {
        return null;
    }
    const parsed = parseInlineFilterClauses(searchText);
    const remainder = parsed ? parsed.remainder : searchText;
    if (remainder.split(/\s+/).some((word) => FAVORITES_KEYS.includes(word))) {
        return null;
    }
    return { remainder, clauses: parsed?.clauses ?? [] };
});
const canUseFilterPickers = computed(() => pickerSearch.value !== null);
const pickerFilterText = computed(() => pickerSearch.value?.clauses.map(({ text }) => text).join(" ") ?? "");
const selectedPickerTags = computed(
    () => pickerSearch.value?.clauses.filter(({ key }) => key === "tag").map(({ value }) => value) ?? [],
);

function isSameFilterValue(filter: string, left: string, right: string) {
    const normalizedLeft = normalizeToolTagValue(left);
    const normalizedRight = normalizeToolTagValue(right);
    // Tags are matched case-insensitively by the backend
    return filter === "tag"
        ? normalizedLeft.toLowerCase() === normalizedRight.toLowerCase()
        : normalizedLeft === normalizedRight;
}

function buildFilterClause(filter: string, value: string): InlineFilterClause {
    const normalized = normalizeToolTagValue(value);
    // The inline parser has no escapes: wrap quote-bearing values in the other quote kind
    let quoted = normalized;
    if (normalized.includes('"')) {
        quoted = `'${normalized}'`;
    } else if (/[\s']/.test(normalized)) {
        quoted = `"${escapeQuotedWhooshToken(normalized)}"`;
    }
    // Keep values the caller quoted (e.g. EDAM ids) quoted
    const written = /^".*"$/.test(value.trim()) ? value.trim() : quoted;
    return { key: filter, value: normalized, text: `${filter}:${written}` };
}

/** Toggles `value` like `Filtering.setFilterValue`, leaving every other clause as written:
 * a matching clause is removed, otherwise multi-valued filters gain the value and
 * single-valued filters are replaced by it. */
function toggleFilterClause(clauses: InlineFilterClause[], filter: string, value: string) {
    const matching = clauses.filter(
        ({ key, value: current }) => key === filter && isSameFilterValue(filter, current, value),
    );
    if (matching.length) {
        return clauses.filter((clause) => !matching.includes(clause));
    }
    const multiValued = validFilters.value[filter]?.type === "MultiTags";
    const kept = multiValued ? clauses : clauses.filter(({ key }) => key !== filter);
    return [...kept, buildFilterClause(filter, value)];
}

/** The backend whoosh query based on the current filters (if they can be derived from the text;
 * otherwise the raw search text itself). */
const whooshQuery = computed(
    () =>
        translatedBooleanWhooshQuery.value ||
        mixedStructuredWhooshQuery.value ||
        (Object.keys(filterSettings.value).length ? createWhooshQuery(filterSettings.value) : filterText.value.trim()),
);

/** The tools loaded from the store based on the `whooshQuery`. */
const itemsLoaded = computed<Tool[]>(() => Object.values(toolStore.getToolsById(whooshQuery.value)));

const hasActiveFilters = computed(() => Boolean(filterText.value.trim()));
const clearFiltersLabel = computed(() =>
    pickerSearch.value && !pickerSearch.value.clauses.length ? "Clear search" : "Clear all filters",
);

function clearFilters() {
    filterText.value = "";
}

/** There is currently an active `owner:` filter */
const hasOwnerFilter = computed(() => {
    const ownerFilter = ToolFilters.value.getFilterValue(filterText.value, "owner");
    return typeof ownerFilter === "string" && Boolean(ownerFilter.replace(/^"(.*)"$/, "$1"));
});

type SearchQuery = Record<string, string | string[] | undefined>;

/** The route query for the current search: filters as their own parameters, or else the search text. */
const searchQuery = computed<SearchQuery>(() => {
    if (shouldPreserveRawSearchText.value) {
        return { search: filterText.value.trim() };
    } else if (Object.keys(filterSettings.value).length) {
        return Object.fromEntries(Object.entries(filterSettings.value).filter(([, value]) => value !== undefined));
    } else if (whooshQuery.value) {
        return { search: filterText.value.trim() };
    }
    return {};
});

const routeQuery = computed<SearchQuery>(() => ({
    name: props.name,
    ontology: props.ontology,
    id: props.id,
    owner: props.owner,
    help: props.help,
    tag: props.tag,
    section: props.section,
    search: props.search,
}));

/** Compares queries by value: key order, empty values and single values versus one-item lists do not matter. */
function queryKey(query: SearchQuery) {
    const entries = Object.entries(query)
        .map(([key, value]) => [key, [value ?? []].flat().filter(Boolean)] as const)
        .filter(([, values]) => values.length)
        .sort(([left], [right]) => left.localeCompare(right));
    return JSON.stringify(entries);
}

function searchMatchesRoute() {
    return (
        queryKey(searchQuery.value) === queryKey(routeQuery.value) ||
        filterText.value.trim() === routeFilterText.value.trim()
    );
}

/** The query of the last push until the route reaches it, so a route that is about to change is not compared against. */
let pendingRouteKey: string | undefined;

// Back, forward and links to this page change only the query, so the search follows it
watch(
    () => queryKey(routeQuery.value),
    (routeKey) => {
        const ownPush = routeKey === pendingRouteKey;
        pendingRouteKey = undefined;
        if (!ownPush && !searchMatchesRoute()) {
            filterText.value = routeFilterText.value;
        }
    },
);

// As soon as we have filters creating the whoosh query, or a raw search text, push search to router
watch(
    () => whooshQuery.value,
    async (newQuery) => {
        const searchKey = queryKey(searchQuery.value);
        const inRoute = pendingRouteKey === undefined ? searchMatchesRoute() : searchKey === pendingRouteKey;
        if (!inRoute) {
            pendingRouteKey = searchKey;
            const query = searchQuery.value as Record<string, string | string[]>;
            Promise.resolve(
                router.push(Object.keys(query).length ? { path: "/tools/list", query } : { path: "/tools/list" }),
            ).then((failure) => {
                if (failure && pendingRouteKey === searchKey) {
                    pendingRouteKey = undefined;
                }
            });
        }
        await toolStore.fetchTools(newQuery);
    },
);

// The component mounts with the whooshQuery already generated; perform fetch!
const loadingTags = ref(true);
const tagsError = ref(false);
toolStore
    .fetchToolTagsMapping()
    .catch(() => {
        tagsError.value = true;
    })
    .finally(() => {
        loadingTags.value = false;
    });
toolStore.fetchTools(whooshQuery.value);

function applyFilter(filter: string, value: string | string[]) {
    const search = pickerSearch.value;
    if (!search) {
        filterText.value = ToolFilters.value.setFilterValue(filterText.value, filter, value);
        return;
    }
    // `Filtering` would drop the free text, fold words that follow a filter into its value
    // and merge repeated filters, so the clauses are edited as written instead.
    const clauses = [value].flat().reduce((current, item) => toggleFilterClause(current, filter, item), search.clauses);
    filterText.value = [search.remainder, ...clauses.map(({ text }) => text)].filter(Boolean).join(" ");
}

function onToggleView(newView: ListViewMode) {
    userStore.setListViewPreference("tools", newView);
}
</script>

<template>
    <section class="tools-list">
        <div class="mb-2">
            <div class="d-flex align-items-center justify-content-between flex-gapx-1">
                <Heading h1 separator inline size="lg" class="flex-grow-1 m-0">
                    <span>{{ localize(isCompact ? "Discover Tools" : "Discover Tools in this Galaxy") }}</span>
                </Heading>

                <GButton
                    size="small"
                    outline
                    tooltip
                    tooltip-placement="bottom"
                    :disabled="loading"
                    color="blue"
                    title="Discover Tool EDAM Ontologies"
                    to="/tools/list/ontologies">
                    <FontAwesomeIcon :icon="faSitemap" />
                    Ontologies
                </GButton>
            </div>

            <div class="d-flex flex-nowrap align-items-center flex-gapx-1 py-2">
                <FilterMenu
                    ref="toolFilterMenu"
                    v-model:filter-text="filterText"
                    v-model:show-advanced="showAdvanced"
                    class="w-100"
                    name="Tools"
                    placeholder="search tools"
                    :debounce-delay="400"
                    :filter-class="ToolFilters"
                    :autocomplete-values="tagAutocompleteValues"
                    autocomplete-prefix="tag:"
                    has-help
                    :loading="loading">
                    <template v-slot:menu-help-text>
                        <div>
                            <p>
                                You can use this Advanced Tool Search Panel to find tools by applying search filters,
                                with the results showing up in the center panel.
                            </p>

                            <div>
                                Hints:
                                <ul>
                                    <li>
                                        <i>
                                            Clicking on the Ontology, Owner, or Tag labels in the search results will
                                            activate the matching filter.
                                        </i>
                                    </li>
                                    <li>
                                        <i>
                                            To find exact matches, you need to use double quotes (e.g.:
                                            <code>"Get Data"</code>) around the search term.
                                        </i>
                                    </li>
                                    <li>
                                        <i>
                                            You can write explicit boolean tag expressions directly in the search bar,
                                            for example <code>tag:collection_ops OR tag:data_cleanup</code>. Typing
                                            <code>tag:</code> will also suggest known curated tags.
                                        </i>
                                    </li>
                                </ul>
                            </div>

                            <p>The available tool search filters are:</p>
                            <dl>
                                <dt><code>name</code></dt>
                                <dd>The tool name (stored as tool.name + tool.description in the XML)</dd>
                                <dt><code>ontology</code></dt>
                                <dd>
                                    This is the EDAM ontology term that is associated with the tool. Example inputs:
                                    <i>"topic_3174"</i> or <i>"operation_0324"</i>
                                </dd>
                                <dt><code>id</code></dt>
                                <dd>The tool id (taken from its XML)</dd>
                                <dt><code>owner</code></dt>
                                <dd>
                                    For the tools that have been installed from the
                                    <a href="https://toolshed.g2.bx.psu.edu/" target="_blank">ToolShed</a>
                                    , this <i>owner</i> filter allows you to search for tools from a specific ToolShed
                                    repository <b>owner</b>.
                                </dd>
                                <dt><code>tag</code></dt>
                                <dd>
                                    A curated tool tag. Type it directly in the search bar, for example
                                    <code>tag:foo</code>, or use boolean expressions such as
                                    <code>tag:foo OR tag:bar</code>. Multi-word tags should be quoted, for example
                                    <code>tag:"data cleanup"</code>.
                                </dd>
                                <dt><code>help text</code></dt>
                                <dd>
                                    This is like a keyword search: you can search for keywords that might exist in a
                                    tool's help text. An example input:
                                    <i>"genome, RNA, minimap"</i>
                                </dd>
                            </dl>
                            <p>Examples:</p>
                            <ul>
                                <li>
                                    Match tools tagged with either collection work or cleanup:
                                    <code>tag:collection_ops OR tag:data_cleanup</code>
                                </li>
                                <li>
                                    Match a multi-word tag exactly:
                                    <code>tag:"data cleanup"</code>
                                </li>
                            </ul>
                        </div>
                    </template>
                </FilterMenu>

                <GButton
                    v-if="!showAdvanced && !isAnonymous"
                    id="show-favorites"
                    class="text-nowrap"
                    tooltip
                    :title="favoritesButtonTitle"
                    :pressed="showFavorites"
                    outline
                    color="blue"
                    @click="filterText = showFavorites ? '' : '#favorites'">
                    <FontAwesomeIcon :icon="faStar" fixed-width />
                    Favorites
                </GButton>
            </div>

            <ToolsListSectionFilters
                :filter-class="ToolFilters"
                :filter-text="pickerFilterText"
                :disabled="loading || !canUseFilterPickers"
                @apply-filter="applyFilter">
                <template v-slot:tag-filter>
                    <ToolsListTagFilter
                        :tags="tagAutocompleteValues"
                        :loading="loadingTags"
                        :error="tagsError"
                        :selected-tags="selectedPickerTags"
                        :disabled="!canUseFilterPickers"
                        @toggle-tag="applyFilter('tag', $event)" />
                </template>

                <template v-slot:list-view-controls>
                    <!-- TODO: This div here and in ListHeader.vue needs to be a reusable component -->
                    <div class="d-flex flex-gapx-1 align-items-center">
                        <span class="tools-list-display-label">Display:</span>
                        <GButtonGroup>
                            <GButton
                                id="view-grid"
                                tooltip
                                title="Grid view"
                                size="small"
                                :pressed="currentListViewMode === 'grid'"
                                outline
                                color="blue"
                                @click="onToggleView('grid')">
                                <FontAwesomeIcon :icon="faGripVertical" />
                            </GButton>

                            <GButton
                                id="view-list"
                                tooltip
                                title="List view"
                                size="small"
                                :pressed="currentListViewMode === 'list'"
                                outline
                                color="blue"
                                @click="onToggleView('list')">
                                <FontAwesomeIcon :icon="faBars" />
                            </GButton>
                        </GButtonGroup>
                    </div>
                </template>
            </ToolsListSectionFilters>

            <div class="d-flex flex-wrap align-items-center flex-gapx-1 mt-1">
                <small v-if="selectedPickerTags.length" class="text-muted"> Tools must match all selected tags. </small>
                <small v-if="!canUseFilterPickers" class="text-muted">
                    Edit this search in the search field to preserve its conditions.
                </small>
                <GButton
                    v-if="hasActiveFilters"
                    data-description="clear-all-tool-filters"
                    size="small"
                    transparent
                    @click="clearFilters">
                    {{ clearFiltersLabel }}
                </GButton>
            </div>
        </div>

        <div class="tools-list-body">
            <GAlert v-if="!loading && !itemsLoaded.length && hasActiveFilters" variant="info" show>
                <p class="mb-2">No tools match your search. Try removing a filter or using a broader search term.</p>
                <GButton size="small" outline @click="clearFilters">Clear filters and show all tools</GButton>
            </GAlert>
            <ToolsListTable
                v-else
                :tools="itemsLoaded"
                :loading="loading"
                :has-owner-filter="hasOwnerFilter"
                :grid-view="currentListViewMode === 'grid'"
                @apply-filter="applyFilter" />
        </div>
    </section>
</template>

<style lang="scss" scoped>
@import "@/style/scss/_breakpoints.scss";

// The list loads more as its own window scrolls, so on a phone the rows above it are kept few.
@include compact-viewport {
    .tools-list-display-label {
        display: none;
    }
}

.tools-list {
    display: flex;
    flex-flow: column;

    .tools-list-body {
        display: flex;
        flex-direction: column;
        overflow-y: auto;
    }
}
</style>
