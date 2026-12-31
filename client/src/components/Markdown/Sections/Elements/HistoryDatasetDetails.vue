<script setup lang="ts">
import { computed } from "vue";

import { useDatasetStore } from "@/stores/datasetStore";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

type AttributeType = "name" | "misc_blurb" | "peek" | "extension";

const ATTRIBUTES: Record<string, AttributeType> = {
    history_dataset_name: "name",
    history_dataset_info: "misc_blurb",
    history_dataset_peek: "peek",
    history_dataset_type: "extension",
};

interface Dataset {
    name?: string;
    misc_blurb?: string;
    peek?: string;
    extension?: string;
}

const { getDatasetError, getDataset, isLoadingDataset } = useDatasetStore();

const props = defineProps<{
    datasetId: string;
    name: string;
}>();

const attributeValue = computed(() => {
    if (dataset.value) {
        const attributeName = ATTRIBUTES[props.name] || "";
        if (attributeName) {
            return dataset.value[attributeName] || `Dataset attribute '${attributeName}' unavailable.`;
        }
    }
    return "";
});

const dataset = computed(() => getDataset(props.datasetId) as Dataset);
const error = computed(() => getDatasetError(props.datasetId));
// A cached history summary lacks detail attributes (e.g. peek) until the details fetch succeeds.
const loading = computed(() => isLoadingDataset(props.datasetId) && !dataset.value?.[ATTRIBUTES[props.name]!]);
const getClass = computed(() => `dataset-${ATTRIBUTES[props.name || ""]}`);
</script>

<template>
    <GAlert v-if="error" show variant="warning">{{ error }}</GAlert>
    <LoadingSpan v-else-if="loading" message="Loading Dataset" />
    <pre
        v-else-if="props.name === 'history_dataset_peek'"
        v-sanitize-html:peek="attributeValue"
        :class="getClass"
        class="m-0" />
    <pre v-else :class="getClass" class="m-0">{{ attributeValue }}</pre>
</template>
