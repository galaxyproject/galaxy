<script setup lang="ts">
import { storeToRefs } from "pinia";
import { computed } from "vue";

import type { UserConcreteObjectStoreModel } from "@/api";
import { useStorageLocationConfiguration } from "@/composables/storageLocation";
import { useObjectStoreStore } from "@/stores/objectStoreStore";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import SourceOptionCard from "@/components/ConfigTemplates/SourceOptionCard.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";
import ObjectStoreBadges from "@/components/ObjectStore/ObjectStoreBadges.vue";

interface Props {
    defaultOptionDescription: string;
    defaultOptionTitle: string;
    forWhat: string;
    parentError?: string;
    selectedObjectStoreId?: string | null;
}

const props = withDefaults(defineProps<Props>(), {
    selectedObjectStoreId: null,
    parentError: undefined,
});

const { isOnlyPreference } = useStorageLocationConfiguration();
const store = useObjectStoreStore();
const { loading, loadErrorMessage, selectableObjectStores } = storeToRefs(store);

const selectableAndVisibleObjectStores = computed(() => {
    const allSelectableObjectStores = selectableObjectStores.value;
    if (allSelectableObjectStores != null) {
        return allSelectableObjectStores.filter((item: UserConcreteObjectStoreModel) => {
            return !("hidden" in item && item.hidden) && !("purged" in item && item.purged);
        });
    } else {
        return [];
    }
});

const emit = defineEmits<{
    (e: "onSubmit", id: string | null, isPrivate: boolean): void;
}>();

const error = computed(() => {
    return props.parentError || loadErrorMessage.value;
});

async function handleSubmit(preferredObjectStore: UserConcreteObjectStoreModel) {
    let id = preferredObjectStore?.object_store_id ?? null;
    const isPrivate = preferredObjectStore ? preferredObjectStore.private : false;

    if (id === "__null__") {
        id = null;
    }

    emit("onSubmit", id, isPrivate);
}

const defaultObjectStore: UserConcreteObjectStoreModel = {
    object_store_id: "__null__",
    name: props.defaultOptionTitle,
    description: props.defaultOptionDescription,
    badges: [],
    private: false,
    quota: { enabled: false },
    active: false,
    hidden: false,
    purged: false,
    secrets: [],
    template_id: "",
    template_version: 0,
    type: "disk",
    uuid: "",
    variables: null,
};
</script>

<template>
    <div>
        <LoadingSpan v-if="loading" message="Loading Galaxy storage information" />
        <div v-else>
            <span v-if="isOnlyPreference" v-localize>
                {{ props.forWhat }}
            </span>

            <GAlert v-if="error" variant="danger" class="object-store-selection-error" show>
                {{ error }}
            </GAlert>

            <div class="d-flex flex-wrap">
                <SourceOptionCard
                    :source-option="defaultObjectStore"
                    selection-mode
                    :selected="props.selectedObjectStoreId == null"
                    @select="handleSubmit(defaultObjectStore)" />

                <SourceOptionCard
                    v-for="objectStore in selectableAndVisibleObjectStores"
                    :key="objectStore.object_store_id ?? undefined"
                    :source-option="objectStore"
                    show-badges
                    selection-mode
                    submit-button-title="Select this storage location as the preferred storage location"
                    :selected="props.selectedObjectStoreId == objectStore.object_store_id"
                    @select="handleSubmit(objectStore)">
                    <template v-slot:badges>
                        <ObjectStoreBadges :badges="objectStore.badges" size="lg" />
                    </template>
                </SourceOptionCard>
            </div>
        </div>
    </div>
</template>
