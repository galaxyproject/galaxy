<script setup lang="ts">
import { faEye, faEyeSlash } from "@fortawesome/free-regular-svg-icons";
import { faArrowDown, faWrench } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed, nextTick, ref, watch } from "vue";

import { useToolRouting } from "@/composables/route";
import { useCanRequestToolInstallation } from "@/composables/toolInstallationRequest";
import { useFavoriteSearchResults, useToolPanelFavorites } from "@/composables/toolPanelFavorites";
import { useUploadMethodModal } from "@/composables/upload/useUploadMethodModal";
import type { Tool, ToolPanelItem, ToolSection as ToolSectionType, ToolSectionLabel } from "@/stores/toolStore";
import { useToolStore } from "@/stores/toolStore";
import localize from "@/utils/localization";

import { MY_PANEL_VIEW_ID, PANEL_LABEL_IDS } from "./panelViews";
import {
    buildToolEntries,
    buildToolLabel,
    buildToolSection,
    countUniqueToolsInList,
    countUniqueToolsInPanel,
    FAVORITES_KEYS,
    filterPanelByToolIds,
    filterTools,
    getValidPanelItems,
    getValidToolsInEachSection,
    getVisibleTools,
    MIN_TOOL_QUERY_LENGTH,
    TOOL_SEARCH_RESULTS_LIMIT,
    UNSECTIONED_SECTION,
} from "./utilities";

import GButton from "../BaseComponents/GButton.vue";
import ToolInstallationRequestForm from "../Tool/ToolInstallationRequestForm.vue";
import ToolSearch from "./Common/ToolSearch.vue";
import ToolSection from "./Common/ToolSection.vue";
import MyToolsLanding from "./MyToolsLanding.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import DidYouMean from "@/components/Common/DidYouMean.vue";

/** Section IDs that are only valid for the workflow editor toolbox, and should be excluded from the regular toolbox. */
const WORKFLOW_ONLY_SECTION_IDS = ["expression_tools"];

const canRequestToolInstallation = useCanRequestToolInstallation();
const { openUploadModal } = useUploadMethodModal();
const { routeToTool } = useToolRouting();

const showToolInstallationRequestForm = ref(false);
const showRequestToolButton = computed(() => !props.workflow && canRequestToolInstallation.value);

const emit = defineEmits<{
    (e: "update:show-favorites", value: boolean): void;
    (e: "onInsertTool", toolId: string, toolName: string): void;
}>();

interface Props {
    /** Whether this is the toolbox in the workflow editor
     * @default false
     */
    workflow?: boolean;

    /** Whether to use a search worker for searching tools
     * @default true
     */
    useSearchWorker?: boolean;

    /** This is used to automatically apply the "#favorites"
     * filter when this prop is true.
     * @default false
     */
    showFavorites?: boolean;

    /** Whether this is the `My Tools` panel
     * @default false
     */
    favoritesDefault?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    workflow: false,
    useSearchWorker: true,
    showFavorites: false,
    favoritesDefault: false,
});

const query = ref("");
const toolSearch = ref<InstanceType<typeof ToolSearch> | null>(null);
const queryPending = ref(false);
const showSections = ref(props.workflow);
const results = ref<string[]>([]);
const showAllResults = ref(false);
const resultPanel = ref<Record<string, Tool | ToolSectionType> | null>(null);
const closestTerm = ref<string | null>(null);

const toolStore = useToolStore();

const { currentPanelView, currentToolSections, defaultPanelView, toolSections } = storeToRefs(toolStore);
const hasResults = computed(() => results.value.length > 0);
const queryTooShort = computed(() => query.value && query.value.trim().length < MIN_TOOL_QUERY_LENGTH);
const queryFinished = computed(() => query.value && queryPending.value != true);
const showMyToolsLanding = computed(() => props.favoritesDefault && !query.value);

// Watchers for `query` (when to apply/remove favorites, reset filter etc.)
watch(
    () => query.value,
    () => {
        queryPending.value = true;
        showAllResults.value = false;
        if (!props.favoritesDefault) {
            if (FAVORITES_KEYS.includes(query.value)) {
                emit("update:show-favorites", true);
            } else {
                emit("update:show-favorites", false);
            }
        }
    },
);
watch(
    () => props.showFavorites,
    (newValue) => {
        if (!props.favoritesDefault) {
            if (newValue) {
                query.value = "#favorites";
            } else {
                query.value = "";
            }
        }
    },
);
watch(
    () => currentPanelView.value,
    () => {
        query.value = "";
    },
);

/**
 * `toolsById` from `toolStore`
 *
 * Although, in the case of `props.workflow` (workflow editor toolbox),
 * it only has tools that are valid for the workflow editor.
 */
const localToolsById = computed(() => {
    if (toolStore.toolsById && Object.keys(toolStore.toolsById).length > 0) {
        return getVisibleTools(toolStore.toolsById, props.workflow, !props.workflow ? WORKFLOW_ONLY_SECTION_IDS : []);
    }
    return {};
});

const localToolIds = computed(() => new Set(Object.keys(localToolsById.value)));

/**
 * `currentToolSections` from `toolStore`
 *
 * Although, in the case of `props.workflow` (workflow editor toolbox),
 * it only has sections that are valid for the workflow editor.
 */
const localSectionsById = computed<Record<string, ToolPanelItem>>(() => {
    // Looking within each `ToolSection`, and filtering on child elements
    const sectionEntries = getValidToolsInEachSection(localToolIds.value, currentToolSections.value);

    // Looking at each item in the panel now (not within each child)
    return getValidPanelItems(sectionEntries, localToolIds.value, !props.workflow ? WORKFLOW_ONLY_SECTION_IDS : []);
});

/**
 * Same as `localSectionsById` except for the default panel view.
 *
 * This is used mainly to show a sectioned results view in the `My Tools` panel when there is a search query, since the
 * `My Tools` panel doesn't have sections of it's own; so we use the default view's sections as the section for each result.
 *
 * @returns
 * - `toolSections[defaultPanelView]` from `toolStore` - if the `defaultPanelView` is set
 * - `null` if the `defaultPanelView` is not set or if it doesn't have sections in `toolSections`
 */
const defaultSectionsById = computed<Record<string, ToolPanelItem> | null>(() => {
    const defaultPanelSections =
        toolSections.value["default"] ||
        (defaultPanelView.value && defaultPanelView.value !== MY_PANEL_VIEW_ID
            ? toolSections.value[defaultPanelView.value]
            : null);
    if (!defaultPanelSections) {
        return null;
    }

    // Looking within each `default` view `ToolSection`, and filtering on child elements
    const sectionEntries = getValidToolsInEachSection(localToolIds.value, defaultPanelSections);
    const validSections = getValidPanelItems(
        sectionEntries,
        localToolIds.value,
        !props.workflow ? WORKFLOW_ONLY_SECTION_IDS : [],
    );
    return Object.keys(validSections).length > 0 ? validSections : null;
});

const myToolsDefaultSectionsById = computed(() => defaultSectionsById.value || localSectionsById.value);

// Use composable for favorites and recent tools — we only need the bits that
// drive the search-results split (favorites get their own section in mixed
// results). The full My-Tools landing state lives inside `MyToolsLanding.vue`.
const { favoritesCollapsed, favoriteToolIdSet, recentToolIdsToShowSet } = useToolPanelFavorites(localToolsById);

// Favorites are always kept; other results are capped to the top-ranked ones unless the user shows all.
const displayedResults = computed(() => {
    if (showAllResults.value) {
        return results.value;
    }
    let nonFavoriteCount = 0;
    return results.value.filter(
        (id) => favoriteToolIdSet.value.has(id) || nonFavoriteCount++ < TOOL_SEARCH_RESULTS_LIMIT,
    );
});
const hiddenResultsCount = computed(() => results.value.length - displayedResults.value.length);

// Use composable for search results filtering
const { favoriteResults, nonFavoriteResults, hasMixedResults } = useFavoriteSearchResults(
    displayedResults,
    favoriteToolIdSet,
);

const toolsCount = computed(() =>
    countUniqueToolsInPanel(
        defaultSectionsById.value || localSectionsById.value,
        countUniqueToolsInList(toolsList.value),
    ),
);

const resultsSet = computed(() => new Set(displayedResults.value));
const nonFavoriteResultsSet = computed(() => new Set(nonFavoriteResults.value));

/**
 * A panel with just one section that has all tools in it. Only used in the case that
 * `defaultSectionsById` is `null` (`default` panel view doesn't exist or doesn't have sections yet)
 */
const allToolsPanel = computed(() => {
    return {
        [PANEL_LABEL_IDS.ALL_TOOLS_SECTION]: {
            model_class: "ToolSection",
            id: PANEL_LABEL_IDS.ALL_TOOLS_SECTION,
            name: localize("All tools"),
            tools: Object.keys(localToolsById.value),
        },
    } as Record<string, Tool | ToolSectionType>;
});

/** The `currentPanel` which will be used by the tool search to search tools */
const searchPanelSections = computed(() => {
    if (props.favoritesDefault) {
        return defaultSectionsById.value || allToolsPanel.value;
    }
    return localSectionsById.value;
});

const toolsList = computed(() => Object.values(localToolsById.value));

/**
 * For search results, this creates a panel which - if results are not mixed between favorite
 * and non-favorite tools - contains just the tools that are in the search results; if
 * results are mixed, it creates two sections: one for favorite results and one for non-favorite results.
 */
const flatResultsPanel = computed<Record<string, Tool | ToolSectionLabel> | null>(() => {
    if (!hasResults.value) {
        return null;
    }

    if (!hasMixedResults.value) {
        return filterTools(localToolsById.value, displayedResults.value);
    }

    const entries: Array<[string, Tool | ToolSectionLabel]> = [];
    entries.push([
        PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL,
        buildToolLabel(PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL, localize("Favorites")),
    ]);
    if (!favoritesCollapsed.value) {
        entries.push(...buildToolEntries(favoriteResults.value, localToolsById.value));
    }
    entries.push([
        PANEL_LABEL_IDS.SEARCH_RESULTS_LABEL,
        buildToolLabel(PANEL_LABEL_IDS.SEARCH_RESULTS_LABEL, localize("Search results")),
    ]);
    entries.push(...buildToolEntries(nonFavoriteResults.value, localToolsById.value));
    return Object.fromEntries(entries);
});

/**
 * For tool search results, this returns a results panel.
 */
const sectionedResultsPanel = computed<Record<string, ToolPanelItem> | null>(() => {
    if (!hasResults.value) {
        return null;
    }

    /** The base panel to filter results from.
     *
     * If `props.favoritesDefault` is true, we use the `default` panel view's sections
     * from `toolStore` as the base panel to filter results from.
     * Otherwise, we use the `resultPanel` returned from the search.
     */
    const basePanel =
        props.favoritesDefault && defaultSectionsById.value ? defaultSectionsById.value : resultPanel.value;
    if (!basePanel) {
        return null;
    }

    if (!hasMixedResults.value) {
        return (props.favoritesDefault && defaultSectionsById.value) || hiddenResultsCount.value > 0
            ? filterPanelByToolIds(basePanel, resultsSet.value)
            : basePanel;
    }

    const otherResultsPanel = filterPanelByToolIds(basePanel, nonFavoriteResultsSet.value);
    const favoritesSection = buildToolSection(
        PANEL_LABEL_IDS.FAVORITES_RESULTS_SECTION,
        localize("Favorites"),
        favoriteResults.value,
    );
    return {
        [PANEL_LABEL_IDS.FAVORITES_RESULTS_SECTION]: favoritesSection,
        ...otherResultsPanel,
    };
});

/**
 * If not searching or no results, we show all tools in sections (default)
 *
 * If we have results for search, we show tools in sections or just tools,
 * based on whether `showSections` is true or false
 */
const localPanel = computed<Record<string, ToolPanelItem> | null>(() => {
    // The "My Tools" landing page is rendered by <MyToolsLanding> directly
    // (mounted on `showMyToolsLanding`); this computed only feeds the default
    // / workflow panels and the search-results pane.

    // There is a search query and results, show the search results panel (sectioned or flat based on `showSections`)
    if (hasResults.value) {
        if (showSections.value) {
            return sectionedResultsPanel.value || flatResultsPanel.value;
        } else {
            return flatResultsPanel.value;
        }
    }
    if (props.favoritesDefault) {
        return {};
    }
    return localSectionsById.value;
});

const buttonIcon = computed(() => (showSections.value ? faEyeSlash : faEye));
const buttonText = computed(() => (showSections.value ? localize("Hide Sections") : localize("Show Sections")));

function onToolClick(tool: Tool, evt: Event) {
    if (!props.workflow) {
        if (tool.id === "upload1") {
            evt.preventDefault();
            void openUploadModal();
        } else if (tool.form_style === "regular") {
            evt.preventDefault();
            // encode spaces in tool.id
            routeToTool(tool.id);
        }
    } else {
        evt.preventDefault();
        emit("onInsertTool", tool.id, tool.name);
    }
}

function onResults(
    idResults: string[] | null,
    sectioned: Record<string, Tool | ToolSectionType> | null,
    closestMatch: string | null = null,
) {
    if (idResults !== null && idResults.length > 0) {
        results.value = idResults;
        resultPanel.value = sectioned;
        if (sectioned === null) {
            showSections.value = false;
        }
    } else {
        results.value = [];
        resultPanel.value = null;
    }
    closestTerm.value = closestMatch;
    queryPending.value = false;
}

function onSectionFilter(filter: string) {
    if (query.value !== filter) {
        query.value = filter;
        if (!showSections.value) {
            onToggle();
        }
    } else {
        query.value = "";
    }
}

function onSearchQuery(q: string) {
    query.value = q;
}

/** The suggestion button unmounts once applied, so focus goes back to the search input. */
async function onSuggestionSelect(term: string) {
    query.value = term;
    await nextTick();
    toolSearch.value?.focusInput();
}

function onToggle() {
    showSections.value = !showSections.value;
}

function openToolInstallationRequestForm() {
    showToolInstallationRequestForm.value = true;
}

/**
 * The favorites-results header (split section in mixed search results) honours
 * the same collapsed state as the My Tools landing's Favorites label, so the
 * user's preference carries between landing and search-result views.
 */
const collapsedLabels = computed(() => {
    if (props.favoritesDefault) {
        return {
            [PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL]: favoritesCollapsed.value,
        };
    }
    return null;
});

function onLabelToggle(labelId: string) {
    if (!props.favoritesDefault) {
        return;
    }
    if (labelId === PANEL_LABEL_IDS.FAVORITES_LABEL || labelId === PANEL_LABEL_IDS.FAVORITES_RESULTS_LABEL) {
        favoritesCollapsed.value = !favoritesCollapsed.value;
    }
}
</script>

<template>
    <div class="unified-panel" data-description="panel toolbox">
        <div class="unified-panel-controls">
            <ToolSearch
                ref="toolSearch"
                :current-panel-view="currentPanelView"
                :placeholder="localize('search tools')"
                :tools-list="toolsList"
                :current-panel="searchPanelSections"
                :query="query"
                :query-pending="queryPending"
                :use-worker="useSearchWorker"
                @onQuery="onSearchQuery"
                @onResults="onResults" />
            <section>
                <div v-if="hasResults && resultPanel" class="pb-2">
                    <GButton
                        size="small"
                        class="w-100 d-block"
                        data-description="toggle sections in tool search results"
                        @click="onToggle">
                        <FontAwesomeIcon :icon="buttonIcon" />
                        <span class="mr-1">{{ buttonText }}</span>
                    </GButton>
                </div>
                <div v-else-if="queryTooShort" class="pb-2">
                    <GAlert show class="mb-0" variant="info">Search term is too short</GAlert>
                </div>
                <div v-else-if="queryFinished && !hasResults" class="pb-2">
                    <GAlert show class="mb-0" role="status" variant="warning">No results found</GAlert>
                    <div v-if="showRequestToolButton" class="mt-2">
                        <GButton
                            size="small"
                            class="w-100"
                            data-description="request tool installation button"
                            @click="openToolInstallationRequestForm">
                            <FontAwesomeIcon :icon="faWrench" class="mr-1" />
                            {{ localize("Request Tool Installation") }}
                        </GButton>
                    </div>
                </div>
                <DidYouMean :class="{ 'pb-2': closestTerm }" :term="closestTerm" @select="onSuggestionSelect" />
            </section>
        </div>

        <ToolInstallationRequestForm
            v-if="showToolInstallationRequestForm"
            v-model:show="showToolInstallationRequestForm" />

        <div class="unified-panel-body">
            <div class="toolMenuContainer">
                <MyToolsLanding
                    v-if="showMyToolsLanding"
                    :local-tools-by-id="localToolsById"
                    :default-sections-by-id="myToolsDefaultSectionsById"
                    :local-sections-by-id="localSectionsById"
                    :tools-count="toolsCount"
                    @onClick="onToolClick"
                    @onFilter="onSectionFilter"
                    @onLabelToggle="onLabelToggle" />
                <div v-else-if="localPanel" class="toolMenu">
                    <ToolSection
                        v-for="(panelItem, key) in localPanel"
                        :key="key"
                        :category="panelItem"
                        :query-filter="hasResults ? query : undefined"
                        :has-filter-button="
                            hasResults &&
                            currentPanelView === 'default' &&
                            panelItem.id !== PANEL_LABEL_IDS.FAVORITES_RESULTS_SECTION &&
                            panelItem.id !== UNSECTIONED_SECTION.id
                        "
                        :search-active="hasResults"
                        :show-favorite-button="recentToolIdsToShowSet.has(panelItem.id)"
                        :collapsed-labels="collapsedLabels"
                        @onClick="onToolClick"
                        @onFilter="onSectionFilter"
                        @onLabelToggle="onLabelToggle" />
                    <div
                        v-if="hiddenResultsCount > 0 && !showAllResults"
                        class="mr-auto d-flex justify-content-center align-items-center mt-1">
                        <i class="mr-1">Loaded {{ displayedResults.length }} out of {{ results.length }} tools</i>
                        <GButton
                            data-description="show all tool search results button"
                            size="small"
                            tooltip
                            title="Show all"
                            aria-label="Show all"
                            transparent
                            @click="showAllResults = true">
                            <FontAwesomeIcon :icon="faArrowDown" />
                        </GButton>
                    </div>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.toolTitle {
    overflow-wrap: anywhere;
}
.tool-panel-empty {
    padding: 0.5rem;
}
</style>
