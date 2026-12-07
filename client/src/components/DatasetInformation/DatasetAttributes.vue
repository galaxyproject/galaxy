<script setup lang="ts">
import { faBars, faCog, faDatabase, faExchangeAlt, faRedo, faSave, faUser } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import type { AxiosError } from "axios";
import { computed, onMounted, ref } from "vue";

import { fetchDatasetAttributes } from "@/api/datasets";
import { setAttributes } from "@/components/DatasetInformation/services";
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

const uploading = computed(() => Boolean(datasetAttributes.value["uploading"]));
const inUse = computed(() => Boolean(datasetAttributes.value["in_use"]));
const metadataDisabled = computed(() => Boolean(datasetAttributes.value["metadata_disable"]));
const showAutodetect = computed(() => !metadataDisabled.value || inUse.value);
const attributesInUseMessage = computed(() =>
    uploading.value ? localize(UPLOADING_MESSAGE) : localize(IN_USE_METADATA_MESSAGE),
);
const uploadingTitle = computed(() => (uploading.value ? localize(UPLOADING_MESSAGE) : undefined));
const inUseTitle = computed(() => (inUse.value ? localize(IN_USE_MESSAGE) : undefined));
const showDatatypesTab = computed(
    () =>
        (!datasetAttributes.value["conversion_disable"] || !datasetAttributes.value["datatype_disable"]) &&
        showAutodetect.value,
);
// With no datatype change offered, a dataset that is ready can still be converted, so nothing here waits for the job.
const showDatatypesInUseMessage = computed(
    () => inUse.value && (metadataDisabled.value || !datasetAttributes.value["datatype_disable"]),
);
const datatypesInUseMessage = computed(() =>
    metadataDisabled.value || datasetAttributes.value["conversion_disable"]
        ? localize(IN_USE_MESSAGE)
        : localize(IN_USE_DATATYPE_MESSAGE),
);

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

async function submit(key: string, operation: string) {
    try {
        const response = await setAttributes(props.datasetId, formData.value[key], operation);

        messageText.value = response.message;
        messageVariant.value = response.status;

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

                    <GAlert v-if="showDatatypesInUseMessage" class="dataset-attributes-in-use" variant="info" show>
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
