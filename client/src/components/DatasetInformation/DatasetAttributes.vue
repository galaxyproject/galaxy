<script setup lang="ts">
import { faBars, faCog, faDatabase, faExchangeAlt, faRedo, faSave, faUser } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import type { AxiosError } from "axios";
import { computed, onMounted, ref, watch } from "vue";

import { fetchDatasetAttributes, NON_TERMINAL_DATASET_STATES } from "@/api/datasets";
import { setAttributes } from "@/components/DatasetInformation/services";
import { useDatasetStore } from "@/stores/datasetStore";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import Heading from "../Common/Heading.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GTab from "@/components/BaseComponents/GTab.vue";
import GTabs from "@/components/BaseComponents/GTabs.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface Props {
    datasetId: string;
}

const props = defineProps<Props>();

const datasetStore = useDatasetStore();
const historyStore = useHistoryStore();

const loading = ref(false);
const loadingFailed = ref(false);
const messageText = ref<string>();
const messageVariant = ref("danger");
const formData = ref<Record<string, any>>({});
const datasetAttributes = ref<Record<string, any>>({});

const UPLOADING_MESSAGE =
    "This dataset is still being uploaded. Its attributes and datatype can be edited once the upload finishes.";

const IN_USE_MESSAGE =
    "This dataset is used by a job that has not finished yet. These options will be available once the job finishes.";

const IN_USE_DATATYPE_MESSAGE =
    "This dataset is used by a job that has not finished yet. Its datatype can be changed once the job finishes; you can already convert it to a new dataset.";

const IN_USE_METADATA_MESSAGE =
    "This dataset is used by a job that has not finished yet. You can change its name, info and annotation now; its metadata can be edited once the job finishes.";

const IN_USE_INFO_MESSAGE =
    "This dataset's job has not finished yet. You can change its name and annotation now; its info and metadata can be edited once the job finishes.";

const uploading = computed(() => Boolean(datasetAttributes.value["uploading"]));
const inUse = computed(() => Boolean(datasetAttributes.value["in_use"]));
// The server makes info read-only while the dataset's own job may still set it.
const infoLocked = computed(() =>
    Boolean(
        datasetAttributes.value["attribute_inputs"]?.find((input: { name: string }) => input.name === "info")?.readonly,
    ),
);
const metadataDisabled = computed(() => Boolean(datasetAttributes.value["metadata_disable"]));
const showAutodetect = computed(() => !metadataDisabled.value || inUse.value);
const attributesInUseMessage = computed(() => {
    if (uploading.value) {
        return localize(UPLOADING_MESSAGE);
    }
    return infoLocked.value ? localize(IN_USE_INFO_MESSAGE) : localize(IN_USE_METADATA_MESSAGE);
});
// Buttons only show these titles while they are disabled.
const uploadingTitle = localize(UPLOADING_MESSAGE);
const inUseTitle = localize(IN_USE_MESSAGE);
const showDatatypesTab = computed(
    () =>
        (!datasetAttributes.value["conversion_disable"] || !datasetAttributes.value["datatype_disable"]) &&
        showAutodetect.value,
);
const datatypesInUseMessage = computed(() => {
    // With no datatype change offered, a dataset that is ready can still be converted,
    // so nothing in this tab waits for the job.
    if (!inUse.value || (!metadataDisabled.value && datasetAttributes.value["datatype_disable"])) {
        return undefined;
    }
    return metadataDisabled.value || datasetAttributes.value["conversion_disable"]
        ? localize(IN_USE_MESSAGE)
        : localize(IN_USE_DATATYPE_MESSAGE);
});

function onAttribute(data: object) {
    formData.value["attribute"] = data;
}

function onConversion(data: object) {
    formData.value["conversion"] = data;
}

function onDatatype(data: object) {
    formData.value["datatype"] = data;
}

function onPermission(data: object) {
    formData.value["permission"] = data;
}

function onError(message: string) {
    messageText.value = message;
    messageVariant.value = "danger";
}

/** Take saved attribute values as the loaded ones, so a later reload doesn't count them as unsaved changes. */
function markAttributesSaved(values: Record<string, unknown>) {
    for (const input of datasetAttributes.value["attribute_inputs"] ?? []) {
        if (input.name in values) {
            input.value = values[input.name];
        }
    }
}

async function submit(key: string, operation: string) {
    try {
        const values = formData.value[key];
        const response = await setAttributes(props.datasetId, values, operation);

        messageText.value = response.message;
        messageVariant.value = response.status;
        if (operation === "attributes") {
            markAttributesSaved(values);
        }

        historyStore.loadCurrentHistory();
    } catch (e) {
        onError(errorMessageAsString(e, "Unable to save dataset attributes."));
    }
}

async function fetchForms() {
    try {
        datasetAttributes.value = await fetchDatasetAttributes(props.datasetId);
        return true;
    } catch (e) {
        const error = e as AxiosError<{ err_msg?: string }>;

        onError(error.response?.data?.err_msg || "Unable to fetch available dataset attributes.");
        return false;
    }
}

async function loadDatasetAttributes() {
    loading.value = true;
    loadingFailed.value = !(await fetchForms());
    loading.value = false;
}

// Forms keep their own copy of the inputs, so they are rebuilt to show inputs added by a reload.
const formsKey = ref(0);

/** Fetch the forms again, keeping the attributes the user changed but hasn't saved. */
async function reloadKeepingAttributeEdits() {
    // The form reports all its values; the ones still as loaded take the new values, e.g. info with the job's output.
    const values: Record<string, unknown> = { ...formData.value["attribute"] };
    const loadedInputs: { name: string; value?: unknown }[] = datasetAttributes.value["attribute_inputs"] ?? [];
    const edits = new Map(
        loadedInputs
            .filter((input) => input.name in values && (values[input.name] ?? "") !== (input.value ?? ""))
            .map((input) => [input.name, values[input.name]]),
    );
    if (await fetchForms()) {
        for (const input of datasetAttributes.value["attribute_inputs"] ?? []) {
            if (edits.has(input.name)) {
                input.value = edits.get(input.name);
            }
        }
        formsKey.value++;
    }
}

/** Whether the job writing a dataset in this state is done; a paused job still runs once resumed. */
function isWritingJobFinished(datasetState?: string) {
    return (
        datasetState !== undefined && datasetState !== "paused" && !NON_TERMINAL_DATASET_STATES.includes(datasetState)
    );
}

/** Whether a job reading the dataset is done, given its output's state; a paused job reads it only once resumed. */
function isReadingJobFinished(outputState?: string) {
    return outputState !== undefined && !NON_TERMINAL_DATASET_STATES.includes(outputState);
}

// The history keeps the dataset's state up to date; once its job finishes, the options waiting for it are offered.
const datasetState = computed(() => datasetStore.storedDatasets[props.datasetId]?.state);

watch(datasetState, (state, previousState) => {
    if (inUse.value && previousState && isWritingJobFinished(state)) {
        reloadKeepingAttributeEdits();
    }
});

// Jobs reading the dataset are followed through one of their outputs, as the history only updates datasets.
// The server lists only jobs in the dataset's history; for jobs in other histories the form waits for a page reload.
const jobsReadingDatasetFinished = computed(() => {
    const outputIds: string[] = datasetAttributes.value["job_output_ids"] ?? [];
    return (
        outputIds.length > 0 && outputIds.every((id) => isReadingJobFinished(datasetStore.storedDatasets[id]?.state))
    );
});

watch(jobsReadingDatasetFinished, (finished) => {
    if (finished) {
        reloadKeepingAttributeEdits();
    }
});

onMounted(async () => {
    await loadDatasetAttributes();
});
</script>

<template>
    <div class="dataset-attributes" aria-labelledby="dataset-attributes-heading">
        <Heading id="dataset-attributes-heading" h1 separator inline size="md">
            {{ localize("Edit Dataset Attributes") }}
        </Heading>

        <GAlert v-if="messageText" class="dataset-attributes-alert" :variant="messageVariant" show>
            {{ localize(messageText) }}
        </GAlert>

        <GAlert v-if="loading" variant="info" show>
            <LoadingSpan message="Loading dataset attributes..." />
        </GAlert>
        <div v-else-if="!loadingFailed" class="mt-3">
            <GTabs>
                <GTab v-if="!datasetAttributes['attribute_disable']">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faBars" class="mr-1" />
                        {{ localize("Attributes") }}
                    </template>

                    <GAlert v-if="inUse" class="dataset-attributes-in-use" variant="info" show>
                        {{ attributesInUseMessage }}
                    </GAlert>

                    <FormDisplay
                        v-if="datasetAttributes['attribute_inputs']"
                        :key="formsKey"
                        :inputs="datasetAttributes['attribute_inputs']"
                        @onChange="onAttribute" />

                    <div class="mt-2">
                        <GButton
                            id="dataset-attributes-default-save"
                            color="blue"
                            class="mr-1"
                            :disabled="uploading"
                            :disabled-title="uploadingTitle"
                            @click="submit('attribute', 'attributes')">
                            <FontAwesomeIcon :icon="faSave" class="mr-1" />
                            {{ localize("Save") }}
                        </GButton>

                        <GButton
                            v-if="showAutodetect"
                            id="dataset-attributes-autodetect-metadata"
                            :disabled="inUse"
                            :disabled-title="inUseTitle"
                            @click="submit('attribute', 'autodetect')">
                            <FontAwesomeIcon :icon="faRedo" class="mr-1" />
                            {{ localize("Auto-detect") }}
                        </GButton>
                    </div>
                </GTab>

                <GTab v-if="showDatatypesTab" title-link-class="dataset-edit-datatype-tab">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faDatabase" class="mr-1" />
                        {{ localize("Datatypes") }}
                    </template>

                    <GAlert v-if="datatypesInUseMessage" class="dataset-attributes-in-use" variant="info" show>
                        {{ datatypesInUseMessage }}
                    </GAlert>

                    <div v-if="!datasetAttributes['datatype_disable']" class="ui-portlet-section">
                        <div class="portlet-header">
                            <div class="portlet-title">
                                <FontAwesomeIcon :icon="faDatabase" class="portlet-title-icon fa-fw mr-1" />

                                <span class="portlet-title-text">
                                    <b itemprop="name">
                                        {{ localize("Assign Datatype") }}
                                    </b>
                                </span>
                            </div>
                        </div>
                        <div class="portlet-content">
                            <FormDisplay
                                v-if="datasetAttributes['datatype_inputs']"
                                :key="formsKey"
                                :inputs="datasetAttributes['datatype_inputs']"
                                @onChange="onDatatype" />

                            <div class="mt-2">
                                <GButton
                                    color="blue"
                                    class="mr-1"
                                    :disabled="inUse"
                                    :disabled-title="inUseTitle"
                                    @click="submit('datatype', 'datatype')">
                                    <FontAwesomeIcon :icon="faSave" class="mr-1" />
                                    {{ localize("Save") }}
                                </GButton>

                                <GButton
                                    id="dataset-attributes-autodetect-datatype"
                                    :disabled="inUse"
                                    :disabled-title="inUseTitle"
                                    @click="submit('datatype', 'datatype_detect')">
                                    <FontAwesomeIcon :icon="faRedo" class="mr-1" />
                                    {{ localize("Auto-detect") }}
                                </GButton>
                            </div>
                        </div>
                    </div>

                    <div v-if="!datasetAttributes['conversion_disable']" class="ui-portlet-section">
                        <div class="portlet-header">
                            <div class="portlet-title">
                                <FontAwesomeIcon :icon="faCog" class="portlet-title-icon fa-fw mr-1" />

                                <span class="portlet-title-text">
                                    <b itemprop="name">
                                        {{ localize("Convert to Datatype") }}
                                    </b>
                                </span>
                            </div>
                        </div>
                        <div class="portlet-content">
                            <FormDisplay
                                v-if="datasetAttributes['conversion_inputs']"
                                :key="formsKey"
                                :inputs="datasetAttributes['conversion_inputs']"
                                @onChange="onConversion" />

                            <div class="mt-2">
                                <GButton
                                    color="blue"
                                    :disabled="metadataDisabled"
                                    :disabled-title="inUseTitle"
                                    @click="submit('conversion', 'conversion')">
                                    <FontAwesomeIcon :icon="faExchangeAlt" class="mr-1" />
                                    {{ localize("Create Dataset") }}
                                </GButton>
                            </div>
                        </div>
                    </div>
                </GTab>

                <GTab v-if="!datasetAttributes['permission_disable']" title-link-class="dataset-edit-permissions-tab">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faUser" class="mr-1" />
                        {{ localize("Permissions") }}
                    </template>

                    <FormDisplay
                        v-if="datasetAttributes['permission_inputs']"
                        :inputs="datasetAttributes['permission_inputs']"
                        @onChange="onPermission" />

                    <div class="mt-2">
                        <GButton color="blue" @click="submit('permission', 'permission')">
                            <FontAwesomeIcon :icon="faSave" class="mr-1" />
                            {{ localize("Save") }}
                        </GButton>
                    </div>
                </GTab>
            </GTabs>
        </div>
    </div>
</template>

<style>
.dataset-attributes {
    height: 100%;
    overflow-x: hidden;
    overflow-y: auto;
}
</style>
