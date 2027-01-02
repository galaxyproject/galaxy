<script setup lang="ts">
import { faBug, faChartBar, faEye, faFileAlt, faInfoCircle, faLaptop, faPen } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BNav, BNavItem } from "bootstrap-vue";
import { computed, ref, watch, watchEffect } from "vue";

import { useConfig } from "@/composables/config";
import { usePersistentToggle } from "@/composables/persistentToggle";
import { usePdfViewer } from "@/composables/usePdfViewer";
import { useDatasetStore } from "@/stores/datasetStore";
import { useDatatypesMapperStore } from "@/stores/datatypesMapperStore";
import { useDatatypeStore } from "@/stores/datatypeStore";
import STATES from "@/utils/datasetStates";
import { withPrefix } from "@/utils/redirect";
import { errorMessageAsString } from "@/utils/simple-error";
import { bytesToString } from "@/utils/utils";

import DatasetError from "../DatasetInformation/DatasetError.vue";
import LoadingSpan from "../LoadingSpan.vue";
import DatasetAsImage from "./DatasetAsImage/DatasetAsImage.vue";
import DatasetDisplay from "./DatasetDisplay.vue";
import DatasetExplore from "./DatasetExplore.vue";
import DatasetState from "./DatasetState.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GLink from "@/components/BaseComponents/GLink.vue";
import Heading from "@/components/Common/Heading.vue";
import DatasetAttributes from "@/components/DatasetInformation/DatasetAttributes.vue";
import DatasetDetails from "@/components/DatasetInformation/DatasetDetails.vue";
import VisualizationsList from "@/components/Visualizations/Index.vue";
import VisualizationDisplay from "@/components/Visualizations/VisualizationDisplay.vue";

const datasetStore = useDatasetStore();
const datatypeStore = useDatatypeStore();
const datatypesMapperStore = useDatatypesMapperStore();
const { config, isConfigLoaded } = useConfig();
const { toggled: headerCollapsed, toggle: toggleHeaderCollapse } = usePersistentToggle("dataset-header-collapsed");

interface Props {
    datasetId: string;
    tab?: "details" | "edit" | "error" | "explore" | "preview" | "raw" | "visualize";
    displayOnly?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    tab: "preview",
    displayOnly: false,
});

const iframeLoading = ref(true);

const dataset = computed(() => datasetStore.getDataset(props.datasetId));
const loadError = computed(() => datasetStore.getDatasetError(props.datasetId));
const downloadUrl = computed(() => withPrefix(`/api/datasets/${props.datasetId}/download`));
const headerState = computed(() => (headerCollapsed.value ? "closed" : "open"));
/** A preview fills the panel and scrolls by itself; the other tabs are documents. */
const fillsPanel = computed(() => props.tab === "preview" || props.tab === "raw");

// Track datatype loading state
const isDatatypeLoading = ref(false);
const datatypesLoadError = ref<string | null>(null);

// Consolidated loading state
const isLoading = computed(() => {
    return datasetStore.isLoadingDataset(props.datasetId) || isDatatypeLoading.value || datatypesMapperStore.loading;
});

const isPurged = computed(() => Boolean(dataset.value?.purged));
const editTabTitle = computed(() =>
    isPurged.value
        ? "This dataset has been purged and cannot be edited"
        : "Edit name, metadata, datatype and permissions",
);

// Match datatype variant
const isAutoDownloadType = computed(
    () => dataset.value && datatypeStore.isDatatypeAutoDownload(dataset.value.file_ext),
);
const isBinaryDataset = computed(() => {
    if (!dataset.value?.file_ext || !datatypesMapperStore.datatypesMapper) {
        return false;
    }
    return datatypesMapperStore.datatypesMapper.isSubTypeOfAny(dataset.value.file_ext, ["galaxy.datatypes.binary"]);
});
const isImageDataset = computed(() => {
    if (!dataset.value?.file_ext || !datatypesMapperStore.datatypesMapper) {
        return false;
    }
    // SVG is not an image subclass, but should use DatasetAsImage for better
    // user experience
    if (dataset.value.file_ext === "svg") {
        return true;
    }
    return datatypesMapperStore.datatypesMapper.isSubTypeOfAny(dataset.value.file_ext, [
        "galaxy.datatypes.images.Image",
    ]);
});
const isPdfDataset = computed(() => {
    return dataset.value?.file_ext === "pdf";
});

// Has a preferred visualization?
const preferredVisualization = computed(
    () => dataset.value && datatypeStore.getPreferredVisualization(dataset.value.file_ext),
);

// A PDF goes to the PDF viewer where the browser can't show it in a frame.
const { pdfViewer, pdfViewerPending } = usePdfViewer(isPdfDataset);
const previewVisualization = computed(() => preferredVisualization.value || pdfViewer.value);

// Match dataset state
const showError = computed(() => dataset.value && STATES.ERROR === dataset.value.state);
const showOk = computed(() => dataset.value && STATES.OK_STATES.includes(dataset.value.state));
const showExplore = computed(() => showOk.value && config.value?.interactivetools_enable);

// Watch for changes to the dataset to fetch datatype info
watch(
    () => dataset.value?.file_ext,
    async () => {
        if (dataset.value && dataset.value.file_ext) {
            isDatatypeLoading.value = true;
            try {
                await Promise.all([
                    datatypeStore.fetchDatatypeDetails(dataset.value.file_ext),
                    datatypesMapperStore.createMapper(),
                ]);
                datatypesLoadError.value = null;
            } catch (error) {
                datatypesLoadError.value = errorMessageAsString(error);
            } finally {
                isDatatypeLoading.value = false;
            }
        }
    },
    { immediate: true },
);

// History updates replace the stored dataset with a summary, and the store then fetches its details again.
// Show the loading message only for the first load, so the open tab, e.g. a form and its save message, stays.
// Runs after the datatype watcher, and reads the dataset (which starts its fetch) before the loading state.
const loadedDatasetId = ref<string | null>(null);
watchEffect(() => {
    if (dataset.value && !isLoading.value) {
        loadedDatasetId.value = props.datasetId;
    }
});
const isFirstLoad = computed(() => isLoading.value && loadedDatasetId.value !== props.datasetId);
</script>

<template>
    <div v-if="loadError" class="alert alert-danger m-4">
        <h4 class="alert-heading">Dataset Not Available</h4>
        <p>
            {{
                loadError.message ||
                "This dataset could not be loaded. It may not exist or you may not have permission to access it."
            }}
        </p>
    </div>
    <LoadingSpan v-else-if="!dataset || isFirstLoad" message="Loading dataset details" />
    <div v-else class="dataset-view d-flex flex-column" :class="{ 'dataset-view-document': !fillsPanel }">
        <header v-if="!displayOnly" :key="`dataset-header-${dataset.id}`" class="dataset-header flex-shrink-0">
            <div class="d-flex">
                <Heading
                    h1
                    separator
                    inline
                    size="lg"
                    class="flex-grow-1"
                    :collapse="headerState"
                    @click="toggleHeaderCollapse">
                    <div class="dataset-header-content">
                        <div class="dataset-title-row">
                            <span class="dataset-hid">{{ dataset?.hid }}:</span>
                            <span class="dataset-name font-weight-bold">{{ dataset?.name }}</span>
                        </div>
                        <span class="dataset-state-header">
                            <DatasetState :dataset-id="datasetId" />
                        </span>
                    </div>
                </Heading>
            </div>
            <transition v-if="dataset" name="header">
                <div v-show="headerState === 'open'" class="header-details">
                    <div v-if="dataset.misc_blurb" class="blurb">
                        <span class="value">{{ dataset.misc_blurb }}</span>
                    </div>
                    <span v-if="dataset.file_ext" class="datatype">
                        <span v-localize class="prompt">format</span>
                        <span class="value font-weight-bold">{{ dataset.file_ext }}</span>
                    </span>
                    <span v-if="dataset.genome_build" class="dbkey">
                        <span v-localize class="prompt">database</span>
                        <span v-if="isPurged" class="value font-weight-bold" data-label="Database/Build">
                            {{ dataset.genome_build }}
                        </span>
                        <GLink v-else class="value" data-label="Database/Build" :to="`/datasets/${datasetId}/edit`">
                            {{ dataset.genome_build }}
                        </GLink>
                    </span>
                    <span v-if="dataset.file_size" class="filesize">
                        <span v-localize class="prompt">size</span>
                        <span class="value font-weight-bold">{{ bytesToString(dataset.file_size) }}</span>
                    </span>
                </div>
            </transition>
        </header>
        <BNav v-if="!displayOnly" pills class="dataset-tabs my-2 p-2 bg-light border-bottom">
            <BNavItem
                v-if="showOk"
                title="View a preview of the dataset contents"
                :active="tab === 'preview'"
                :to="`/datasets/${datasetId}/preview`">
                <FontAwesomeIcon :icon="faEye" class="mr-1" /> Preview
            </BNavItem>
            <BNavItem
                v-if="showOk && preferredVisualization"
                title="View raw dataset contents"
                :active="tab === 'raw'"
                :to="`/datasets/${datasetId}/raw`">
                <FontAwesomeIcon :icon="faFileAlt" class="mr-1" /> Raw
            </BNavItem>
            <BNavItem
                v-if="showOk"
                title="Explore available visualizations for this dataset"
                :active="tab === 'visualize'"
                :to="`/datasets/${datasetId}/visualize`">
                <FontAwesomeIcon :icon="faChartBar" class="mr-1" /> Visualize
            </BNavItem>
            <BNavItem
                v-if="showExplore"
                title="Launch interactive tools that accept this dataset"
                :active="tab === 'explore'"
                :to="`/datasets/${datasetId}/explore`">
                <FontAwesomeIcon :icon="faLaptop" class="mr-1" /> Explore
            </BNavItem>
            <BNavItem
                title="View detailed information about this dataset"
                :active="tab === 'details'"
                :to="`/datasets/${datasetId}/details`">
                <FontAwesomeIcon :icon="faInfoCircle" class="mr-1" /> Details
            </BNavItem>
            <BNavItem
                class="dataset-edit-tab"
                :title="editTabTitle"
                :disabled="isPurged"
                :active="tab === 'edit'"
                :to="`/datasets/${datasetId}/edit`">
                <FontAwesomeIcon :icon="faPen" class="mr-1" /> Edit
            </BNavItem>
            <BNavItem
                v-if="showError"
                class="dataset-error-tab"
                title="View error information for this dataset"
                :active="tab === 'error'"
                :to="`/datasets/${datasetId}/error`">
                <FontAwesomeIcon :icon="faBug" class="mr-1" /> Error
            </BNavItem>
        </BNav>
        <!-- Without the datatypes mapper, binary and image datasets fall back to the text preview. -->
        <GAlert v-if="datatypesLoadError" variant="warning" class="datatypes-load-error m-2" show>
            Unable to load datatypes: {{ datatypesLoadError }}
        </GAlert>
        <div v-if="tab === 'preview'" class="tab-content-panel">
            <LoadingSpan v-if="pdfViewerPending" message="Loading dataset content" />
            <VisualizationDisplay
                v-else-if="previewVisualization"
                :dataset-id="datasetId"
                :visualization="previewVisualization"
                @load="iframeLoading = false" />
            <div v-else-if="isAutoDownloadType && !isPdfDataset" class="auto-download-message p-4">
                <div class="alert alert-info">
                    <h4>Download Required</h4>
                    <p>This file type ({{ dataset.file_ext }}) will download automatically when accessed directly.</p>
                    <p>
                        File size: <strong>{{ bytesToString(dataset.file_size || 0) }}</strong>
                    </p>
                    <a :href="downloadUrl" class="btn btn-primary mt-2" download>
                        <FontAwesomeIcon :icon="faFileAlt" class="mr-1" /> Download File
                    </a>
                </div>
            </div>
            <DatasetAsImage
                v-else-if="isImageDataset && !isPdfDataset"
                :history-dataset-id="datasetId"
                :allow-size-toggle="true"
                class="p-3" />
            <DatasetDisplay v-else :dataset-id="datasetId" :is-binary="isBinaryDataset" @load="iframeLoading = false" />
        </div>
        <div v-else-if="tab === 'raw'" class="tab-content-panel">
            <div v-if="isAutoDownloadType && !isPdfDataset" class="auto-download-message p-4">
                <div class="alert alert-info">
                    <h4>Download Required</h4>
                    <p>This file type ({{ dataset.file_ext }}) will download automatically when accessed directly.</p>
                    <p>
                        File size: <strong>{{ bytesToString(dataset.file_size || 0) }}</strong>
                    </p>
                    <a :href="downloadUrl" class="btn btn-primary mt-2" download>
                        <FontAwesomeIcon :icon="faFileAlt" class="mr-1" /> Download File
                    </a>
                </div>
            </div>
            <DatasetDisplay v-else :dataset-id="datasetId" :is-binary="isBinaryDataset" @load="iframeLoading = false" />
        </div>
        <div v-else-if="tab === 'visualize'" class="tab-content-panel p-1">
            <VisualizationsList :dataset-id="datasetId" />
        </div>
        <div v-else-if="tab === 'explore'" class="tab-content-panel">
            <!-- Keyed so the search text and expanded group do not carry over to another dataset. -->
            <DatasetExplore
                v-if="showExplore"
                :key="datasetId"
                :dataset-id="datasetId"
                :dataset-extension="dataset.file_ext" />
            <!-- Direct links reach this tab without the nav item; wait for config so enabled servers never flash it. -->
            <GAlert v-else-if="isConfigLoaded" v-localize variant="info" class="m-2" show>
                Interactive tools are not available for this dataset.
            </GAlert>
        </div>
        <div v-else-if="tab === 'edit'" class="tab-content-panel mt-2">
            <DatasetAttributes :dataset-id="datasetId" />
        </div>
        <div v-else-if="tab === 'details'" class="tab-content-panel mt-2">
            <DatasetDetails :dataset-id="datasetId" />
        </div>
        <div v-else-if="tab === 'error'" class="tab-content-panel mt-2">
            <DatasetError :dataset-id="datasetId" />
        </div>
    </div>
</template>

<style lang="scss" scoped>
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

// On a phone the header and tabs take half the screen.
@include compact-viewport {
    .dataset-tabs {
        flex-wrap: nowrap;
        overflow-x: auto;
        scrollbar-width: none;
        white-space: nowrap;
    }

    // Tabs that are a document scroll with the page, header included.
    .dataset-view-document {
        height: auto !important;

        .tab-content-panel {
            height: auto;
            overflow: visible;
        }
    }

    // A preview scrolls by itself and needs the room: the details are a tab away.
    .dataset-view:not(.dataset-view-document) .header-details {
        display: none;
    }
}

.header-details {
    padding-left: 1rem;
    max-height: 500px;
    opacity: 1;
    transition: all 0.25s ease;
    overflow: hidden;

    .datatype,
    .dbkey,
    .filesize {
        margin-right: 1rem;
    }

    .prompt {
        color: $text-muted;
        margin-right: 0.25rem;
    }

    .blurb {
        margin-bottom: 0.25rem;
    }
}

.header-enter-from,
.header-leave-to {
    max-height: 0;
    margin-top: 0;
    padding-top: 0;
    padding-bottom: 0;
    opacity: 0;
}

.dataset-header-content {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.5rem;
}

.dataset-title-row {
    display: flex;
    align-items: baseline;
    min-width: 0;
    flex: 1 1 auto;
}

.dataset-hid {
    white-space: nowrap;
    margin-right: 0.25rem;
}

.dataset-name {
    word-break: break-word;
    min-width: 0;
}

.dataset-state-header {
    font-size: $h5-font-size;
    flex: 0 0 auto;
    white-space: nowrap;
}

.tab-content-panel {
    display: flex;
    flex-direction: column;
    overflow: auto;
    height: 100%;
}

.auto-download-message {
    display: flex;
    align-items: flex-start;
    justify-content: center;
    height: 100%;

    .alert {
        max-width: 600px;
        width: 100%;
    }
}
</style>
