<script setup lang="ts">
import { faBars, faCog, faDatabase, faSave, faTable } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import axios from "axios";
import { storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";

import { GalaxyApi } from "@/api";
import { updateContentFields } from "@/components/History/model/queries";
import { refreshHistoryItem } from "@/components/History/model/refreshItem";
import { DatatypesProvider, DbKeyProvider, SuitableConvertersProvider } from "@/components/providers";
import { useConfig } from "@/composables/config";
import { useDetailedCollection } from "@/composables/datasetCollections";
import { useCollectionAttributesStore } from "@/stores/collectionAttributesStore";
import { useHistoryStore } from "@/stores/historyStore";
import localize from "@/utils/localization";
import { prependPath } from "@/utils/redirect";
import { errorMessageAsString } from "@/utils/simple-error";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GTab from "@/components/BaseComponents/GTab.vue";
import GTabs from "@/components/BaseComponents/GTabs.vue";
import ChangeDatatypeTab from "@/components/Collections/common/ChangeDatatypeTab.vue";
import DatabaseEditTab from "@/components/Collections/common/DatabaseEditTab.vue";
import SuitableConvertersTab from "@/components/Collections/common/SuitableConvertersTab.vue";
import Heading from "@/components/Common/Heading.vue";
import FormDisplay from "@/components/Form/FormDisplay.vue";
import VisibilityInput from "@/components/History/Content/VisibilityInput.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface Props {
    collectionId: string;
}

const props = defineProps<Props>();

const { config, isConfigLoaded } = useConfig();
const collectionAttributesStore = useCollectionAttributesStore();

const historyStore = useHistoryStore();
const { currentHistoryId } = storeToRefs(historyStore);

const { collection, collectionLoadError, collectionStore } = useDetailedCollection(props);

/** Unlike `collection`, stays set while a history update has the details loading again. */
const collectionSummary = computed(() => collectionStore.getCollection(props.collectionId));

/** Set only while the user has an unsaved choice. */
const visible = ref<boolean>();
const jobError = ref(null);
const errorMessage = ref("");
const infoMessage = ref("");
const successMessage = ref("");
const attributesInputs = ref<{ name: string; label: string; type: string; value: any }[]>([]);

/** Used to track if there has been a change in the collection, and rerenders `FormDisplay` */
const collectionChangeKey = ref(0);

const attributesData = computed(() => {
    return collectionAttributesStore.getAttributes(props.collectionId);
});

const attributesLoadError = computed(() => {
    const itemLoadError = collectionAttributesStore.getItemLoadError(props.collectionId);
    if (itemLoadError) {
        return errorMessageAsString(itemLoadError);
    }
    return undefined;
});

watch([attributesLoadError, collectionLoadError], () => {
    if (attributesLoadError.value) {
        errorMessage.value = attributesLoadError.value;
    } else if (collectionLoadError.value) {
        errorMessage.value = collectionLoadError.value;
    }
});
const databaseKeyFromElements = computed(() => {
    return attributesData.value?.dbkey;
});
const datatypeFromElements = computed(() => {
    return attributesData.value?.extension;
});

watch(
    () => collection.value,
    (newVal) => {
        if (newVal) {
            collectionChangeKey.value++;
            attributesInputs.value = [
                {
                    name: "name",
                    label: "Name",
                    type: "text",
                    value: newVal.name,
                },
            ];
        }
    },
    { immediate: true },
);

function updateInfoMessage(strMessage: string) {
    infoMessage.value = strMessage;
    successMessage.value = "";
}

// TODO: Replace with actual datatype type
async function clickedSave(attribute: string, newValue: any) {
    if (attribute !== "dbkey") {
        // TODO: extend this to other attributes that could be changed
        console.error(`Changing ${attribute} not implemented`);
        return;
    }

    const dbKey = newValue.id as string;

    const { error } = await GalaxyApi().POST("/api/dataset_collections/{hdca_id}/copy", {
        params: { path: { hdca_id: props.collectionId } },
        body: { dbkey: dbKey },
    });
    if (error) {
        errorMessage.value = errorMessageAsString(error, `Changing ${attribute} failed.`);
    }
}

// TODO: Replace with actual datatype type
async function clickedConvert(selectedConverter: any) {
    const url = prependPath(`/api/tools/${selectedConverter.tool_id}/convert`);
    const data = {
        src: "hdca",
        id: props.collectionId,
        source_type: selectedConverter.original_type,
        target_type: selectedConverter.target_type,
    };

    try {
        await axios.post(url, data).catch(handleError);
        successMessage.value = "Conversion started successfully.";
    } catch (err) {
        errorMessage.value = errorMessageAsString(err, "Conversion failed.");
    }
}

// TODO: Replace with actual datatype type
async function clickedDatatypeChange(selectedDatatype: any) {
    if (!currentHistoryId.value) {
        errorMessage.value = "No current history selected.";
        return;
    }

    const { error } = await GalaxyApi().PUT("/api/histories/{history_id}/contents/bulk", {
        params: { path: { history_id: currentHistoryId.value } },
        body: {
            items: [
                {
                    history_content_type: "dataset_collection",
                    id: props.collectionId,
                },
            ],
            operation: "change_datatype",
            params: {
                type: "change_datatype",
                datatype: selectedDatatype.id,
            },
        },
    });

    if (error) {
        errorMessage.value = errorMessageAsString(error, "Datatype change failed.");
        return;
    }
    successMessage.value = "Datatype changed successfully.";
}

function handleError(err: any) {
    errorMessage.value = errorMessageAsString(err, "Datatype conversion failed.");

    if (err?.data?.stderr) {
        jobError.value = err.data;
    }
}

function onAttribute(data: Record<string, any>) {
    for (const key in data) {
        const index = attributesInputs.value?.findIndex((input) => input.name === key);
        if (index !== -1 && attributesInputs.value[index]) {
            attributesInputs.value[index]!.value = data[key];
        }
    }
}

async function saveAttrs() {
    const item = collectionSummary.value;
    if (item && attributesInputs.value) {
        const updatedAttrs = attributesInputs.value.reduce(
            (acc, input) => {
                acc[input.name] = input.value;
                return acc;
            },
            {} as Record<string, any>,
        );
        try {
            const changes = { visible: visible.value };
            await updateContentFields(item, { ...updatedAttrs, ...changes });

            successMessage.value = "Collection updated successfully.";
            refreshHistoryItem(item, changes);
            // The switch may have been used again while saving
            if (visible.value === changes.visible) {
                visible.value = undefined;
            }
        } catch (err) {
            errorMessage.value = errorMessageAsString(err, "Unable to update the collection.");
        }
    }
}
</script>

<template>
    <div aria-labelledby="collection-edit-view-heading">
        <Heading id="collection-edit-view-heading" h1 separator inline size="lg">
            {{ localize("Edit Collection") }}
        </Heading>

        <GAlert v-if="infoMessage" show variant="info" dismissible>
            {{ localize(infoMessage) }}
        </GAlert>

        <GAlert v-if="errorMessage" show variant="danger">
            {{ localize(errorMessage) }}
        </GAlert>

        <GAlert v-if="successMessage" show variant="success" dismissible>
            {{ localize(successMessage) }}
        </GAlert>
        <GTabs v-if="!errorMessage" class="mt-3">
            <GTab title-link-class="collection-edit-attributes-nav" @click="updateInfoMessage('')">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faBars" class="mr-1" />
                    {{ localize("General") }}
                </template>

                <FormDisplay
                    v-if="attributesInputs.length > 0"
                    :key="collectionChangeKey"
                    :inputs="attributesInputs"
                    @onChange="onAttribute" />

                <VisibilityInput v-if="collectionSummary" v-model="visible" :item="collectionSummary" />

                <div class="mt-2">
                    <GButton id="dataset-attributes-default-save" color="blue" @click="saveAttrs">
                        <FontAwesomeIcon :icon="faSave" class="mr-1" />
                        {{ localize("Save") }}
                    </GButton>
                </div>
            </GTab>
            <GTab
                title-link-class="collection-edit-change-genome-nav"
                @click="
                    updateInfoMessage(
                        'This will create a new collection in your History. Your quota will not increase.',
                    )
                ">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faTable" class="mr-1" />
                    {{ localize("Database/Build") }}
                </template>

                <DbKeyProvider v-slot="{ item, loading }">
                    <div v-if="loading">
                        <LoadingSpan message="Loading Database/Builds" />
                    </div>
                    <div v-else>
                        <DatabaseEditTab
                            v-if="item && databaseKeyFromElements"
                            :database-key-from-elements="databaseKeyFromElements"
                            :genomes="item"
                            @clicked-save="clickedSave" />
                    </div>
                </DbKeyProvider>
            </GTab>

            <SuitableConvertersProvider :id="collectionId" v-slot="{ item }">
                <GTab
                    v-if="item && item.length"
                    title-link-class="collection-edit-convert-datatype-nav"
                    @click="updateInfoMessage('This will create a new collection in your History.')">
                    <template v-slot:title>
                        <FontAwesomeIcon :icon="faCog" class="mr-1" />
                        {{ localize("Convert") }}
                    </template>

                    <SuitableConvertersTab :suitable-converters="item" @clicked-convert="clickedConvert" />
                </GTab>
            </SuitableConvertersProvider>

            <GTab
                v-if="isConfigLoaded && config.enable_celery_tasks"
                title-link-class="collection-edit-change-datatype-nav"
                @click="
                    updateInfoMessage(
                        'This operation might take a short while, depending on the size of your collection.',
                    )
                ">
                <template v-slot:title>
                    <FontAwesomeIcon :icon="faDatabase" class="mr-1" />
                    {{ localize("Datatypes") }}
                </template>

                <DatatypesProvider v-slot="{ item, loading, error }">
                    <div v-if="loading">
                        <LoadingSpan message="Loading Datatypes" />
                    </div>
                    <GAlert v-else-if="error" show variant="danger">
                        {{ localize("Unable to load datatypes:") }} {{ error }}
                    </GAlert>
                    <div v-else>
                        <ChangeDatatypeTab
                            v-if="item && datatypeFromElements"
                            :datatype-from-elements="datatypeFromElements"
                            :datatypes="item"
                            @clicked-save="clickedDatatypeChange" />
                    </div>
                </DatatypesProvider>
            </GTab>
        </GTabs>
    </div>
</template>
