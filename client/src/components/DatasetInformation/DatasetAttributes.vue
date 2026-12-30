<script setup lang="ts">
import { faBars, faCog, faDatabase, faExchangeAlt, faRedo, faSave, faUser } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import type { AxiosError } from "axios";
import { computed, onMounted, ref } from "vue";

import { fetchDatasetAttributes } from "@/api/datasets";
import { setAttributes } from "@/components/DatasetInformation/services";
import { refreshHistoryItem } from "@/components/History/model/refreshItem";
import { useDatasetStore } from "@/stores/datasetStore";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GTab from "@/components/BaseComponents/GTab.vue";
import GTabs from "@/components/BaseComponents/GTabs.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";
import VisibilityInput from "@/components/History/Content/VisibilityInput.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface Props {
    datasetId: string;
}

const props = defineProps<Props>();

const datasetStore = useDatasetStore();
const historyStore = useHistoryStore();

const dataset = computed(() => datasetStore.getDataset(props.datasetId));

/** Set only while the user has an unsaved choice. */
const visible = ref<boolean>();
const loading = ref(false);
const loadingFailed = ref(false);
const messageText = ref<string>();
const messageVariant = ref("danger");
const formData = ref<Record<string, any>>({});
const datasetAttributes = ref<Record<string, any>>({});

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
    const savesVisibility = operation === "attributes";
    const changes = savesVisibility ? { visible: visible.value } : {};
    try {
        const response = await setAttributes(props.datasetId, { ...formData.value[key], ...changes }, operation);

        messageText.value = response.message;
        messageVariant.value = response.status;

        if (savesVisibility && dataset.value) {
            refreshHistoryItem(dataset.value, changes);
            // The switch may have been used again while saving
            if (visible.value === changes.visible) {
                visible.value = undefined;
            }
        } else {
            historyStore.loadCurrentHistory();
        }
    } catch (e) {
        onError(errorMessageAsString(e, "Unable to save changes to this dataset."));
    }
}

async function fetchForms() {
    try {
        datasetAttributes.value = await fetchDatasetAttributes(props.datasetId);
        return true;
    } catch (e) {
        const error = e as AxiosError<{ err_msg?: string }>;

        onError(error.response?.data?.err_msg || "Unable to load the edit options for this dataset.");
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
    <div class="dataset-attributes p-1">
        <GAlert v-if="messageText" class="dataset-attributes-alert" :variant="messageVariant" show>
            {{ localize(messageText) }}
        </GAlert>

        <GAlert v-if="loading" variant="info" show>
            <LoadingSpan message="Loading edit options..." />
        </GAlert>
        <div v-else-if="!loadingFailed" class="mt-3">
            <GTabs>
                <GTab v-if="!datasetAttributes['attribute_disable']">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faBars" class="mr-1" />
                        {{ localize("General") }}
                    </template>

                    <FormDisplay
                        v-if="datasetAttributes['attribute_inputs']"
                        :inputs="datasetAttributes['attribute_inputs']"
                        @onChange="onAttribute" />

                    <VisibilityInput v-if="dataset" v-model="visible" :item="dataset" />

                    <div class="mt-2">
                        <GButton
                            id="dataset-attributes-default-save"
                            color="blue"
                            class="mr-1"
                            @click="submit('attribute', 'attributes')">
                            <FontAwesomeIcon :icon="faSave" class="mr-1" />
                            {{ localize("Save") }}
                        </GButton>

                        <GButton
                            v-if="!datasetAttributes['metadata_disable']"
                            id="dataset-attributes-autodetect-metadata"
                            @click="submit('attribute', 'autodetect')">
                            <FontAwesomeIcon :icon="faRedo" class="mr-1" />
                            {{ localize("Auto-detect") }}
                        </GButton>
                    </div>
                </GTab>

                <GTab
                    v-if="
                        (!datasetAttributes['conversion_disable'] || !datasetAttributes['datatype_disable']) &&
                        !datasetAttributes['metadata_disable']
                    "
                    title-link-class="dataset-edit-datatype-tab">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faDatabase" class="mr-1" />
                        {{ localize("Datatypes") }}
                    </template>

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
                                    id="dataset-attributes-datatype-save"
                                    color="blue"
                                    class="mr-1"
                                    @click="submit('datatype', 'datatype')">
                                    <FontAwesomeIcon :icon="faSave" class="mr-1" />
                                    {{ localize("Save") }}
                                </GButton>

                                <GButton
                                    id="dataset-attributes-autodetect-datatype"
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
                                    id="dataset-attributes-convert"
                                    color="blue"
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
