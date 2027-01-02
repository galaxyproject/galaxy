<script setup lang="ts">
import { faStar, faTags, faTrash, faUserSlash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BPagination } from "bootstrap-vue";
import { faTrashRestore } from "font-awesome-6";
import { computed, onMounted, ref, watch } from "vue";
import { useRoute } from "vue-router";

import { loadWorkflows, undeleteWorkflow, unshareWorkflowWithMe, type WorkflowSummary } from "@/api/workflows";
import { getWorkflowFilters, helpHtml } from "@/components/Workflow/List/workflowFilters";
import { deleteWorkflow, updateWorkflow } from "@/components/Workflow/workflows.services";
import { useConfirmDialog } from "@/composables/confirmDialog";
import { useFilterTextValidation } from "@/composables/filterTextValidation";
import { useSelectedItems } from "@/composables/selectedItems/selectedItems";
import { Toast } from "@/composables/toast";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useUserStore } from "@/stores/userStore";
import localize from "@/utils/localization";
import { describeFailures, settleEach, type SettleFailure } from "@/utils/settleEach";
import { pluralize } from "@/utils/strings";

import type { SelectedWorkflow } from "./types";
import { useWorkflowCardActions } from "./useWorkflowCardActions";
import type WorkflowCard from "./WorkflowCard.vue";

import WorkflowCardList from "./WorkflowCardList.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import GOverlay from "@/components/BaseComponents/GOverlay.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import Heading from "@/components/Common/Heading.vue";
import ListHeader from "@/components/Common/ListHeader.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import TagsSelectionDialog from "@/components/Common/TagsSelectionDialog.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import WorkflowListActions from "@/components/Workflow/List/WorkflowListActions.vue";
import WorkflowListTabs from "@/components/Workflow/List/WorkflowListTabs.vue";

interface Props {
    activeList?: "my" | "shared_with_me" | "published";
}

const props = withDefaults(defineProps<Props>(), {
    activeList: "my",
});

const breadcrumbItems = [{ title: "Workflows" }];

const route = useRoute();
const userStore = useUserStore();
const { confirm } = useConfirmDialog();

const limit = ref(24);
const offset = ref(0);
const fetching = ref(true);
// My workflows are filtered by owner, so keep loading until the user is known
const loading = computed(() => fetching.value || (props.activeList === "my" && !userStore.currentUser));
const overlay = ref(false);
let loadGeneration = 0;
const filterText = ref("");
const totalWorkflows = ref(0);
const showAdvanced = ref(false);
const filterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(filterText, filterMenu, {
    showAdvanced,
});
const { isCompact } = useCompactViewport();
const listHeader = ref<any>(null);
const workflowCardList = ref<InstanceType<typeof WorkflowCardList> | null>(null);
const listRoot = ref<HTMLElement | null>(null);
const showBulkAddTagsModal = ref(false);
const bulkTagsLoading = ref(false);
const bulkDeleteOrRestoreLoading = ref(false);
const bulkUnshareLoading = ref(false);
const workflowsFetched = ref<WorkflowSummary[]>([]);
const workflowsLoaded = computed(() =>
    props.activeList === "my"
        ? workflowsFetched.value.filter((w) => userStore.matchesCurrentUsername(w.owner))
        : workflowsFetched.value,
);

const searchPlaceHolder = computed(() => {
    let placeHolder = "Search my workflows";

    if (published.value) {
        placeHolder = "Search published workflows";
    } else if (sharedWithMe.value) {
        placeHolder = "Search workflows shared with me";
    }

    placeHolder += " by query or use the advanced filtering options";

    return placeHolder;
});

const published = computed(() => props.activeList === "published");
const sharedWithMe = computed(() => props.activeList === "shared_with_me");
const showDeleted = computed(() => filterText.value.includes("is:deleted"));
const showBookmarked = computed(() => filterText.value.includes("is:bookmarked"));
const currentPage = computed(() => Math.floor(offset.value / limit.value) + 1);
const currentListViewMode = computed(() => userStore.currentListViewPreferences.workflows || "grid");
const sortDesc = computed(() => (listHeader.value && listHeader.value.sortDesc) ?? true);
const sortBy = computed(() => (listHeader.value && listHeader.value.sortBy) || "update_time");
const noItems = computed(() => !loading.value && workflowsLoaded.value.length === 0 && !filterText.value);
const noResults = computed(() => !loading.value && workflowsLoaded.value.length === 0 && Boolean(filterText.value));
const deleteButtonTitle = computed(() => (showDeleted.value ? "Hide deleted workflows" : "Show deleted workflows"));
const bookmarkButtonTitle = computed(() =>
    showBookmarked.value ? "Hide bookmarked workflows" : "Show bookmarked workflows",
);

const workflowFilters = computed(() => getWorkflowFilters(props.activeList, userStore.isAnonymous));
const { invalidFilters, hasInvalidFilters, validatedFilterText } = useFilterTextValidation(workflowFilters, filterText);
const indeterminateSelected = computed(() => selectedWorkflowIds.value.length > 0 && !allSelected.value);
const allSelected = computed(
    () => selectedWorkflowIds.value.length !== 0 && selectedWorkflowIds.value.length === workflowsLoaded.value.length,
);
// TODO: fix this variable name, it's not a list of ids, rather is a list of SelectedWorkflows
const selectedWorkflowIds = computed<SelectedWorkflow[]>(() => {
    const ids = Array.from(selectedItems.value.keys());
    const selectedWfs = workflowsLoaded.value.filter((w) => ids.includes(w.id));
    return selectedWfs.map((w) => ({
        id: w.id,
        name: w.name,
        published: w.published,
    }));
});

const {
    selectedItems,
    selectAllInCurrentQuery,
    isSelected,
    setSelected,
    resetSelection,
    itemRefs,
    initSelectedItem,
    onClick,
    onKeyDown,
} = useSelectedItems<WorkflowSummary, typeof WorkflowCard>({
    scopeKey: computed(() => `${props.activeList}-workflows-${filterText.value}`),
    getItemKey: (item) => item.id,
    filterText: filterText,
    totalItemsInQuery: computed(() => totalWorkflows.value ?? 0),
    allItems: workflowsLoaded,
    filterClass: workflowFilters.value,
    selectable: computed(() => !published.value),
    onDelete: async (item) => {
        // Delete/Backspace never removes a share; that takes the explicit footer or card action
        if (sharedWithMe.value) {
            return;
        }
        const { deleteWorkflow: deleteInModal } = useWorkflowCardActions(
            computed(() => item),
            false,
            false,
            () => load(true),
            () => {},
            () => {},
        );
        deleteInModal();
    },
    expectedKeyDownClass: "workflow-card-in-list",
    getAttributeForRangeSelection(item) {
        return `g-card-${item.id}`;
    },
});

function updateFilterValue(filterKey: string, newValue: any) {
    const currentFilterText = filterText.value;
    filterText.value = workflowFilters.value.setFilterValue(currentFilterText, filterKey, newValue);
}

function onToggleBookmarked() {
    updateFilterValue("bookmarked", true);
}

function onToggleDeleted() {
    updateFilterValue("deleted", true);
}

async function load(overlayLoading = false, silent = false) {
    const thisGeneration = ++loadGeneration;

    if (!silent) {
        if (overlayLoading) {
            overlay.value = true;
        } else {
            fetching.value = true;
        }
    }

    let search;

    if (!hasInvalidFilters.value) {
        search = validatedFilterText();

        // append default backend query filters for provided `props.activeList`
        if (published.value && !workflowFilters.value.getFilterValue(search, "published")) {
            search += " is:published";
        }
        if (sharedWithMe.value && !workflowFilters.value.getFilterValue(search, "shared_with_me")) {
            search += " is:shared_with_me";
        }
    } else {
        // there are invalid filters, so we don't want to search
        overlay.value = false;
        fetching.value = false;
        return;
    }

    try {
        const { data, totalMatches } = await loadWorkflows({
            sortBy: sortBy.value,
            sortDesc: sortDesc.value,
            limit: limit.value,
            offset: offset.value,
            filterText: search?.trim(),
            showPublished: published.value,
            // The backend defaults show_shared to true, so the my tab must opt out to keep its total accurate
            showShared: published.value ? undefined : sharedWithMe.value,
            skipStepCounts: true,
        });

        // a newer load started meanwhile, so this response is out of date
        if (thisGeneration !== loadGeneration) {
            return;
        }

        workflowsFetched.value = data;

        totalWorkflows.value = totalMatches;
    } catch (e) {
        if (thisGeneration !== loadGeneration) {
            return;
        }
        Toast.error(`Failed to load workflows: ${e}`);
    } finally {
        if (thisGeneration === loadGeneration) {
            overlay.value = false;
            fetching.value = false;
        }
    }
}

/** The card list keeps its scroll position across pages and searches otherwise. */
function scrollToTop() {
    workflowCardList.value?.scrollToTop();
    // On a compact viewport the whole list scrolls, not the cards.
    if (listRoot.value) {
        listRoot.value.scrollTop = 0;
    }
}

async function onPageChange(page: number) {
    offset.value = (page - 1) * limit.value;
    await load(true);
    scrollToTop();
}

function onSelectWorkflow(w: WorkflowSummary) {
    setSelected(w, !isSelected(w));
}

function onSelectAllWorkflows() {
    if (selectedWorkflowIds.value.length === workflowsLoaded.value.length) {
        resetSelection();
    } else {
        selectAllInCurrentQuery();
    }
}

async function onBulkDelete() {
    const totalSelected = selectedWorkflowIds.value.length;
    const hasPublished = selectedWorkflowIds.value.some((w) => w.published);

    const confirmed = await confirm(
        `${hasPublished ? "Some of the selected workflows are published and will be removed from public view. " : ""}
            Are you sure you want to delete ${totalSelected} ${pluralize(totalSelected, "workflow")}?`,
        {
            title: "Delete workflows",
            okText: "Delete workflows",
            okIcon: faTrash,
            okColor: "red",
        },
    );

    if (confirmed) {
        const tmpSelected = [...selectedWorkflowIds.value];

        try {
            overlay.value = true;
            bulkDeleteOrRestoreLoading.value = true;

            for (const w of selectedWorkflowIds.value) {
                await deleteWorkflow(w.id);

                tmpSelected.splice(
                    tmpSelected.findIndex((s) => s.id === w.id),
                    1,
                );
            }

            Toast.success(`Deleted ${totalSelected} ${pluralize(totalSelected, "workflow")}.`);

            resetSelection();
        } catch {
            Toast.error(`Failed to delete some workflows.`);
        } finally {
            bulkDeleteOrRestoreLoading.value = false;

            selectTmpSelected(tmpSelected);

            await load(true);
        }
    }
}

async function onBulkRestore() {
    const totalSelected = selectedWorkflowIds.value.length;

    const confirmed = await confirm(
        `Are you sure you want to restore ${totalSelected} ${pluralize(totalSelected, "workflow")}?`,
        {
            okText: "Restore workflows",
            okIcon: faTrashRestore,
        },
    );

    if (confirmed) {
        const tmpSelected = [...selectedWorkflowIds.value];

        try {
            overlay.value = true;
            bulkDeleteOrRestoreLoading.value = true;

            for (const w of selectedWorkflowIds.value) {
                await undeleteWorkflow(w.id);

                tmpSelected.splice(
                    tmpSelected.findIndex((s) => s.id === w.id),
                    1,
                );
            }

            Toast.success(`Restored ${totalSelected} ${pluralize(totalSelected, "workflow")}.`);

            resetSelection();
        } catch {
            Toast.error(`Failed to restore some workflows.`);
        } finally {
            bulkDeleteOrRestoreLoading.value = false;

            selectTmpSelected(tmpSelected);

            await load(true);
        }
    }
}

/** Removes the current user's shares of the selected workflows, reporting failures together. */
async function onBulkUnshareWithMe() {
    const totalSelected = selectedWorkflowIds.value.length;

    const confirmed = await confirm(
        `Remove ${totalSelected} ${pluralize(totalSelected, "workflow")} from your shared workflows? Their owners will need to share them again for you to see them.`,
        {
            title: "Remove shared workflows",
            okText: "Remove",
            okIcon: faUserSlash,
            okColor: "red",
        },
    );

    if (!confirmed) {
        return;
    }

    let failures: SettleFailure<SelectedWorkflow>[] = [];

    try {
        overlay.value = true;
        bulkUnshareLoading.value = true;

        failures = await settleEach(selectedWorkflowIds.value, (w) => unshareWorkflowWithMe(w.id));

        const removed = totalSelected - failures.length;
        if (removed > 0) {
            Toast.success(`Removed ${removed} ${pluralize(removed, "workflow")} from your shared workflows.`);
        }
        if (failures.length) {
            Toast.error(
                `Failed to remove ${failures.length} shared ${pluralize(failures.length, "workflow")}: ${describeFailures(failures, (w) => w.name)}`,
            );
        }

        resetSelection();
    } finally {
        bulkUnshareLoading.value = false;

        await load(true);

        selectTmpSelected(failures.map(({ item }) => item));
    }
}

function selectTmpSelected(tmpSelected: SelectedWorkflow[]) {
    for (const selectedWf of tmpSelected) {
        const workflow = workflowsLoaded.value.find((w) => w.id === selectedWf.id);
        if (workflow) {
            setSelected(workflow, true);
        }
    }
}

async function onToggleBulkTags() {
    showBulkAddTagsModal.value = !showBulkAddTagsModal.value;
}

async function onBulkTagsAdd(tags: string[]) {
    const tmpSelected = [...selectedWorkflowIds.value];
    const totalSelected = selectedWorkflowIds.value.length;

    try {
        overlay.value = true;
        bulkTagsLoading.value = true;

        for (const w of selectedWorkflowIds.value) {
            const prevTags = workflowsLoaded.value.find((workflow) => workflow.id === w.id)?.tags || [];

            await updateWorkflow(w.id, { tags: [...new Set([...prevTags, ...tags])] });

            tmpSelected.splice(
                tmpSelected.findIndex((s) => s.id === w.id),
                1,
            );
        }

        Toast.success(`Added tag(s) to ${totalSelected} ${pluralize(totalSelected, "workflow")}.`);
    } catch (e) {
        Toast.error(`Failed to add tag(s) to some workflows. ${e}`);
    } finally {
        bulkTagsLoading.value = false;

        selectTmpSelected(tmpSelected);

        await load(true);
    }
}

watch([filterText, sortBy, sortDesc], async () => {
    offset.value = 0;

    resetSelection();

    await load(true);

    scrollToTop();
});

onMounted(() => {
    if (route.query?.owner) {
        updateFilterValue("user", `'${route.query.owner}'`);
    }
    load();
});
</script>

<template>
    <div id="workflows-list" ref="listRoot" class="workflows-list p-1">
        <div id="workflows-list-header" class="workflows-list-header collapsible-search-group mb-2">
            <BreadcrumbHeading :items="breadcrumbItems">
                <WorkflowListActions />
            </BreadcrumbHeading>

            <WorkflowListTabs :active="activeList" />

            <FilterMenu
                v-show="searchVisible"
                id="workflow-list-filter"
                ref="filterMenu"
                v-model:filter-text="filterText"
                v-model:show-advanced="showAdvanced"
                class="collapsible-search-field"
                name="workflows"
                :filter-class="workflowFilters"
                :loading="loading || overlay"
                has-help
                view="compact"
                :placeholder="localize(searchPlaceHolder)">
                <template v-slot:menu-help-text>
                    <div v-sanitize-html="helpHtml(activeList, userStore.isAnonymous)"></div>
                </template>
            </FilterMenu>

            <ListHeader
                ref="listHeader"
                list-id="workflows"
                show-sort-options
                show-view-toggle
                :show-select-all="!published"
                :select-all-disabled="loading || overlay || noItems || noResults"
                :all-selected="allSelected"
                :indeterminate-selected="indeterminateSelected"
                @select-all="onSelectAllWorkflows">
                <template v-slot:extra-filter>
                    <div v-if="searchCollapsible || activeList === 'my'">
                        <SearchToggle
                            v-if="searchCollapsible"
                            outline
                            color="blue"
                            :pressed="searchVisible"
                            :active="searchActive"
                            @toggle="toggleSearch" />
                        <template v-if="activeList === 'my'">
                            <span v-localize class="list-header-label">Filter:</span>
                            <GButton
                                id="show-deleted"
                                v-g-tooltip.hover
                                size="small"
                                :title="deleteButtonTitle"
                                :pressed="showDeleted"
                                color="blue"
                                outline
                                @click="onToggleDeleted">
                                <FontAwesomeIcon :icon="faTrash" fixed-width />
                                <span :aria-label="localize('Show deleted')">
                                    {{ localize(isCompact ? "Deleted" : "Show deleted") }}
                                </span>
                            </GButton>

                            <GButton
                                id="show-bookmarked"
                                v-g-tooltip.hover
                                size="small"
                                :title="bookmarkButtonTitle"
                                :pressed="showBookmarked"
                                color="blue"
                                outline
                                @click="onToggleBookmarked">
                                <FontAwesomeIcon :icon="faStar" fixed-width />
                                <span :aria-label="localize('Show bookmarked')">
                                    {{ localize(isCompact ? "Bookmarked" : "Show bookmarked") }}
                                </span>
                            </GButton>
                        </template>
                    </div>
                </template>
            </ListHeader>
        </div>

        <div v-if="loading" class="workflow-list-alert">
            <GAlert variant="info" show>
                <LoadingSpan message="Loading workflows" />
            </GAlert>
        </div>
        <div v-else-if="!loading && !overlay && noItems" class="workflow-list-alert">
            <GAlert id="workflow-list-empty" variant="info" show>
                <span v-localize
                    >No workflows found. You may create or import new workflows using the buttons above.</span
                >
            </GAlert>
        </div>
        <span v-else-if="!loading && !overlay && (noResults || hasInvalidFilters)" class="workflow-list-alert">
            <GAlert v-if="!hasInvalidFilters" id="no-workflow-found" variant="info" show>
                No workflows found matching: <span class="font-weight-bold">{{ filterText }}</span>
            </GAlert>

            <GAlert v-else id="no-workflow-found-invalid" variant="danger" show>
                <Heading h4 inline size="sm" class="flex-grow-1 mb-2">Invalid filters in query:</Heading>
                <ul>
                    <li v-for="[invalidKey, value] in Object.entries(invalidFilters)" :key="invalidKey">
                        <b>{{ invalidKey }}</b
                        >: {{ value }}
                    </li>
                </ul>
                <GLink @click="filterText = validatedFilterText()"> Remove invalid filters from query </GLink>
                or
                <GLink
                    title="Note that this might produce inaccurate results"
                    tooltip
                    @click="filterText = `'${filterText}'`">
                    Match the exact query provided
                </GLink>
            </GAlert>
        </span>
        <GOverlay v-else id="workflow-cards" :show="overlay" class="cards-list">
            <WorkflowCardList
                ref="workflowCardList"
                :workflows="workflowsLoaded"
                :published-view="published"
                :shared-with-me-view="sharedWithMe"
                :grid-view="currentListViewMode === 'grid'"
                :selected-workflow-ids="selectedWorkflowIds"
                :item-refs="itemRefs"
                :range-select-anchor="initSelectedItem"
                clickable
                @on-workflow-card-click="onClick"
                @on-key-down="onKeyDown"
                @select="onSelectWorkflow"
                @refreshList="load"
                @tagClick="(tag: string) => updateFilterValue('tag', `'${tag}'`)"
                @updateFilter="updateFilterValue" />
        </GOverlay>

        <div class="workflow-list-footer">
            <div
                v-if="!published && !sharedWithMe && selectedWorkflowIds.length"
                class="workflow-list-footer-bulk-actions">
                <GButton
                    v-if="!showDeleted"
                    id="workflow-list-footer-bulk-delete-button"
                    v-g-tooltip.hover
                    :title="bulkDeleteOrRestoreLoading ? 'Deleting workflows' : 'Delete selected workflows'"
                    :disabled="bulkDeleteOrRestoreLoading"
                    size="small"
                    color="blue"
                    @click="onBulkDelete">
                    <span v-if="!bulkDeleteOrRestoreLoading">
                        <FontAwesomeIcon :icon="faTrash" fixed-width />
                        Delete ({{ selectedWorkflowIds.length }})
                    </span>
                    <LoadingSpan v-else message="Deleting" />
                </GButton>
                <GButton
                    v-else
                    id="workflow-list-footer-bulk-restore-button"
                    v-g-tooltip.hover
                    :title="bulkDeleteOrRestoreLoading ? 'Restoring workflows' : 'Restore selected workflows'"
                    :disabled="bulkDeleteOrRestoreLoading"
                    size="small"
                    color="blue"
                    @click="onBulkRestore">
                    <span v-if="!bulkDeleteOrRestoreLoading">
                        <FontAwesomeIcon :icon="faTrashRestore" fixed-width />
                        Restore ({{ selectedWorkflowIds.length }})
                    </span>
                    <LoadingSpan v-else message="Restoring" />
                </GButton>

                <GButton
                    v-if="!showDeleted"
                    id="workflow-list-footer-bulk-add-tags-button"
                    v-g-tooltip.hover
                    :title="bulkTagsLoading ? 'Adding tags' : 'Add tags to selected workflows'"
                    :disabled="bulkTagsLoading"
                    size="small"
                    color="blue"
                    @click="onToggleBulkTags">
                    <span v-if="!bulkTagsLoading">
                        <FontAwesomeIcon :icon="faTags" fixed-width />
                        Add tags ({{ selectedWorkflowIds.length }})
                    </span>
                    <LoadingSpan v-else message="Adding tags" />
                </GButton>
            </div>
            <div v-else-if="sharedWithMe && selectedWorkflowIds.length" class="workflow-list-footer-bulk-actions">
                <GButton
                    id="workflow-list-footer-bulk-unshare-button"
                    v-g-tooltip.hover
                    :title="bulkUnshareLoading ? 'Removing shared workflows' : 'Remove selected workflows from Shared'"
                    :disabled="bulkUnshareLoading"
                    size="small"
                    color="blue"
                    @click="onBulkUnshareWithMe">
                    <span v-if="!bulkUnshareLoading">
                        <FontAwesomeIcon :icon="faUserSlash" fixed-width />
                        Remove from Shared ({{ selectedWorkflowIds.length }})
                    </span>
                    <LoadingSpan v-else message="Removing" />
                </GButton>
            </div>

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

        <TagsSelectionDialog
            :show="showBulkAddTagsModal"
            :title="`Add tags to ${selectedWorkflowIds.length} selected workflow${
                selectedWorkflowIds.length > 1 ? 's' : ''
            }`"
            @cancel="onToggleBulkTags"
            @ok="onBulkTagsAdd" />
    </div>
</template>

<style lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.workflows-list {
    overflow: auto;
    display: flex;
    flex-direction: column;

    .workflow-total {
        display: grid;
        text-align: center;
        margin-top: 1rem;
    }

    .workflows-list-header {
        top: 0;
        z-index: 100;
    }

    .workflow-list-alert {
        height: 100%;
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

    .workflow-list-footer {
        display: flex;
        align-items: center;
        margin-top: 0.5rem;

        .workflow-list-footer-bulk-actions {
            display: flex;
            gap: 0.5rem;
            width: 100%;
            position: absolute;
        }

        .workflow-list-footer-pagination {
            margin: 0 auto;
            width: 100%;
        }
    }

    // On a phone the header would leave the cards a sliver of the screen, so the whole list scrolls.
    @include compact-viewport {
        .cards-list {
            flex: none;
            height: auto;
            overflow: visible;
        }

        .workflow-list-footer {
            position: sticky;
            // over the padding of the list, which scrolls
            bottom: -0.25rem;
            z-index: 2;
            flex-wrap: wrap;
            gap: 0.25rem;
            padding: 0.25rem 0;
            background: $body-bg;

            .workflow-list-footer-bulk-actions {
                position: static;
                flex-wrap: wrap;
            }
        }

        // A phone held on its side is too short for a pinned footer: the pages follow the cards,
        // and the footer only stays in reach while it holds the actions on a selection.
        @include short-viewport {
            .workflow-list-footer:not(:has(.workflow-list-footer-bulk-actions)) {
                position: static;
            }

            // The screen is wide enough for those actions next to the pages.
            .workflow-list-footer {
                flex-wrap: nowrap;

                .workflow-list-footer-bulk-actions {
                    flex: none;
                    width: auto !important;
                }
            }
        }
    }
}
</style>
