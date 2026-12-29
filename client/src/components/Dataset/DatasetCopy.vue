<script setup lang="ts">
import { faArrowRight, faCopy } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed, onMounted, ref } from "vue";
import Multiselect from "vue-multiselect";

import { GalaxyApi } from "@/api";
import { useHistoryStore } from "@/stores/historyStore";

import GFormInput from "@/components/BaseComponents/Form/GFormInput.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import Heading from "@/components/Common/Heading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

type HistoryItem = { id: string; name: string };
type SelectedPayload = { id: string; type: string };
type SourceEntry = { id: string; name: string; hid: number; type: string };

const { currentHistoryId } = storeToRefs(useHistoryStore());

const errorMessage = ref("");
const histories = ref<HistoryItem[]>([]);
const loading = ref(true);
const newHistoryName = ref("");
const sourceContentSelection = ref<Record<string, boolean>>({});
const sourceContents = ref<SourceEntry[]>([]);
const sourceHistory = ref<HistoryItem | null>(null);
const successHistoryName = ref<string>("");
const successItemCount = ref<number>(0);
const successTargetIds = ref<Array<string>>([]);
const targetSingleHistory = ref<HistoryItem | null>(null);
const targetMultiSelections = ref<Record<string, boolean>>({});

const selectedContent = computed<SelectedPayload[]>(() => {
    const out: SelectedPayload[] = [];
    for (const item of sourceContents.value) {
        const key = `${item.type}|${item.id}`;
        if (sourceContentSelection.value[key]) {
            out.push({ id: item.id, type: item.type });
        }
    }
    return out;
});

const selectedTargets = computed<HistoryItem[]>(() => {
    if (newHistoryName.value) {
        return [];
    } else if (targetSingleHistory.value) {
        return [targetSingleHistory.value];
    } else {
        const out: HistoryItem[] = [];
        for (const h of histories.value) {
            if (targetMultiSelections.value[h.id]) {
                out.push(h);
            }
        }
        return out;
    }
});

function getHistoryName(historyId: string) {
    const history = histories.value.find((h) => h.id === historyId);
    return history ? history.name : "...";
}

async function loadHistories() {
    loading.value = true;
    errorMessage.value = "";
    const { data, error } = await GalaxyApi().GET("/api/histories");
    if (error) {
        errorMessage.value = error.err_msg;
    } else if (Array.isArray(data)) {
        histories.value = data.map((h: any) => ({ id: h.id, name: h.name }));
        if (histories.value.length > 0 && histories.value[0]) {
            const currentHistory = histories.value.find((h) => h.id === currentHistoryId.value);
            sourceHistory.value = currentHistory || histories.value[0];
            await loadContents();
        }
    } else {
        errorMessage.value = "No Histories found.";
    }
    loading.value = false;
}

async function loadContents() {
    loading.value = true;
    if (sourceHistory.value) {
        const { data, error } = await GalaxyApi().GET("/api/histories/{history_id}/contents", {
            params: {
                path: { history_id: sourceHistory.value.id },
                query: { deleted: false },
            },
        });
        if (error) {
            errorMessage.value = error.err_msg;
        } else if (Array.isArray(data)) {
            sourceContents.value = data.map((c: any) => ({
                id: c.id,
                name: c.name,
                hid: c.hid,
                type: c.history_content_type,
            }));
            const updated: Record<string, boolean> = {};
            for (const item of sourceContents.value) {
                updated[`${item.type}|${item.id}`] = false;
            }
            sourceContentSelection.value = updated;
        }
    }
    loading.value = false;
}

function toggleAll(v: boolean) {
    const updated: Record<string, boolean> = {};
    for (const key in sourceContentSelection.value) {
        updated[key] = v;
    }
    sourceContentSelection.value = updated;
}

async function onCopy() {
    errorMessage.value = "";
    successHistoryName.value = "";
    successItemCount.value = 0;
    successTargetIds.value = [];
    if (sourceHistory.value && selectedContent.value.length > 0) {
        loading.value = true;
        const targetIds = selectedTargets.value.map((h) => h.id);
        const { data, error } = await GalaxyApi().POST("/api/histories/{history_id}/copy_contents", {
            params: {
                path: { history_id: sourceHistory.value.id },
            },
            body: {
                source_content: selectedContent.value,
                target_history_ids: newHistoryName.value ? [] : targetIds,
                target_history_name: newHistoryName.value || null,
            },
        });
        if (error) {
            errorMessage.value = error.err_msg;
        } else if (data) {
            successItemCount.value = selectedContent.value.length;
            successHistoryName.value = newHistoryName.value;
            successTargetIds.value = data.history_ids || [];
        }
        loading.value = false;
    } else {
        errorMessage.value = "Please select datasets and collections.";
    }
}

onMounted(loadHistories);

defineExpose({
    sourceContentSelection,
    toggleAll,
});
</script>

<template>
    <div class="d-flex flex-column">
        <div>
            <GAlert v-if="errorMessage" variant="danger" show>{{ errorMessage }}</GAlert>
            <GAlert v-else-if="successTargetIds.length > 0 && successTargetIds[0]" variant="success" show>
                {{ successItemCount }} item{{ successItemCount === 1 ? "" : "s" }} copied to:
                <span v-if="successHistoryName">
                    <RouterLink
                        :to="`/histories/view?id=${successTargetIds[0]}`"
                        data-description="copy switch history">
                        {{ successHistoryName }}
                    </RouterLink>
                </span>
                <span v-else>
                    <span v-for="(targetId, targetIndex) of successTargetIds" :key="`target-${targetIndex}`">
                        <RouterLink :to="`/histories/view?id=${targetId}`" data-description="copy switch history">{{
                            getHistoryName(targetId)
                        }}</RouterLink>
                        <span v-if="targetIndex != successTargetIds.length - 1">, </span>
                    </span>
                </span>
            </GAlert>
            <Heading h1 separator size="lg">Copy Datasets and Collections</Heading>
        </div>

        <div class="dataset-copy-columns d-flex flex-grow-1">
            <!-- Left column -->
            <div class="d-flex flex-column flex-grow-1 w-50 pr-1">
                <Heading h2 size="sm">
                    <FontAwesomeIcon :icon="faCopy" />
                    <span>From History</span>
                </Heading>
                <label for="dataset-copy-source-history" class="text-sm mt-1 mb-0">Select a Source History:</label>
                <Multiselect
                    id="dataset-copy-source-history"
                    v-model="sourceHistory"
                    :options="histories"
                    label="name"
                    track-by="id"
                    deselect-label=""
                    select-label=""
                    @update:model-value="loadContents" />
                <span class="text-sm mt-1">Select Datasets and Collections:</span>
                <div class="dataset-copy-contents flex-grow-1 overflow-auto border rounded p-2">
                    <LoadingSpan v-if="loading" />
                    <div v-else-if="sourceContents.length === 0" class="text-muted">This history has no datasets.</div>
                    <div v-else>
                        <div v-for="item in sourceContents" :key="item.id" class="d-flex align-items-center mb-1">
                            <GCheckbox
                                v-model="sourceContentSelection[`${item.type}|${item.id}`]"
                                :data-description="`copy ${item.type}|${item.id}`">
                                {{ item.hid }}: {{ item.name }}
                            </GCheckbox>
                        </div>
                    </div>
                </div>
                <div class="d-flex mt-2">
                    <GButton class="mr-2" size="small" color="blue" outline @click="toggleAll(true)">
                        Select All
                    </GButton>
                    <GButton size="small" color="blue" outline @click="toggleAll(false)"> Unselect All </GButton>
                </div>
            </div>

            <!-- Right column -->
            <div class="d-flex flex-column flex-grow-1 w-50 pl-1">
                <Heading h2 size="sm">
                    <FontAwesomeIcon :icon="faArrowRight" />
                    <span>To History</span>
                </Heading>
                <label for="dataset-copy-target-history" class="text-sm mt-1 mb-0">Select a Target History:</label>
                <Multiselect
                    id="dataset-copy-target-history"
                    v-model="targetSingleHistory"
                    :allow-empty="true"
                    :options="histories"
                    label="name"
                    track-by="id"
                    deselect-label=""
                    select-label=""
                    @update:model-value="
                        newHistoryName = '';
                        targetMultiSelections = {};
                    " />
                <span class="text-sm mt-1"><b>OR</b> Select Multiple Target Histories:</span>
                <div class="dataset-copy-contents flex-grow-1 overflow-auto border rounded p-2">
                    <div v-if="histories.length === 0" class="text-muted">There are no histories.</div>
                    <div v-for="h in histories" :key="h.id" class="d-flex align-items-center mb-1">
                        <GCheckbox
                            v-model="targetMultiSelections[h.id]"
                            @update:model-value="
                                newHistoryName = '';
                                targetSingleHistory = null;
                            ">
                            {{ h.name }}
                        </GCheckbox>
                    </div>
                </div>
                <label for="dataset-copy-new-history-name" class="text-sm mt-1 mb-0">
                    <b>OR</b> Provide a New History Name:
                </label>
                <GFormInput
                    id="dataset-copy-new-history-name"
                    v-model="newHistoryName"
                    data-description="copy history name"
                    @update:model-value="
                        targetMultiSelections = {};
                        targetSingleHistory = null;
                    " />
                <div class="text-right mt-2">
                    <GButton
                        size="small"
                        color="blue"
                        :disabled="loading"
                        data-description="copy button"
                        @click="onCopy">
                        <FontAwesomeIcon :icon="faCopy" class="mr-1" />
                        <span v-localize>Copy Selected Items</span>
                    </GButton>
                </div>
            </div>
        </div>
    </div>
</template>

<style scoped>
.dataset-copy-columns {
    min-height: 0;
}
.dataset-copy-contents {
    min-height: 10rem;
}
</style>
