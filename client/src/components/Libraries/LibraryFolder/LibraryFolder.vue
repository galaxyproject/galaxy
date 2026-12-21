<template>
    <div>
        <FolderTopBar
            v-model:include-deleted="includeDeleted"
            :search-text="searchText"
            :can-add-library-item="canAddLibraryItem"
            :folder-contents="folderContents"
            :folder-id="currentFolderId"
            :selected="selected"
            :metadata="folder_metadata"
            :unselected="unselected"
            :is-all-selected-mode="isAllSelectedMode"
            :has-readme="!!renderedReadme"
            :readme-visible="showReadme.value && !!renderedReadme"
            @updateSearch="updateSearchValue($event)"
            @refreshTable="refreshTable"
            @refreshTableContent="refreshTableContent"
            @fetchFolderContents="fetchFolderContents($event)"
            @deleteFromTable="deleteFromTable"
            @setBusy="setBusy($event)"
            @newFolder="newFolder"
            @toggleReadme="toggleReadme" />

        <div class="library-content-container">
            <div class="library-main-content" :class="{ 'with-readme': showReadme.value && renderedReadme }">
                <GTable
                    id="folder_list_body"
                    ref="folderTable"
                    class="mb-4"
                    clickable-rows
                    hover
                    selectable
                    show-empty
                    :stacked="isCompact ? 'sm' : false"
                    show-select-all
                    striped
                    :fields="fields"
                    :items="folderContents"
                    :per-page="perPage"
                    :selected-items="selectedIndices"
                    :select-checkbox-title="selectCheckboxTitle"
                    :sort-by="sortBy"
                    :sort-desc="sortDesc"
                    :local-sorting="false"
                    @sort-changed="onSort"
                    @select-all="toggleSelect"
                    @row-select="onRowSelect">
                    <template v-slot:empty>
                        <div v-if="isBusy" class="text-center my-2">
                            <LoadingSpan classes="align-middle" />
                        </div>
                        <div v-else class="empty-folder-message">
                            This folder is either empty or you do not have proper access permissions to see the
                            contents. If you expected something to show up please consult the
                            <a href="https://galaxyproject.org/data-libraries/#permissions" target="_blank">
                                library security wikipage
                            </a>
                        </div>
                    </template>

                    <!-- Name -->
                    <template v-slot:cell(name)="row">
                        <div class="d-flex flex-gapx-1 align-items-center">
                            <FontAwesomeIcon
                                v-if="row.item.type === 'folder'"
                                :icon="faFolder"
                                title="Folder"
                                fixed-width />
                            <FontAwesomeIcon
                                v-else-if="row.item.type === 'file'"
                                :icon="faFile"
                                title="Dataset"
                                fixed-width />

                            <div v-if="row.item.editMode" @click="onRowClick">
                                <textarea
                                    v-if="row.item.isNewFolder"
                                    :ref="'name' + row.item.id"
                                    v-model="row.item.name"
                                    class="form-control"
                                    name="input_folder_name"
                                    rows="3" />
                                <textarea
                                    v-else
                                    :ref="'name' + row.item.id"
                                    class="form-control"
                                    :value="row.item.name"
                                    rows="3" />
                            </div>
                            <div v-else-if="!row.item.deleted">
                                <GLink
                                    v-if="row.item.type === 'folder'"
                                    :to="{ name: `LibraryFolder`, params: { folder_id: `${row.item.id}` } }">
                                    {{ row.item.name }}
                                </GLink>
                                <GLink
                                    v-else
                                    :to="{
                                        name: `LibraryDataset`,
                                        params: { folder_id: folder_id, dataset_id: `${row.item.id}` },
                                    }">
                                    {{ row.item.name }}
                                </GLink>
                            </div>
                            <!-- Deleted Item-->
                            <div v-else>
                                <div class="deleted-item">{{ row.item.name }}</div>
                            </div>
                        </div>
                    </template>

                    <!-- Description -->
                    <template v-slot:cell(message)="row">
                        <div v-if="row.item.editMode">
                            <textarea
                                v-if="row.item.isNewFolder"
                                :ref="'description' + row.item.id"
                                v-model="row.item.description"
                                class="form-control input_folder_description"
                                rows="3" />
                            <textarea
                                v-else
                                :ref="'description' + row.item.id"
                                class="form-control input_folder_description"
                                :value="row.item.description"
                                rows="3" />
                        </div>
                        <div v-else>
                            <div v-if="getMessage(row.item)" class="description-field">
                                <div
                                    v-if="
                                        getMessage(row.item).length > maxDescriptionLength &&
                                        !expandedMessage.includes(row.item.id)
                                    ">
                                    <span
                                        v-sanitize-html="
                                            linkify(getMessage(row.item).substring(0, maxDescriptionLength))
                                        "
                                        class="shrinked-description"
                                        :title="getMessage(row.item)">
                                    </span>

                                    <span :title="getMessage(row.item)"> ...</span>
                                    <GLink dark thin class="more-text-btn" @click.stop="expandMessage(row.item)">
                                        (more)
                                    </GLink>
                                </div>
                                <div v-else v-sanitize-html="linkify(getMessage(row.item))" />
                            </div>
                        </div>
                    </template>

                    <template v-slot:cell(type)="row">
                        <div v-if="row.item.type === 'folder'">{{ row.item.type }}</div>
                        <div v-else-if="row.item.type === 'file'">{{ row.item.file_ext }}</div>
                    </template>

                    <template v-slot:cell(raw_size)="row">
                        <div v-if="row.item.type === 'file'">{{ bytesToString(row.item.raw_size) }}</div>
                    </template>

                    <template v-slot:cell(state)="row">
                        <div v-if="row.item.state != 'ok'">
                            {{ row.item.state }}
                        </div>
                    </template>

                    <template v-slot:cell(update_time)="row">
                        <UtcDate v-if="row.item.update_time" :date="row.item.update_time" mode="elapsed" />
                    </template>

                    <template v-slot:cell(is_unrestricted)="row">
                        <FontAwesomeIcon v-if="row.item.is_unrestricted" title="Unrestricted dataset" :icon="faGlobe" />
                        <FontAwesomeIcon v-else-if="row.item.deleted" title="Marked deleted" :icon="faBan" />
                        <FontAwesomeIcon v-else-if="row.item.is_private" title="Private dataset" :icon="faKey" />
                        <FontAwesomeIcon
                            v-else-if="row.item.is_private === false && row.item.is_unrestricted === false"
                            title="Restricted dataset"
                            :icon="faShieldAlt" />
                    </template>

                    <template v-slot:cell(buttons)="row">
                        <div v-if="row.item.editMode">
                            <button
                                class="primary-button btn-sm permission_folder_btn save_folder_btn"
                                :title="'save ' + row.item.name"
                                @click.stop="row.item.isNewFolder ? createNewFolder(row.item) : saveChanges(row.item)">
                                <FontAwesomeIcon :icon="faSave" />
                                Save
                            </button>

                            <button
                                class="primary-button btn-sm permission_folder_btn"
                                title="Discard Changes"
                                @click.stop="toggleEditMode(row.item)">
                                <FontAwesomeIcon :icon="faTimes" />
                                Cancel
                            </button>
                        </div>
                        <div v-else>
                            <GButton
                                v-if="row.item.can_manage && !row.item.deleted && row.item.type === 'folder'"
                                data-toggle="tooltip"
                                data-placement="top"
                                size="small"
                                class="lib-btn permission_folder_btn edit_folder_btn"
                                :title="'Edit ' + row.item.name"
                                @click.stop="toggleEditMode(row.item)">
                                <FontAwesomeIcon :icon="faPencilAlt" />
                                Edit
                            </GButton>

                            <GButton
                                v-if="currentUser?.is_admin"
                                size="small"
                                class="lib-btn permission_lib_btn"
                                :title="`Permissions of ${row.item.name}`"
                                :to="`${navigateToPermission(row.item)}`"
                                @click.stop>
                                <FontAwesomeIcon :icon="faUsers" />
                                Manage
                            </GButton>

                            <button
                                v-if="row.item.deleted"
                                :title="'Undelete ' + row.item.name"
                                class="lib-btn primary-button btn-sm undelete_dataset_btn"
                                type="button"
                                @click.stop="undelete(row.item, folder_id)">
                                <FontAwesomeIcon :icon="faUnlock" />
                                Undelete
                            </button>
                        </div>
                    </template>
                </GTable>

                <!-- hide pagination if the table is loading-->
                <div class="folder-pagination">
                    <div class="folder-pagination-row">
                        <div v-if="isBusy" class="folder-pagination-pages">
                            <LoadingSpan />
                        </div>
                        <GPagination
                            v-else
                            class="folder-pagination-pages"
                            :model-value="currentPage"
                            :total-rows="total_rows"
                            :per-page="Number(perPage)"
                            @update:model-value="changePage" />

                        <div class="folder-pagination-per-page">
                            <BFormInput
                                id="paginationPerPage"
                                v-model="perPage"
                                class="pagination-input-field"
                                aria-labelledby="paginationPerPageText"
                                autocomplete="off"
                                type="number" />

                            <span id="paginationPerPageText" class="text-muted pagination-total-pages-text">
                                per page, {{ total_rows }} total
                            </span>
                        </div>
                    </div>
                </div>
            </div>
            <div v-if="showReadme.value && renderedReadme" class="readme-panel">
                <div class="readme-panel-content">
                    <div v-sanitize-html:links="renderedReadme" />
                </div>
            </div>
        </div>
    </div>
</template>

<script>
import { faFile, faFolder, faSave } from "@fortawesome/free-regular-svg-icons";
import {
    faBan,
    faGlobe,
    faKey,
    faPencilAlt,
    faShieldAlt,
    faTimes,
    faUnlock,
    faUsers,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BFormInput } from "bootstrap-vue";
import linkifyHtml from "linkify-html";
import { mapState } from "pinia";

import { DEFAULT_PER_PAGE, MAX_DESCRIPTION_LENGTH } from "@/components/Libraries/library-utils";
import { useMarkdown } from "@/composables/markdown";
import { usePersistentRef } from "@/composables/persistentRef";
import { usePersistentToggle } from "@/composables/persistentToggle";
import { Toast } from "@/composables/toast";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { sanitizeHtml } from "@/directives/sanitizeHtml";
import { getAppRoot } from "@/onload/loadConfig";
import { useUserStore } from "@/stores/userStore";
import localize from "@/utils/localization";
import Utils from "@/utils/utils";

import { Services } from "./services";
import { libraryFolderFields } from "./table-fields";

import FolderTopBar from "./TopToolbar/FolderTopBar.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import GPagination from "@/components/BaseComponents/GPagination.vue";
import GTable from "@/components/Common/GTable.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import UtcDate from "@/components/UtcDate.vue";

const { renderMarkdown } = useMarkdown({ openLinksInNewPage: true, removeNewlinesAfterList: true });

function initialFolderState() {
    return {
        canAddLibraryItem: false,
        selected: [],
        unselected: [],
        expandedMessage: [],
        folderContents: [],
        includeDeleted: false,
        isAllSelectedMode: false,
    };
}
export default {
    components: {
        BFormInput,
        FolderTopBar,
        FontAwesomeIcon,
        GButton,
        GLink,
        GPagination,
        GTable,
        LoadingSpan,
        UtcDate,
    },
    beforeRouteUpdate(to) {
        this.getFolder(to.params.folder_id, to.params.page ? Number(to.params.page) : to.params.page);
    },
    props: {
        folder_id: {
            type: String,
            required: true,
        },
        page: {
            type: Number,
            default: 1,
            required: false,
        },
    },
    setup() {
        // The table stacks in the phone layout only: a narrow center panel on a desktop keeps the columns.
        const { isCompact } = useCompactViewport();
        return { isCompact };
    },
    data() {
        return {
            ...initialFolderState(),
            ...{
                // Icons
                faBan,
                faFile,
                faFolder,
                faGlobe,
                faKey,
                faPencilAlt,
                faSave,
                faShieldAlt,
                faTimes,
                faUnlock,
                faUsers,
                // Data
                currentPage: 1,
                sortBy: "name",
                sortDesc: false,
                searchText: "",
                currentFolderId: null,
                error: null,
                isBusy: false,
                folder_metadata: {},
                fields: libraryFolderFields(),
                selectMode: "multi",
                perPage: DEFAULT_PER_PAGE,
                maxDescriptionLength: MAX_DESCRIPTION_LENGTH,
                total_rows: 0,
                root: getAppRoot(),
            },
        };
    },
    computed: {
        ...mapState(useUserStore, ["currentUser"]),
        selectedIndices() {
            return this.folderContents
                .map((item, index) => ({ item, index }))
                .filter(({ item }) => this.isRowSelected(item))
                .map(({ index }) => index);
        },
        renderedReadme() {
            return this.folder_metadata.readme ? renderMarkdown(this.folder_metadata.readme) : "";
        },
    },
    watch: {
        perPage(newValue) {
            if (this.perPageRef) {
                this.perPageRef.value = newValue;
            }
            this.fetchFolderContents();
        },
        includeDeleted() {
            this.fetchFolderContents();
        },
        sortBy() {
            this.fetchFolderContents();
        },
        sortDesc() {
            this.fetchFolderContents();
        },
    },
    created() {
        this.services = new Services({ root: this.root });
        this.perPageRef = usePersistentRef("library-folder-per-page", DEFAULT_PER_PAGE);
        this.perPage = this.perPageRef.value;
        const readmeToggle = usePersistentToggle("library-folder-readme", true);
        this.showReadme = readmeToggle.toggled;
        this.toggleReadme = readmeToggle.toggle;
        this.getFolder(this.folder_id, this.page);
    },
    methods: {
        getFolder(folder_id, page) {
            this.currentFolderId = folder_id;
            this.currentPage = page;
            this.resetData();
            this.fetchFolderContents();
        },
        resetData() {
            const data = initialFolderState();
            Object.keys(data).forEach((k) => (this[k] = data[k]));
            // Restore perPage from localStorage after reset
            if (this.perPageRef) {
                this.perPage = this.perPageRef.value;
            }
        },
        onSort(sortBy, sortDesc) {
            this.sortBy = sortBy;
            this.sortDesc = sortDesc;
        },
        fetchFolderContents() {
            this.setBusy(true);
            this.services
                .getFolderContents(
                    this.currentFolderId,
                    this.includeDeleted,
                    this.sortBy,
                    this.sortDesc,
                    this.perPage,
                    (this.currentPage ? this.currentPage - 1 : 0) * this.perPage,
                    this.searchText,
                )
                .then((response) => {
                    this.folderContents = response.folder_contents;
                    this.folder_metadata = response.metadata;
                    this.canAddLibraryItem = response.metadata.can_add_library_item;
                    this.total_rows = response.metadata.total_rows;
                    // The pager does not clamp a page past the end, which would leave an empty table
                    const lastPage = Math.max(Math.ceil(this.total_rows / this.perPage), 1);
                    if (this.currentPage > lastPage) {
                        this.changePage(lastPage);
                    }
                    if (this.isAllSelectedMode) {
                        this.selected = [];
                        this.selectAllRenderedRows();
                    }
                    this.setBusy(false);
                })
                .catch((error) => {
                    this.error = error;
                });
        },
        updateSearchValue(value) {
            this.searchText = value;
            this.folderContents = [];
            this.fetchFolderContents();
        },
        selectAllRenderedRows() {
            const selectedRows = this.folderContents.filter(
                (row) => !row.isNewFolder && !row.deleted && !this.unselected.some((unsel) => unsel.id === row.id),
            );
            this.selected = selectedRows;
        },
        clearRenderedSelectedRows() {
            this.selected = [];
        },
        refreshTable() {
            this.$refs.folderTable.refresh();
        },
        refreshTableContent() {
            this.fetchFolderContents();
        },
        deleteFromTable(deletedItem) {
            this.folderContents = this.folderContents.filter((element) => {
                if (element.id !== deletedItem.id) {
                    return element;
                }
            });
        },
        isAllSelectedOnPage() {
            // Since we cannot select new folders, toggle should clear all if all rows match, expect new folders
            let unselectable = 0;

            this.folderContents.forEach((row) => {
                if (row.isNewFolder || row.deleted) {
                    unselectable++;
                }
            });

            const numItems = this.folderContents.length;
            if (numItems === 0 || numItems === unselectable) {
                return false;
            }

            const selectedOnPage = this.folderContents.filter((row) => this.isRowSelected(row)).length;
            return selectedOnPage + unselectable === numItems;
        },
        toggleSelect() {
            this.unselected = [];
            if (this.isAllSelectedOnPage()) {
                this.isAllSelectedMode = false;
                this.clearRenderedSelectedRows();
            } else {
                this.isAllSelectedMode = true;
                this.selectAllRenderedRows();
            }
        },
        newFolder() {
            this.folderContents.unshift({
                editMode: true,
                isNewFolder: true,
                type: "folder",
                name: "",
                description: "",
            });
            this.refreshTable();
        },
        selectCheckboxTitle(item) {
            // A new folder row has no name until the user types one.
            return item.name ? `${localize("Select")} ${item.name}` : localize("Select for bulk actions");
        },
        isRowSelected(row) {
            if (this.isAllSelectedMode) {
                return !row.isNewFolder && !row.deleted && !this.unselected.some((unsel) => unsel.id === row.id);
            }
            return this.selected.some((selectedItem) => selectedItem.id === row.id);
        },
        onRowSelect({ item, selected }) {
            if (item.isNewFolder || item.deleted) {
                return;
            }

            if (selected) {
                // Add to selection
                const alreadySelected = this.selected.some((selectedItem) => selectedItem.id === item.id);
                if (!alreadySelected) {
                    this.selected.push(item);
                }
                // Remove from unselected if in all-select mode
                if (this.isAllSelectedMode) {
                    const unselectedIndex = this.unselected.findIndex((unsel) => unsel.id === item.id);
                    if (unselectedIndex > -1) {
                        this.unselected.splice(unselectedIndex, 1);
                    }
                }
            } else {
                // Remove from selection
                const selected_array_index = this.selected.findIndex((selectedItem) => selectedItem.id === item.id);
                if (selected_array_index > -1) {
                    this.selected.splice(selected_array_index, 1);
                }
                // Add to unselected if in all-select mode
                if (this.isAllSelectedMode) {
                    this.unselected.push(item);
                    if (this.total_rows === this.unselected.length) {
                        // if user presses `selectAll` and unselects everything manually
                        this.isAllSelectedMode = false;
                        this.unselected = [];
                    }
                }
            }
        },
        onRowClick({ item }) {
            // Navigate to folder/file when clicking on row
            if (item.type === "folder") {
                this.$router.push(`/libraries/folders/${item.id}`);
            }
        },
        bytesToString(raw_size) {
            return Utils.bytesToString(raw_size);
        },
        navigateToPermission(element) {
            if (element.type === "file") {
                return `/libraries/folders/${this.folder_id}/dataset/${element.id}/permissions`;
            } else if (element.type === "folder") {
                return `/libraries/folders/${element.id}/permissions`;
            }
        },
        getMessage(element) {
            if (element.type === "file") {
                return element.message;
            } else if (element.type === "folder") {
                return element.description;
            }
        },
        expandMessage(element) {
            this.expandedMessage.push(element.id);
        },
        setBusy(value) {
            this.isBusy = value;
        },
        linkify(raw_text) {
            // Clean before linkifying: linkify-html tokenizes its input as HTML, so a
            // bare "<" in plain text would otherwise be read as the start of a tag.
            return linkifyHtml(sanitizeHtml(raw_text));
        },
        toggleEditMode(item) {
            item.editMode = !item.editMode;
            this.folderContents = this.folderContents.filter((item) => {
                if (!item.isNewFolder) {
                    return item;
                }
            });
            this.refreshTable();
        },
        createNewFolder: function (folder) {
            if (!folder.name) {
                Toast.error("Folder's name is missing.");
            } else if (folder.name.length < 3) {
                Toast.warning("Folder name has to be at least 3 characters long.");
            } else {
                this.services.newFolder(
                    {
                        parent_id: this.currentFolderId,
                        name: folder.name,
                        description: folder.description,
                    },
                    (resp) => {
                        folder.id = resp.id;
                        folder.update_time = resp.update_time;
                        folder.editMode = false;
                        folder.can_manage = true;
                        folder.isNewFolder = false;

                        this.refreshTable();
                        Toast.success("Folder created.");
                    },
                    () => {
                        Toast.error("An error occurred.");
                    },
                );
            }
        },
        undelete: function (element, parent_folder) {
            const onError = (response) => {
                const message = `${element.type === "folder" ? "Folder" : "Dataset"}`;
                if (typeof response.responseJSON !== "undefined") {
                    Toast.error(`${message} was not undeleted. ${response.responseJSON.err_msg}`);
                } else {
                    Toast.error(`An error occurred! ${message} was not undeleted. Please try again.`);
                }
            };
            if (element.type === "folder") {
                this.services.undeleteFolder(
                    element,
                    (response) => {
                        element.deleted = response.deleted;
                        this.refreshTable();
                        Toast.success("Folder undeleted.");
                    },
                    onError,
                );
            } else {
                this.services.undeleteDataset(
                    element,
                    (response) => {
                        element.deleted = response.deleted;
                        this.refreshTable();
                        Toast.addToast("Dataset undeleted. Click here to see it.", {
                            variant: "success",
                            to: `/libraries/folders/${parent_folder}/dataset/${element.id}`,
                        });
                    },
                    onError,
                );
            }
        },
        changePage(page) {
            this.$router.push({ name: `LibraryFolder`, params: { folder_id: this.folder_id, page: page } });
        },
        /*
         Former code, adopted to work with Vue
        */
        saveChanges(folder) {
            let is_changed = false;
            const new_name = this.$refs[`name${folder.id}`].value;
            if (new_name && new_name !== folder.name) {
                if (new_name.length > 2) {
                    folder.name = new_name;
                    is_changed = true;
                } else {
                    Toast.warning("Folder name has to be at least 3 characters long.");
                    return;
                }
            }
            const new_description = this.$refs[`description${folder.id}`].value;
            if (typeof new_description !== "undefined" && new_description !== folder.description) {
                folder.description = new_description;
                is_changed = true;
            }
            if (is_changed) {
                this.services.updateFolder(
                    folder,
                    () => {
                        Toast.success("Changes to folder saved.");
                        folder.editMode = false;
                        this.refreshTable();
                    },
                    (error) => {
                        if (error.data && error.data.err_msg) {
                            Toast.error(error.data.err_msg);
                        } else {
                            Toast.error("An error occurred while attempting to update the folder.");
                        }
                    },
                );
            } else {
                Toast.info("Nothing has changed.");
            }
        },
    },
};
</script>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

/* Table and pagination styles */
th:focus {
    outline: none !important;
}

.folder-pagination {
    container-type: inline-size;
    margin-bottom: var(--spacing-4);
}

// Side columns of equal width keep the pager at the exact centre while the per-page field sits to its right
.folder-pagination-row {
    display: grid;
    grid-template-columns: 1fr auto 1fr;
    align-items: center;
    column-gap: var(--spacing-4);
}

// Drop GPagination's bottom margin so the pages and the per-page field share one centre line
.folder-pagination-pages {
    grid-column: 2;
    margin-bottom: 0;
}

.folder-pagination-per-page {
    grid-column: 3;
    justify-self: start;
    display: flex;
    align-items: center;
    gap: var(--spacing-1);
}

// Too narrow for three columns: wrap and centre instead of overflowing
@container (max-width: #{$breakpoint-md}) {
    .folder-pagination-row {
        display: flex;
        flex-wrap: wrap;
        justify-content: center;
        row-gap: var(--spacing-2);
    }
}

.pagination-input-field {
    max-width: 60px;
}

.more-text-btn {
    margin-left: 0.25rem;
    font-size: 60%;
}

.description-field {
    width: 40rem;
}

.empty-folder-message {
    text-align: center;
}

.select-checkbox {
    color: navy;
}

.deleted-item {
    color: grey;
}

.lib-btn {
    margin-bottom: 2%;
}

/* Library content container with split pane */
.library-content-container {
    display: flex;
    flex-wrap: wrap;
    gap: 1rem;
}

.library-main-content {
    flex: 2 1 30rem;
    min-width: 0;
}

.library-main-content :deep(table) {
    table-layout: auto;
    width: 100%;
}

.library-main-content.with-readme :deep(.description-field) {
    max-width: 200px;
    overflow: hidden;
    text-overflow: ellipsis;
}

/* README panel; wraps below the table when there isn't room beside it */
.readme-panel {
    flex: 1 1 22rem;
    min-width: 0;
    border-left: 1px solid $gray-200;
    padding-left: 1rem;
    overflow-y: auto;
    max-height: calc(100vh - 200px);
}

.readme-panel-content {
    line-height: 1.6;
}

.readme-panel-content :deep(h1),
.readme-panel-content :deep(h2),
.readme-panel-content :deep(h3) {
    margin-top: 1.25em;
    margin-bottom: 0.5em;
    border-bottom: 1px solid $gray-200;
    padding-bottom: 0.3em;
}

.readme-panel-content :deep(h1) {
    font-size: 1.5rem;
}

.readme-panel-content :deep(h2) {
    font-size: 1.25rem;
}

.readme-panel-content :deep(h3) {
    font-size: 1.1rem;
}

.readme-panel-content :deep(pre) {
    background-color: $gray-100;
    padding: 1em;
    border-radius: 6px;
}

.readme-panel-content :deep(blockquote) {
    padding: 0.5em 1em;
    color: $gray-600;
    border-left: 0.25em solid $gray-300;
}
</style>
