<template>
    <div v-if="dataset">
        <div v-if="!isEditMode">
            <LibraryBreadcrumb :current-id="dataset_id" :full_path="dataset.full_path" />

            <!-- Toolbar -->
            <BButton
                title="Download dataset"
                class="mr-1 mb-2"
                data-test-id="download-btn"
                @click="download(datasetDownloadFormat, dataset_id)">
                <FontAwesomeIcon :icon="faDownload" />
                Download
            </BButton>

            <BButton
                title="Import dataset into history"
                class="mr-1 mb-2"
                data-test-id="import-history-btn"
                @click="importToHistory">
                <FontAwesomeIcon :icon="faBook" />
                to History
            </BButton>

            <span v-if="dataset.can_user_modify">
                <BButton
                    title="Modify library item"
                    class="mr-1 mb-2"
                    data-test-id="modify-btn"
                    @click="isEditMode = true">
                    <FontAwesomeIcon :icon="faPencilAlt" />
                    Modify
                </BButton>

                <BButton
                    title="Attempt to detect the format of dataset"
                    class="mr-1 mb-2"
                    data-test-id="auto-detect-btn"
                    @click="detectDatatype">
                    <FontAwesomeIcon :icon="faRedo" />
                    Auto-detect datatype
                </BButton>
            </span>

            <BButton
                v-if="currentUser?.is_admin"
                title="Manage permissions"
                class="mr-1 mb-2"
                :to="{
                    name: 'LibraryFolderDatasetPermissions',
                    params: { folder_id: folder_id, dataset_id: dataset_id },
                }"
                data-test-id="permissions-btn">
                <FontAwesomeIcon :icon="faUsers" />
                Permissions
            </BButton>
        </div>

        <div v-if="dataset.is_unrestricted" data-test-id="unrestricted-msg">
            This dataset is unrestricted so everybody with the link can access it.
            <CopyToClipboard
                message="A link to current dataset was copied to your clipboard"
                :text="currentRouteName"
                title="Copy link to this dataset " />
        </div>

        <!-- Table -->
        <GTable
            v-if="table_items"
            class="dataset_table mt-2"
            compact
            hide-header
            striped
            :fields="fields"
            :items="table_items"
            data-test-id="dataset-table">
            <template v-slot:cell(name)="row">
                <strong>{{ row.item.name }}</strong>
            </template>

            <template v-slot:cell(value)="row">
                <div v-if="isEditMode">
                    <BFormInput
                        v-if="row.item.name === fieldTitles.name"
                        v-model="modifiedDataset.name"
                        :value="row.item.value" />
                    <DatatypesProvider
                        v-else-if="row.item.name === fieldTitles.file_ext"
                        v-slot="{ item: datatypes, loading: loadingDatatypes, error: datatypesError }">
                        <span v-if="datatypesError" data-test-id="datatypes-error">
                            {{ dataset.file_ext }}
                            <span class="text-danger">(Unable to load datatypes: {{ datatypesError }})</span>
                        </span>
                        <SingleItemSelector
                            v-else
                            collection-name="Data Types"
                            :loading="loadingDatatypes"
                            :items="datatypes"
                            :current-item="datatypes?.find((datatype) => datatype.id === dataset.file_ext)"
                            @update:selected-item="onSelectedDatatype" />
                    </DatatypesProvider>
                    <DbKeyProvider
                        v-else-if="row.item.name === fieldTitles.genome_build"
                        v-slot="{ item: dbkeys, loading: loadingDbKeys }">
                        <SingleItemSelector
                            collection-name="Database/Builds"
                            :loading="loadingDbKeys"
                            :items="dbkeys"
                            :current-item="dbkeys?.find((dbkey) => dbkey.id === dataset.genome_build)"
                            @update:selected-item="onSelectedDbKey" />
                    </DbKeyProvider>
                    <BFormInput
                        v-else-if="row.item.name === fieldTitles.message"
                        v-model="modifiedDataset.message"
                        :value="row.item.value" />
                    <BFormInput
                        v-else-if="row.item.name === fieldTitles.misc_info"
                        v-model="modifiedDataset.misc_info"
                        :value="row.item.value" />
                    <div v-else>{{ row.item.value }}</div>
                </div>
                <div v-else>
                    <div>{{ row.item.value }}</div>
                </div>
            </template>
        </GTable>

        <!-- Edit Controls -->
        <div v-if="isEditMode">
            <BButton class="mr-1 mb-2" @click="isEditMode = false">
                <FontAwesomeIcon :icon="faTimes" />
                Cancel
            </BButton>

            <BButton class="mr-1 mb-2" @click="updateDataset">
                <FontAwesomeIcon :icon="faSave" />
                Save
            </BButton>
        </div>

        <!-- Peek View -->
        <div v-if="dataset.peek" v-sanitize-html:peek="dataset.peek" data-test-id="peek-view" class="break-word" />
    </div>
</template>

<script>
import { faSave } from "@fortawesome/free-regular-svg-icons";
import { faBook, faDownload, faPencilAlt, faRedo, faTimes, faUsers } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BButton, BFormInput } from "bootstrap-vue";
import { mapState } from "pinia";

import { buildFields } from "@/components/Libraries/library-utils";
import { fieldTitles } from "@/components/Libraries/LibraryFolder/LibraryFolderDataset/constants";
import { Services } from "@/components/Libraries/LibraryFolder/services";
import download from "@/components/Libraries/LibraryFolder/TopToolbar/download";
import mod_import_dataset from "@/components/Libraries/LibraryFolder/TopToolbar/import-to-history/import-dataset";
import { DatatypesProvider, DbKeyProvider } from "@/components/providers";
import { Toast } from "@/composables/toast";
import { useUserStore } from "@/stores/userStore";

import GTable from "@/components/Common/GTable.vue";
import CopyToClipboard from "@/components/CopyToClipboard.vue";
import LibraryBreadcrumb from "@/components/Libraries/LibraryFolder/LibraryBreadcrumb.vue";
import SingleItemSelector from "@/components/SingleItemSelector.vue";

export default {
    components: {
        BButton,
        BFormInput,
        LibraryBreadcrumb,
        CopyToClipboard,
        FontAwesomeIcon,
        GTable,
        DbKeyProvider,
        DatatypesProvider,
        SingleItemSelector,
    },
    props: {
        dataset_id: {
            type: String,
            required: true,
        },
        folder_id: {
            type: String,
            required: true,
        },
    },
    data() {
        return {
            faBook,
            faDownload,
            faPencilAlt,
            faRedo,
            faSave,
            faTimes,
            faUsers,
            dataset: undefined,
            modifiedDataset: {},
            currentRouteName: window.location.href,
            datasetDownloadFormat: "uncompressed",
            download: download,
            isEditMode: false,
            fieldTitles: fieldTitles,
            table_items: [],
            fields: [{ key: "name" }, { key: "value" }],
        };
    },
    computed: {
        ...mapState(useUserStore, ["currentUser"]),
        datasetChanges() {
            const changes = {};
            for (var prop in this.dataset) {
                if (this.dataset[prop] !== this.modifiedDataset[prop]) {
                    changes[prop] = this.modifiedDataset[prop];
                }
            }
            return changes;
        },
        hasChanges() {
            for (var _ in this.datasetChanges) {
                return true;
            }
            return false;
        },
    },
    async created() {
        this.services = new Services({ root: this.root });
        const datasetResponse = await this.services.getDataset(this.dataset_id);
        this.populateDatasetDetailsTable(datasetResponse);
    },
    methods: {
        populateDatasetDetailsTable(data) {
            this.dataset = data;
            Object.assign(this.modifiedDataset, this.dataset);
            this.table_items = buildFields(this.fieldTitles, this.dataset);
        },
        detectDatatype() {
            this.services.updateDataset(
                this.dataset_id,
                { file_ext: "auto" },
                (response) => {
                    this.populateDatasetDetailsTable(response);
                    Toast.success("Changes to library dataset saved.");
                },
                (error) => Toast.error(error),
            );
        },
        updateDataset() {
            if (this.hasChanges) {
                this.services.updateDataset(
                    this.dataset_id,
                    this.datasetChanges,
                    (response) => {
                        this.populateDatasetDetailsTable(response);
                        Toast.success("Changes to library dataset saved.");
                    },
                    (error) => Toast.error(error),
                );
            }
            this.isEditMode = false;
        },
        importToHistory() {
            new mod_import_dataset.ImportDatasetModal({
                selected: { dataset_ids: [this.dataset_id] },
            });
        },
        onSelectedDbKey(genome) {
            this.modifiedDataset.genome_build = genome.id;
        },
        onSelectedDatatype(datatype) {
            this.modifiedDataset.file_ext = datatype.id;
        },
    },
};
</script>
