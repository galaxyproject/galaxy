<script setup lang="ts">
import { faCheck } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BPagination } from "bootstrap-vue";
import { computed, onMounted, ref, watch } from "vue";

import {
    type CuratedWorkflow,
    type CuratedWorkflowCollection,
    type CuratedWorkflowSortBy,
    type CuratedWorkflowSource,
    loadCuratedWorkflows,
} from "@/api/curatedWorkflows";
import { curatedHelpHtml, curatedWorkflowFilters } from "@/components/Workflow/List/curatedFilters";
import { useConfig } from "@/composables/config";
import { useFilterTextValidation } from "@/composables/filterTextValidation";
import { Toast } from "@/composables/toast";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import { useUserStore } from "@/stores/userStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import CuratedCollectionChips from "./CuratedCollectionChips.vue";
import CuratedWorkflowCard from "./CuratedWorkflowCard.vue";
import WorkflowListTabs from "./WorkflowListTabs.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import GOverlay from "@/components/BaseComponents/GOverlay.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import Heading from "@/components/Common/Heading.vue";
import ListHeader from "@/components/Common/ListHeader.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import ExternalLink from "@/components/ExternalLink.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import WorkflowListActions from "@/components/Workflow/List/WorkflowListActions.vue";
import ToolInstallationRequestDialog from "@/components/Workflow/ToolInstallationRequestDialog.vue";

const IWC_URL = "https://iwc.galaxyproject.org";

const breadcrumbItems = [{ title: "Workflows" }];

// Only the iwc source orders by runnability. In local mode the server's default
// is plain newest-first, which ListHeader's own initial "Update time" already
// describes truthfully, so there's no separate default to offer.
const RECOMMENDED_SORT = {
    label: localize("Recommended"),
    title: localize("Workflows that can run on this Galaxy first, then those needing the fewest tools"),
};

const userStore = useUserStore();
const { config, isConfigLoaded } = useConfig();

const limit = ref(24);
const offset = ref(0);
const loading = ref(true);
const overlay = ref(false);
const filterText = ref("");
const showAdvanced = ref(false);
const filterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(filterText, filterMenu, {
    showAdvanced,
});
const workflows = ref<CuratedWorkflow[]>([]);
const collections = ref<CuratedWorkflowCollection[]>([]);
const totalWorkflows = ref(0);
const source = ref<CuratedWorkflowSource | null>(null);
const isIwcCatalog = computed(() => config.value?.curated_workflows_source === "iwc");
const message = ref<string | null>(null);
const loadError = ref<string | null>(null);
// Plain counter, not a ref: it guards which response may write state and must
// never itself be reactive.
let loadGeneration = 0;

const workflowFilters = computed(() => curatedWorkflowFilters(isIwcCatalog.value));

const { invalidFilters, isSurroundedByQuotes, hasInvalidFilters, validatedFilterText } = useFilterTextValidation(
    workflowFilters,
    filterText,
);

// A `collection:` term or its `c:` alias, with a quoted or bare value.
const COLLECTION_TERM = /(^|\s)(?:collection|c):(?:'[^']*'|"[^"]*"|\S+)/gi;

/** The collection the filter text narrows to, if any, without quotes and case-folded for comparison. */
const activeCollection = computed(() => {
    const value =
        workflowFilters.value.getFilterValue(filterText.value, "collection") ??
        workflowFilters.value.getFilterValue(filterText.value, "c");
    return typeof value === "string" ? value.replace(/^(['"])(.*)\1$/, "$2").toLowerCase() : null;
});

const RUNNABLE_TERM = /(^|\s)is:runnable(?=\s|$)/gi;
const runnableOnly = computed(() => new RegExp(RUNNABLE_TERM.source, "i").test(filterText.value));
/** Nothing but the runnable filter, so an empty result says something about this Galaxy, not the query. */
const onlyRunnableFilter = computed(() => filterText.value.trim().toLowerCase() === "is:runnable");

/** Edits the text directly, like `toggleCollection`, so free text typed alongside survives. */
function toggleRunnable() {
    const rest = filterText.value.replace(RUNNABLE_TERM, "$1").replace(/\s+/g, " ").trim();
    filterText.value = runnableOnly.value ? rest : `${rest} is:runnable`.trim();
}

/** The catalog workflow whose missing tools the user is asking the admins for; one dialog serves every card. */
const toolRequestFor = ref<CuratedWorkflow | null>(null);
// Only for this visit: the admins' answer arrives as a notification, and the card clears once they install.
const toolsRequestedFor = ref(new Set<string>());

function onToolsRequested() {
    if (toolRequestFor.value) {
        toolsRequestedFor.value.add(toolRequestFor.value.id);
    }
    Toast.success("Installation request sent. Check your notifications for updates.");
}

const currentPage = computed(() => Math.floor(offset.value / limit.value) + 1);
const currentListViewMode = computed(() => userStore.currentListViewPreferences.workflows || "grid");
const defaultSortOption = computed(() => (isIwcCatalog.value ? RECOMMENDED_SORT : undefined));
// Null until the user picks a sort, and again once they pick "Recommended".
// Only an unsorted request gets the server's default order, which in iwc mode
// puts workflows that run here first. ListHeader keeps no persisted sort
// preference, so there is none to honour.
const explicitSort = ref<{ sortBy: CuratedWorkflowSortBy; sortDesc: boolean } | null>(null);

// Only consulted after the template's earlier branches have ruled out loading,
// errors and the preparing/unavailable states, so these say nothing about them.
const noItems = computed(() => totalWorkflows.value === 0 && !filterText.value);
const noResults = computed(() => totalWorkflows.value === 0 && Boolean(filterText.value));

async function load(overlayLoading = false) {
    // Bumped before the invalid-filter return, not after: typing a bad filter has
    // to retire whatever is already in flight, or that older response lands later
    // and repopulates the list underneath an invalid query.
    const generation = ++loadGeneration;

    if (hasInvalidFilters.value) {
        overlay.value = false;
        loading.value = false;
        return;
    }

    if (overlayLoading) {
        overlay.value = true;
    } else {
        loading.value = true;
    }

    try {
        const data = await loadCuratedWorkflows({
            search: searchText(),
            sortBy: explicitSort.value?.sortBy,
            sortDesc: explicitSort.value?.sortDesc,
            limit: limit.value,
            offset: offset.value,
        });

        if (generation !== loadGeneration) {
            return;
        }

        workflows.value = data.workflows ?? [];
        collections.value = data.collections ?? [];
        totalWorkflows.value = data.total_matches;
        source.value = data.source;
        message.value = data.message ?? null;
        loadError.value = null;

        // The catalog can shrink under a paged-in user (a refresh drops entries, an
        // owner unpublishes). Landing past the end returns a real total with no rows,
        // which no empty state covers, so step back to the last page that exists.
        if (totalWorkflows.value > 0 && workflows.value.length === 0 && offset.value >= totalWorkflows.value) {
            offset.value = Math.max(0, (Math.ceil(totalWorkflows.value / limit.value) - 1) * limit.value);
            await load(true);
            return;
        }
    } catch (e) {
        if (generation !== loadGeneration) {
            return;
        }
        // Kept on screen rather than only toasted: reaching this page with the
        // feature disabled is a 403, and a bare toast would leave a blank page.
        loadError.value = errorMessageAsString(e);
        Toast.error(`Failed to load curated workflows: ${loadError.value}`);
    } finally {
        if (generation === loadGeneration) {
            overlay.value = false;
            loading.value = false;
        }
    }
}

/** Only called once invalid filters are ruled out. The server parses the whole query itself, and
 * rebuilding it from the parsed filters would drop any free text typed alongside them. */
function searchText() {
    return isSurroundedByQuotes.value ? filterText.value.slice(1, -1) : filterText.value;
}

function updateFilterValue(filterKey: string, newValue: any) {
    filterText.value = workflowFilters.value.setFilterValue(filterText.value, filterKey, newValue);
}

/** One collection at a time, as on iwc.galaxyproject.org: picking the active one again clears it.
 * Edits the text directly rather than through `setFilterValue`, which rebuilds the query from its
 * parsed filters and so would drop free text and leave a `c:` term behind. */
function toggleCollection(name: string) {
    const wasActive = activeCollection.value === name.toLowerCase();
    const rest = filterText.value.replace(COLLECTION_TERM, "$1").replace(/\s+/g, " ").trim();
    filterText.value = wasActive ? rest : `${rest} collection:'${name}'`.trim();
}

async function onPageChange(page: number) {
    offset.value = (page - 1) * limit.value;
    await load(true);
}

function onSortChanged(sortBy: string, sortDesc: boolean) {
    explicitSort.value = { sortBy: sortBy as CuratedWorkflowSortBy, sortDesc };
}

function onSortDefault() {
    explicitSort.value = null;
}

watch([filterText, explicitSort], async () => {
    offset.value = 0;
    await load(true);
});

// No route watcher is needed: Analysis.vue keys <router-view> on the full path,
// so switching tabs remounts this component.
onMounted(() => load());
</script>

<template>
    <div id="curated-workflows-list" class="workflows-list p-1">
        <div id="curated-workflows-list-header" class="workflows-list-header collapsible-search-group mb-2">
            <BreadcrumbHeading :items="breadcrumbItems">
                <WorkflowListActions />
            </BreadcrumbHeading>

            <WorkflowListTabs active="curated" />

            <div v-if="source === 'iwc'" id="curated-workflows-source-note" class="text-muted mb-2">
                <span v-localize>
                    These workflows come from the Intergalactic Workflow Commission (IWC). Import one to add it to this
                    Galaxy, or browse the full gallery at
                </span>
                <ExternalLink :href="IWC_URL">iwc.galaxyproject.org</ExternalLink>
            </div>
            <div v-else-if="source === 'local'" id="curated-workflows-source-note" class="text-muted mb-2">
                <span v-localize>Workflows curated for this Galaxy.</span>
            </div>

            <div v-if="source === 'iwc'" class="curated-workflow-quick-filters d-flex align-items-start mb-2">
                <GButton
                    id="curated-runnable-toggle"
                    class="flex-shrink-0"
                    size="small"
                    color="blue"
                    outline
                    :pressed="runnableOnly"
                    :title="localize('Only show workflows whose tools are all installed on this Galaxy')"
                    @click="toggleRunnable">
                    <FontAwesomeIcon :icon="faCheck" fixed-width />
                    <span v-localize>Ready to run here</span>
                </GButton>
                <CuratedCollectionChips
                    v-if="collections.length"
                    id="curated-workflow-collections"
                    class="curated-workflow-collection-chips"
                    :collections="collections"
                    :active="activeCollection ?? undefined"
                    @toggle="toggleCollection" />
            </div>

            <FilterMenu
                v-show="searchVisible"
                id="curated-workflow-list-filter"
                ref="filterMenu"
                v-model:filter-text="filterText"
                v-model:show-advanced="showAdvanced"
                class="collapsible-search-field"
                name="curated workflows"
                :filter-class="workflowFilters"
                :loading="loading || overlay"
                has-help
                view="compact"
                :placeholder="localize('Search curated workflows by query or use the advanced filtering options')">
                <template v-slot:menu-help-text>
                    <div v-sanitize-html="curatedHelpHtml(isIwcCatalog)"></div>
                </template>
            </FilterMenu>

            <!-- Waits for the config so ListHeader starts on the right default sort. -->
            <ListHeader
                v-if="isConfigLoaded"
                list-id="workflows"
                show-sort-options
                show-view-toggle
                :show-select-all="false"
                :default-sort-option="defaultSortOption"
                @sort-changed="onSortChanged"
                @sort-default="onSortDefault">
                <template v-slot:extra-filter>
                    <SearchToggle
                        v-if="searchCollapsible"
                        outline
                        color="blue"
                        :pressed="searchVisible"
                        :active="searchActive"
                        @toggle="toggleSearch" />
                </template>
            </ListHeader>
        </div>

        <div v-if="loading" class="workflow-list-alert">
            <GAlert variant="info">
                <LoadingSpan message="Loading curated workflows" />
            </GAlert>
        </div>
        <div v-else-if="loadError" class="workflow-list-alert">
            <GAlert id="curated-workflows-error" variant="danger">
                <p>{{ loadError }}</p>
                <GButton id="curated-workflows-error-retry" size="small" color="blue" outline @click="load(true)">
                    <span v-localize>Try again</span>
                </GButton>
            </GAlert>
        </div>
        <div v-else-if="source === 'preparing'" class="workflow-list-alert">
            <GAlert id="curated-workflows-preparing" variant="info">
                <p>{{ message }}</p>
                <GButton id="curated-workflows-reload" size="small" color="blue" outline @click="load(true)">
                    <span v-localize>Reload</span>
                </GButton>
            </GAlert>
        </div>
        <div v-else-if="source === 'unavailable'" class="workflow-list-alert">
            <GAlert id="curated-workflows-unavailable" variant="warning">
                <p>{{ message }}</p>
                <p>
                    <span v-localize>You can browse the catalog at</span>
                    <ExternalLink :href="IWC_URL">iwc.galaxyproject.org</ExternalLink>
                    <span v-localize>or</span>
                    <GLink to="/workflows/import">import a workflow directly</GLink>
                    <span v-localize>.</span>
                </p>
                <GButton id="curated-workflows-retry" size="small" color="blue" outline @click="load(true)">
                    <span v-localize>Try again</span>
                </GButton>
            </GAlert>
        </div>
        <div v-else-if="!overlay && noItems" class="workflow-list-alert">
            <GAlert id="curated-workflows-empty" variant="info">
                <span v-if="source === 'local'" v-localize>
                    No curated workflows have been published on this Galaxy.
                </span>
                <span v-else v-localize>No curated workflows are available.</span>
            </GAlert>
        </div>
        <span v-else-if="!overlay && (noResults || hasInvalidFilters)" class="workflow-list-alert">
            <GAlert v-if="!hasInvalidFilters && onlyRunnableFilter" id="no-curated-workflow-runnable" variant="info">
                <span v-localize>
                    None of the curated workflows can run on this Galaxy yet: each needs at least one tool that isn't
                    installed. Each card says which.
                </span>
                <GLink @click="toggleRunnable">Show all curated workflows</GLink>
            </GAlert>
            <GAlert v-else-if="!hasInvalidFilters" id="no-curated-workflow-found" variant="info">
                No curated workflows found matching: <span class="font-weight-bold">{{ filterText }}</span>
                <GLink @click="filterText = ''">Reset the filter</GLink>
            </GAlert>

            <GAlert v-else id="no-curated-workflow-found-invalid" variant="danger">
                <Heading h4 inline size="sm" class="flex-grow-1 mb-2">Invalid filters in query:</Heading>
                <ul>
                    <li v-for="[invalidKey, value] in Object.entries(invalidFilters)" :key="invalidKey">
                        <b>{{ invalidKey }}</b
                        >: {{ value }}
                    </li>
                </ul>
                <GLink @click="filterText = validatedFilterText()"> Remove invalid filters from query </GLink>
            </GAlert>
        </span>
        <GOverlay v-else id="curated-workflow-cards" :show="overlay" class="cards-list">
            <div class="curated-workflow-card-list d-flex flex-wrap overflow-auto pt-1">
                <CuratedWorkflowCard
                    v-for="workflow in workflows"
                    :key="workflow.id"
                    :workflow="workflow"
                    :grid-view="currentListViewMode === 'grid'"
                    :installation-requested="toolsRequestedFor.has(workflow.id)"
                    @tagClick="(tag: string) => updateFilterValue('tag', `'${tag}'`)"
                    @collectionClick="toggleCollection"
                    @request-tools="(requested: CuratedWorkflow) => (toolRequestFor = requested)" />
            </div>
        </GOverlay>

        <!-- A catalog workflow isn't stored here yet, so the request names it and links its IWC page instead. -->
        <ToolInstallationRequestDialog
            :show="toolRequestFor !== null"
            :missing-tool-ids="toolRequestFor?.missing_tools ?? []"
            :workflow-name="toolRequestFor?.name"
            :workflow-url="toolRequestFor?.external_url ?? undefined"
            @update:show="(show: boolean) => !show && (toolRequestFor = null)"
            @submitted="onToolsRequested" />

        <div v-if="totalWorkflows > limit" class="workflow-list-footer">
            <BPagination
                class="workflow-list-footer-pagination"
                :value="currentPage"
                :total-rows="totalWorkflows"
                :per-page="limit"
                align="right"
                size="sm"
                first-number
                last-number
                @change="onPageChange" />
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// Mirrors WorkflowList.vue's layout, which lives in that component's own
// (unscoped) style block and is therefore not loaded on this route.
.workflows-list {
    overflow: auto;
    display: flex;
    flex-direction: column;

    .workflows-list-header {
        top: 0;
        z-index: 100;
    }

    .workflow-list-alert {
        height: 100%;
    }

    .curated-workflow-quick-filters {
        gap: 0.25rem;

        // Lets the chips measure their own row instead of overflowing past the toggle.
        .curated-workflow-collection-chips {
            flex: 1 1 0;
            min-width: 0;
        }
    }

    .cards-list {
        height: 100%;
        scroll-behavior: smooth;
        min-height: 150px;
        display: flex;
        flex-direction: column;

        overflow-y: auto;
        overflow-x: hidden;
    }

    .curated-workflow-card-list {
        container: cards-list / inline-size;
    }

    .workflow-list-footer {
        display: flex;
        align-items: center;
        margin-top: 0.5rem;

        .workflow-list-footer-pagination {
            margin: 0 auto;
            width: 100%;
        }
    }

    @include compact-viewport {
        .cards-list {
            flex: none;
            height: auto;
            overflow: visible;
        }
    }
}
</style>
