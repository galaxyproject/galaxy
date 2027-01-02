<script setup lang="ts">
/**
 * HistoryList Component
 *
 * This component provides a comprehensive interface for managing and viewing histories.
 * Supports multiple views including "My Histories", "Shared Histories", "Published Histories",
 * and "Archived Histories" with features like:
 *
 * - Filtering and searching histories with advanced filter options
 * - Pagination for large history collections
 * - Bulk operations (delete, restore, purge, add tags, open in multiview)
 * - Individual history selection and management
 * - View mode switching (grid/list)
 * - Sorting capabilities
 *
 * @component HistoryList
 * @example
 * <HistoryList activeList="my" />
 * <HistoryList activeList="shared" />
 */

import {
    faBurn,
    faColumns,
    faPlus,
    faTags,
    faTrash,
    faTrashRestore,
    faUserSlash,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BNav, BNavItem, BPagination } from "bootstrap-vue";
import { computed, onMounted, ref, watch } from "vue";
import { useRouter } from "vue-router";

import {
    type AnyHistoryEntry,
    getArchivedHistories,
    getMyHistories,
    getPublishedHistories,
    getSharedHistories,
    unshareHistoryWithMe,
} from "@/api/histories";
import type HistoryCard from "@/components/History/HistoryCard.vue";
import { useHistoryCardActions } from "@/components/History/useHistoryCardActions";
import { useConfirmDialog } from "@/composables/confirmDialog";
import { useFilterTextValidation } from "@/composables/filterTextValidation";
import { useSelectedItems } from "@/composables/selectedItems/selectedItems";
import { Toast } from "@/composables/toast";
import { useCollapsibleSearch } from "@/composables/useCollapsibleSearch";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useHistoryStore } from "@/stores/historyStore";
import { updateHistoryFields } from "@/stores/services/history.services";
import { useUserStore } from "@/stores/userStore";
import { describeFailures, settleEach, type SettleFailure } from "@/utils/settleEach";
import { errorMessageAsString } from "@/utils/simple-error";
import { pluralize } from "@/utils/strings";

import { getHistoryListFilters } from "./historyList";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import GOverlay from "@/components/BaseComponents/GOverlay.vue";
import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import FilterMenu from "@/components/Common/FilterMenu.vue";
import Heading from "@/components/Common/Heading.vue";
import ListHeader from "@/components/Common/ListHeader.vue";
import LoginRequired from "@/components/Common/LoginRequired.vue";
import SearchToggle from "@/components/Common/SearchToggle.vue";
import TagsSelectionDialog from "@/components/Common/TagsSelectionDialog.vue";
import HistoryCardList from "@/components/History/HistoryCardList.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

/**
 * Represents a selected history item with minimal required data
 * @typedef {Object} SelectedHistory
 * @property {string} id - The unique identifier of the history
 * @property {string} name - The display name of the history
 * @property {boolean} published - Whether the history is published publicly
 */
type SelectedHistory = {
    id: string;
    name: string;
    published: boolean;
    purged: boolean;
};

interface Props {
    /**
     * The active list view for the history list.
     * Can be "my", "shared", "published", or "archived".
     */
    activeList?: "my" | "shared" | "published" | "archived";
    /**
     * Username to filter the list by when it first loads
     * (set from the `f-username` query by the router).
     */
    username?: string;
}

const props = withDefaults(defineProps<Props>(), {
    activeList: "my",
    username: undefined,
});

const breadcrumbItems = [{ title: "Histories", to: "/histories/list" }];

const router = useRouter();
const userStore = useUserStore();
const { isCompact } = useCompactViewport();
const historyStore = useHistoryStore();
const { confirm } = useConfirmDialog();

const limit = ref(24);
const offset = ref(0);
const loading = ref(true);
const overlay = ref(false);
let loadGeneration = 0;
const filterText = ref("");
const totalHistories = ref(0);
const showAdvanced = ref(false);
const filterMenu = ref<InstanceType<typeof FilterMenu> | null>(null);
const { searchCollapsible, searchVisible, searchActive, toggleSearch } = useCollapsibleSearch(filterText, filterMenu, {
    showAdvanced,
});
const listHeader = ref<typeof ListHeader | null>(null);
const showBulkAddTagsModal = ref(false);
const bulkTagsLoading = ref(false);
const bulkDeleteOrRestoreLoading = ref(false);
const bulkPurgeLoading = ref(false);
const bulkUnshareLoading = ref(false);
const historiesLoaded = ref<AnyHistoryEntry[]>([]);

/** Computed property that determines if the current view is "My Histories" */
const myView = computed(() => props.activeList === "my");
/** Computed property that determines if the current view is "Shared Histories" */
const sharedView = computed(() => props.activeList === "shared");
/** Computed property that determines if the current view is "Published Histories" */
const publishedView = computed(() => props.activeList === "published");
/** Computed property that determines if the current view is "Archived Histories" */
const archivedView = computed(() => props.activeList === "archived");

/**
 * Dynamic search placeholder text based on the current active list view
 * @returns {string} Contextual placeholder text for the search input
 */
const searchPlaceHolder = computed(() => {
    let placeHolder = "Search my histories";

    if (sharedView.value) {
        placeHolder = "Search shared histories";
    }
    if (publishedView.value) {
        placeHolder = "Search published histories";
    }
    if (archivedView.value) {
        placeHolder = "Search archived histories";
    }

    placeHolder += " by query or use the advanced filtering options";

    return placeHolder;
});

const showDeleted = computed(() => filterText.value.includes("is:deleted"));
const currentPage = computed(() => Math.floor(offset.value / limit.value) + 1);
const currentListViewMode = computed(() => userStore.currentListViewPreferences.histories || "grid");
const sortDesc = computed(() => (listHeader.value && listHeader.value.sortDesc) ?? true);
const sortBy = computed(() => (listHeader.value && listHeader.value.sortBy) || "update_time");
// The server sorts by size only when listing the user's own, non-archived histories.
const sortOptions = computed(() =>
    myView.value
        ? [
              { value: "name", label: "Name" },
              { value: "update_time", label: "Update time" },
              { value: "size", label: "Storage used" },
          ]
        : [],
);
const noItems = computed(() => !loading.value && historiesLoaded.value.length === 0 && !filterText.value);
const noResults = computed(() => !loading.value && historiesLoaded.value.length === 0 && Boolean(filterText.value));
const deleteButtonTitle = computed(() => (showDeleted.value ? "Hide deleted histories" : "Show deleted histories"));
const showBulkPurge = computed(() => selectedHistories.value.some((h) => !h.purged));
const showBulkMultiview = computed(() => selectedHistories.value.length > 1);

const historyListFilters = computed(() => getHistoryListFilters(props.activeList));
const { invalidFilters, hasInvalidFilters, validatedFilterText } = useFilterTextValidation(
    historyListFilters,
    filterText,
);

const selectedHistories = computed<SelectedHistory[]>(() => {
    const ids = Array.from(selectedItems.value.keys());
    const matchingHistories = historiesLoaded.value.filter((h) => ids.includes(h.id));
    return matchingHistories.map((h) => ({
        id: h.id,
        name: h.name,
        published: h.published,
        purged: h.purged,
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
} = useSelectedItems<AnyHistoryEntry, typeof HistoryCard>({
    scopeKey: computed(() => `${props.activeList}-histories-${filterText.value}`),
    getItemKey: (item) => item.id,
    filterText: filterText,
    totalItemsInQuery: computed(() => totalHistories.value ?? 0),
    allItems: historiesLoaded,
    filterClass: historyListFilters.value,
    selectable: computed(() => myView.value || sharedView.value),
    onDelete: async (item) => {
        // Delete/Backspace never removes a share; that takes the explicit footer or card action
        if (!myView.value) {
            return;
        }
        const { onDeleteHistory } = useHistoryCardActions(
            computed(() => item),
            false,
            () => load(true),
        );
        await onDeleteHistory();
    },
    expectedKeyDownClass: "history-card-in-list",
    getAttributeForRangeSelection(item) {
        return `g-card-history-${item.id}`;
    },
});

/**
 * Updates a specific filter value in the current filter text
 * @param {string} filterKey - The key of the filter to update
 * @param {any} newValue - The new value for the filter
 */
function updateFilterValue(filterKey: string, newValue: any) {
    const currentFilterText = filterText.value;
    filterText.value = historyListFilters.value.setFilterValue(currentFilterText, filterKey, newValue);
}

/**
 * Toggles the "deleted" filter to show or hide deleted histories
 */
function onToggleDeleted() {
    updateFilterValue("deleted", true);
}

/**
 * Loads histories based on current view (my, shared, published, or archived)
 * @param {boolean} overlayLoading - Whether to show overlay loading instead of full loading
 * @param {boolean} silent - Whether to skip loading indicators
 */
async function load(overlayLoading: boolean = false, silent: boolean = false) {
    const thisGeneration = ++loadGeneration;

    if (!silent) {
        if (overlayLoading) {
            overlay.value = true;
        } else {
            loading.value = true;
        }
    }

    if (hasInvalidFilters.value) {
        overlay.value = false;
        loading.value = false;
        return;
    }

    const options = {
        limit: limit.value,
        offset: offset.value,
        search: validatedFilterText(),
        sortBy: sortBy.value,
        sortDesc: sortDesc.value,
    };

    try {
        let data;
        let total;

        if (myView.value) {
            ({ data, total } = await getMyHistories(options));
        } else if (sharedView.value) {
            ({ data, total } = await getSharedHistories(options));
        } else if (publishedView.value) {
            ({ data, total } = await getPublishedHistories(options));
        } else if (archivedView.value) {
            ({ data, total } = await getArchivedHistories(options));
        }

        if (thisGeneration !== loadGeneration) {
            return;
        }

        if (data !== undefined) {
            historiesLoaded.value = data;
            totalHistories.value = total!;
        }
    } catch (error) {
        if (thisGeneration !== loadGeneration) {
            return;
        }
        Toast.error(`Failed to load histories: ${errorMessageAsString(error)}`);
    } finally {
        if (thisGeneration === loadGeneration) {
            loading.value = false;
            overlay.value = false;
        }
    }
}

/**
 * Handles pagination by updating offset and reloading histories
 * @param {number} page - The page number to navigate to
 */
async function onPageChange(page: number) {
    offset.value = (page - 1) * limit.value;
    await load(true);
}

/**
 * Toggles selection of a specific history item
 * @param {AnyHistoryEntry} h - The history object to toggle selection for
 */
function onSelectHistory(h: AnyHistoryEntry) {
    setSelected(h, !isSelected(h));
}

/**
 * Toggles selection of all histories in the current view
 * If all are selected, deselects all; otherwise selects all loaded histories
 */
function onSelectAllHistories() {
    if (selectedHistories.value.length === historiesLoaded.value.length) {
        resetSelection();
    } else {
        selectAllInCurrentQuery();
    }
}

/**
 * Handles bulk deletion of selected histories
 * Shows confirmation dialog and processes deletion with proper error handling
 * @param {boolean} purge - Whether to permanently purge histories instead of deleting
 */
async function onBulkDeleteOrPurge(purge: boolean = false) {
    const totalSelected = selectedHistories.value.length;
    const hasPublished = selectedHistories.value.some((h) => h.published);

    const confirmed = await confirm(
        `${hasPublished ? "Some of the selected histories are published and will be removed from public view. " : ""}
            Are you sure you want to ${purge ? "purge" : "delete"} ${totalSelected} ${pluralize(totalSelected, "history", "histories")}?`,
        {
            title: purge ? "Purge histories" : "Delete histories",
            okText: purge ? "Purge histories" : "Delete histories",
            okColor: "red",
            okIcon: purge ? faBurn : faTrash,
        },
    );

    if (confirmed) {
        const tmpSelected = [...selectedHistories.value];

        try {
            overlay.value = true;

            if (purge) {
                bulkPurgeLoading.value = true;
            } else {
                bulkDeleteOrRestoreLoading.value = true;
            }

            for (const h of selectedHistories.value) {
                await historyStore.deleteHistory(String(h.id), purge);

                tmpSelected.splice(
                    tmpSelected.findIndex((ts) => ts.id === h.id),
                    1,
                );
            }

            Toast.success(
                `${purge ? "Purged" : "Deleted"} ${totalSelected} ${pluralize(totalSelected, "history", "histories")}.`,
            );

            resetSelection();
        } catch {
            Toast.error(`Failed to ${purge ? "purge" : "delete"} some histories.`);
        } finally {
            bulkPurgeLoading.value = false;
            bulkDeleteOrRestoreLoading.value = false;

            await load(true);
        }
    }
}

/**
 * Handles bulk restoration of selected deleted histories
 * Shows confirmation dialog and processes restoration with proper error handling
 */
async function onBulkRestore() {
    const totalSelected = selectedHistories.value.length;

    const confirmed = await confirm(
        `Are you sure you want to restore ${totalSelected} ${pluralize(totalSelected, "history", "histories")}?`,
        {
            title: "Restore histories",
            okText: "Restore histories",
            okIcon: faTrashRestore,
        },
    );

    if (confirmed) {
        const tmpSelected = [...selectedHistories.value];

        try {
            overlay.value = true;
            bulkDeleteOrRestoreLoading.value = true;

            for (const his of selectedHistories.value) {
                await historyStore.restoreHistory(his.id);

                tmpSelected.splice(
                    tmpSelected.findIndex((ts) => ts.id === his.id),
                    1,
                );
            }

            Toast.success(`Restored ${totalSelected} ${pluralize(totalSelected, "history", "histories")}.`);

            resetSelection();
        } catch {
            Toast.error(`Failed to restore some histories.`);
        } finally {
            bulkDeleteOrRestoreLoading.value = false;

            await load(true);
        }
    }
}

/**
 * Removes the current user's shares of the selected histories
 * Continues past individual failures and reports them together
 */
async function onBulkUnshareWithMe() {
    const totalSelected = selectedHistories.value.length;

    const confirmed = await confirm(
        `Remove ${totalSelected} ${pluralize(totalSelected, "history", "histories")} from your shared histories? Their owners will need to share them again for you to see them.`,
        {
            title: "Remove shared histories",
            okText: "Remove",
            okColor: "red",
            okIcon: faUserSlash,
        },
    );

    if (!confirmed) {
        return;
    }

    let failures: SettleFailure<SelectedHistory>[] = [];

    try {
        overlay.value = true;
        bulkUnshareLoading.value = true;

        failures = await settleEach(selectedHistories.value, (h) => unshareHistoryWithMe(h.id));

        const removed = totalSelected - failures.length;
        if (removed > 0) {
            Toast.success(
                `Removed ${removed} ${pluralize(removed, "history", "histories")} from your shared histories.`,
            );
        }
        if (failures.length) {
            Toast.error(
                `Failed to remove ${failures.length} shared ${pluralize(failures.length, "history", "histories")}: ${describeFailures(failures, (h) => h.name)}`,
            );
        }

        resetSelection();
    } finally {
        bulkUnshareLoading.value = false;

        await load(true);

        selectTmpSelected(failures.map(({ item }) => item));
    }
}

/**
 * Reselects the given histories that are still loaded
 */
function selectTmpSelected(tmpSelected: SelectedHistory[]) {
    for (const selected of tmpSelected) {
        const history = historiesLoaded.value.find((h) => h.id === selected.id);
        if (history) {
            setSelected(history, true);
        }
    }
}

/**
 * Toggles the visibility of the bulk tags modal
 */
function onToggleBulkTags() {
    showBulkAddTagsModal.value = !showBulkAddTagsModal.value;
}

/**
 * Adds tags to all selected histories
 * @param {string[]} tags - Array of tag strings to add to the selected histories
 */
async function onBulkTagsAdd(tags: string[]) {
    const tmpSelected = [...selectedHistories.value];
    const totalSelected = selectedHistories.value.length;

    try {
        overlay.value = true;
        bulkTagsLoading.value = true;

        for (const his of selectedHistories.value) {
            const prevTags = historiesLoaded.value.find((hl) => hl.id === his.id)?.tags || [];

            await updateHistoryFields(his.id, { tags: [...new Set([...prevTags, ...tags])] });

            tmpSelected.splice(
                tmpSelected.findIndex((ts) => ts.id === his.id),
                1,
            );
        }

        Toast.success(`Added tag(s) to ${totalSelected} ${pluralize(totalSelected, "history", "histories")}.`);
    } catch (e) {
        Toast.error(`Failed to add tag(s) to some histories. ${e}`);
    } finally {
        bulkTagsLoading.value = false;

        await load(true);
    }
}

const MULTIVIEW_MAX_HISTORIES = 10;

/**
 * Opens selected histories in the MultiviewPanel
 * Pins the selected histories and navigates to the multiview page
 */
async function onBulkOpenInMultiview() {
    const selectedHistoriesCount = selectedHistories.value.length;

    if (selectedHistoriesCount === 0) {
        return;
    }

    if (selectedHistoriesCount > MULTIVIEW_MAX_HISTORIES) {
        const confirmed = await confirm(
            `You have selected ${selectedHistoriesCount} histories to open in multiview.
        However, the maximum number of histories allowed in multiview is ${MULTIVIEW_MAX_HISTORIES}.
        Do you want to proceed with opening the first ${MULTIVIEW_MAX_HISTORIES} histories?`,
            {
                title: `You can only open ${MULTIVIEW_MAX_HISTORIES} histories in multiview`,
                okText: "Proceed",
            },
        );
        if (!confirmed) {
            return;
        }
        selectedHistories.value.splice(MULTIVIEW_MAX_HISTORIES);
    }

    historyStore.clearPinnedHistories();
    for (const history of selectedHistories.value) {
        historyStore.pinHistory(history.id);
    }

    router.push("/histories/view_multiple");

    const totalSelectedHistories = selectedHistories.value.length;

    resetSelection();

    Toast.success(
        `Opened ${totalSelectedHistories} ${pluralize(totalSelectedHistories, "history", "histories")} in multiview.`,
    );
}

/**
 * Watches for changes in filter text, sort options, and sort direction
 * to reload the history list with updated parameters
 */
watch([filterText, sortBy, sortDesc], async () => {
    offset.value = 0;

    resetSelection();

    await load(true);
});

onMounted(async () => {
    const owner = router.currentRoute.value.query.owner || props.username;
    if (owner) {
        updateFilterValue("user", `'${owner}'`);
    }

    await load();
});
</script>

<template>
    <div id="history-list" class="overflow-auto d-flex flex-column p-1">
        <div id="history-list-header" class="collapsible-search-group mb-2">
            <BreadcrumbHeading :items="breadcrumbItems">
                <GButton
                    v-if="!userStore.isAnonymous"
                    size="small"
                    color="blue"
                    outline
                    to="/histories/import"
                    data-description="header action import new history">
                    <FontAwesomeIcon :icon="faPlus" />
                    Import History
                </GButton>
            </BreadcrumbHeading>

            <BNav pills justified class="mb-2">
                <BNavItem id="histories-my-tab" :active="myView" :disabled="userStore.isAnonymous" to="/histories/list">
                    <span aria-label="My Histories">{{ isCompact ? "Mine" : "My Histories" }}</span>
                    <LoginRequired
                        v-if="userStore.isAnonymous"
                        target="histories-my-tab"
                        title="Manage your Histories" />
                </BNavItem>
                <BNavItem
                    id="histories-shared-tab"
                    :active="sharedView"
                    :disabled="userStore.isAnonymous"
                    to="/histories/list_shared">
                    <span aria-label="Histories Shared with Me">
                        {{ isCompact ? "Shared with me" : "Histories Shared with Me" }}
                    </span>
                    <LoginRequired
                        v-if="userStore.isAnonymous"
                        target="histories-shared-tab"
                        title="View Shared Histories" />
                </BNavItem>
                <BNavItem
                    id="histories-published-tab"
                    :active="publishedView"
                    :disabled="userStore.isAnonymous"
                    to="/histories/list_published">
                    <span aria-label="Public Histories">{{ isCompact ? "Public" : "Public Histories" }}</span>
                    <LoginRequired
                        v-if="userStore.isAnonymous"
                        target="histories-published-tab"
                        title="View Published Histories" />
                </BNavItem>
                <BNavItem
                    id="histories-archived-tab"
                    :active="archivedView"
                    :disabled="userStore.isAnonymous"
                    to="/histories/archived">
                    <span aria-label="Archived Histories">{{ isCompact ? "Archived" : "Archived Histories" }}</span>
                    <LoginRequired
                        v-if="userStore.isAnonymous"
                        target="histories-archived-tab"
                        title="View Archived Histories" />
                </BNavItem>
            </BNav>

            <FilterMenu
                v-show="searchVisible"
                id="history-list-filter"
                ref="filterMenu"
                v-model:filter-text="filterText"
                v-model:show-advanced="showAdvanced"
                class="collapsible-search-field"
                name="history-list-filter"
                :filter-class="historyListFilters"
                :loading="loading || overlay"
                view="compact"
                :placeholder="searchPlaceHolder" />

            <ListHeader
                ref="listHeader"
                list-id="histories"
                show-sort-options
                :sort-options="sortOptions"
                show-view-toggle
                :show-select-all="myView || sharedView"
                :select-all-disabled="loading || overlay || noItems || noResults"
                :all-selected="!!selectedHistories.length && selectedHistories.length === historiesLoaded.length"
                :indeterminate-selected="
                    selectedHistories.length > 0 && selectedHistories.length < historiesLoaded.length
                "
                @select-all="onSelectAllHistories">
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
                            <span class="list-header-label">Filter:</span>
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
                                <span aria-label="Show deleted">{{ isCompact ? "Deleted" : "Show deleted" }}</span>
                            </GButton>
                        </template>
                    </div>
                </template>
            </ListHeader>
        </div>

        <div v-if="loading" class="h-100">
            <GAlert variant="info" show>
                <LoadingSpan message="Loading histories" />
            </GAlert>
        </div>
        <div v-else-if="!loading && !overlay && noItems" class="h-100">
            <GAlert id="history-list-empty" variant="info" show>
                No histories found. You may create or import new histories using the buttons above.
            </GAlert>
        </div>
        <span v-else-if="!loading && !overlay && (noResults || hasInvalidFilters)" class="h-100">
            <GAlert v-if="!hasInvalidFilters" id="no-history-found" variant="info" show>
                No histories found matching: <span class="font-weight-bold">{{ filterText }}</span>
            </GAlert>

            <GAlert v-else id="no-history-found-invalid" variant="danger" show>
                <Heading h4 inline size="sm" class="flex-grow-1 mb-2">Invalid filters in query:</Heading>
                <ul>
                    <li v-for="[invalidKey, value] in Object.entries(invalidFilters)" :key="invalidKey">
                        <b>{{ invalidKey }}</b>
                        : {{ value }}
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
        <GOverlay
            v-else
            id="history-list-overlay"
            :show="overlay"
            class="h-100 d-flex flex-column history-list-overlay">
            <HistoryCardList
                :histories="historiesLoaded"
                :shared-view="sharedView"
                :published-view="publishedView"
                :archived-view="archivedView"
                :grid-view="currentListViewMode === 'grid'"
                :selectable="myView || sharedView"
                :selected-history-ids="selectedHistories"
                :item-refs="itemRefs"
                :range-select-anchor="initSelectedItem"
                :clickable="true"
                @refreshList="load"
                @select="onSelectHistory"
                @on-key-down="onKeyDown"
                @on-history-card-click="onClick"
                @updateFilter="updateFilterValue"
                @tagClick="(tag: string) => updateFilterValue('tag', `'${tag}'`)" />
        </GOverlay>

        <div class="history-list-footer d-flex mt-1 align-items-center">
            <div
                v-if="myView && selectedHistories.length"
                class="history-list-footer-bulk-actions d-flex flex-gapx-1 w-100 position-absolute">
                <GButton
                    v-if="!showDeleted"
                    id="history-list-footer-bulk-delete-button"
                    v-g-tooltip.hover
                    :title="bulkDeleteOrRestoreLoading ? 'Deleting histories' : 'Delete selected histories'"
                    :disabled="bulkDeleteOrRestoreLoading"
                    size="small"
                    color="blue"
                    @click="() => onBulkDeleteOrPurge()">
                    <span v-if="!bulkDeleteOrRestoreLoading">
                        <FontAwesomeIcon :icon="faTrash" fixed-width />
                        Delete ({{ selectedHistories.length }})
                    </span>
                    <LoadingSpan v-else message="Deleting" />
                </GButton>
                <GButton
                    v-else
                    id="history-list-footer-bulk-restore-button"
                    v-g-tooltip.hover
                    :title="bulkDeleteOrRestoreLoading ? 'Restoring histories' : 'Restore selected histories'"
                    :disabled="bulkDeleteOrRestoreLoading"
                    size="small"
                    color="blue"
                    @click="onBulkRestore">
                    <span v-if="!bulkDeleteOrRestoreLoading">
                        <FontAwesomeIcon :icon="faTrashRestore" fixed-width />
                        Restore ({{ selectedHistories.length }})
                    </span>
                    <LoadingSpan v-else message="Restoring" />
                </GButton>

                <GButton
                    v-if="showBulkPurge"
                    id="history-list-footer-bulk-purge-button"
                    v-g-tooltip.hover
                    :title="bulkPurgeLoading ? 'Purging histories' : 'Purge selected histories'"
                    :disabled="bulkPurgeLoading"
                    size="small"
                    color="blue"
                    @click="() => onBulkDeleteOrPurge(true)">
                    <span v-if="!bulkPurgeLoading">
                        <FontAwesomeIcon :icon="faBurn" fixed-width />
                        Purge ({{ selectedHistories.length }})
                    </span>
                    <LoadingSpan v-else message="Purging" />
                </GButton>

                <GButton
                    v-if="!showDeleted"
                    id="history-list-footer-bulk-add-tags-button"
                    v-g-tooltip.hover
                    :title="bulkTagsLoading ? 'Adding tags' : 'Add tags to selected histories'"
                    :disabled="bulkTagsLoading"
                    size="small"
                    color="blue"
                    @click="onToggleBulkTags">
                    <span v-if="!bulkTagsLoading">
                        <FontAwesomeIcon :icon="faTags" fixed-width />
                        Add tags ({{ selectedHistories.length }})
                    </span>
                    <LoadingSpan v-else message="Adding tags" />
                </GButton>

                <GButton
                    v-if="showBulkMultiview"
                    id="history-list-footer-bulk-open-multiview-button"
                    v-g-tooltip.hover
                    title="Open selected histories in multiview"
                    size="small"
                    color="blue"
                    @click="onBulkOpenInMultiview">
                    <FontAwesomeIcon :icon="faColumns" fixed-width />
                    Open in Multiview ({{ selectedHistories.length }})
                </GButton>
            </div>
            <div
                v-else-if="sharedView && selectedHistories.length"
                class="history-list-footer-bulk-actions d-flex flex-gapx-1 w-100 position-absolute">
                <GButton
                    id="history-list-footer-bulk-unshare-button"
                    v-g-tooltip.hover
                    :title="bulkUnshareLoading ? 'Removing shared histories' : 'Remove selected histories from Shared'"
                    :disabled="bulkUnshareLoading"
                    size="small"
                    color="blue"
                    @click="onBulkUnshareWithMe">
                    <span v-if="!bulkUnshareLoading">
                        <FontAwesomeIcon :icon="faUserSlash" fixed-width />
                        Remove from Shared ({{ selectedHistories.length }})
                    </span>
                    <LoadingSpan v-else message="Removing" />
                </GButton>
            </div>

            <BPagination
                class="mx-0 my-auto w-100"
                :value="currentPage"
                :total-rows="totalHistories"
                :per-page="limit"
                align="right"
                size="sm"
                first-number
                last-number
                @change="onPageChange" />
        </div>

        <TagsSelectionDialog
            :show="showBulkAddTagsModal"
            :title="`Add tags to ${selectedHistories.length} selected ${
                selectedHistories.length > 1 ? 'histories' : 'history'
            }`"
            @cancel="onToggleBulkTags"
            @ok="onBulkTagsAdd" />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.history-list-overlay {
    scroll-behavior: smooth;
    min-height: 150px;

    overflow-y: auto;
    overflow-x: hidden;
}

// On a phone the header would leave the cards a sliver of the screen, so the whole list scrolls.
@include compact-viewport {
    .history-list-overlay {
        flex: none;
        height: auto !important;
        overflow: visible;
    }

    .history-list-footer {
        position: sticky;
        // over the padding of the list, which scrolls
        bottom: -0.25rem;
        z-index: 2;
        flex-wrap: wrap;
        gap: 0.25rem;
        padding: 0.25rem 0;
        background: $body-bg;

        .history-list-footer-bulk-actions {
            position: static !important;
            flex-wrap: wrap;
        }
    }

    // A phone held on its side is too short for a pinned footer: the pages follow the cards, and
    // the footer only stays in reach while it holds the actions on a selection.
    @include short-viewport {
        .history-list-footer:not(:has(.history-list-footer-bulk-actions)) {
            position: static;
        }

        // The screen is wide enough for those actions next to the pages.
        .history-list-footer {
            flex-wrap: nowrap;

            .history-list-footer-bulk-actions {
                flex: none;
                width: auto !important;
            }
        }
    }
}
</style>
