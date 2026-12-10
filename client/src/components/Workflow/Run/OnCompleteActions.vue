<script setup lang="ts">
import { BFormGroup } from "bootstrap-vue";
import { computed, reactive, ref, watch } from "vue";

import type { WriteStoreToPayload } from "@/api/exports";
import { useFileSources } from "@/composables/fileSources";
import { useEventTargetInstancesStore } from "@/stores/eventTargetInstancesStore";

import ExportOnCompleteWizard from "./ExportOnCompleteWizard.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GModal from "@/components/BaseComponents/GModal.vue";
import FileSourceNameSpan from "@/components/FileSources/FileSourceNameSpan.vue";
import FormCard from "@/components/Form/FormCard.vue";

interface OnCompleteAction {
    export_to_file_source?: WriteStoreToPayload;
    send_event?: { target: string };
}

interface ComponentState {
    exportEnabled: boolean;
    exportConfig: WriteStoreToPayload;
    eventTargetEnabled: boolean;
    eventTargetUuid: string;
}

interface Props {
    modelValue: OnCompleteAction[];
}

const props = defineProps<Props>();
const emit = defineEmits<{
    (e: "update:modelValue", value: OnCompleteAction[]): void;
}>();

const { hasWritable: hasWritableFileSources } = useFileSources({ exclude: ["rdm"] });

const eventTargetInstancesStore = useEventTargetInstancesStore();
eventTargetInstancesStore.fetchInstances();

const availableEventTargets = computed(() =>
    eventTargetInstancesStore.getInstances.filter((target) => target.active && !target.hidden && !target.purged),
);
const hasEventTargets = computed(() => availableEventTargets.value.length > 0);
const eventTargetOptions = computed(() =>
    availableEventTargets.value.map((target) => ({ value: target.uuid, text: target.name })),
);

const showExportWizard = ref(false);

const defaultExportConfig: WriteStoreToPayload = {
    target_uri: "",
    model_store_format: "rocrate.zip",
    include_files: true,
    include_hidden: false,
    include_deleted: false,
};

const state = reactive<ComponentState>({
    exportEnabled: false,
    exportConfig: { ...defaultExportConfig },
    eventTargetEnabled: false,
    eventTargetUuid: "",
});

// Initialize state from the modelValue prop
watch(
    () => props.modelValue,
    (newValue) => {
        if (newValue && newValue.length > 0) {
            const exportAction = newValue.find((a) => "export_to_file_source" in a);
            if (exportAction && exportAction.export_to_file_source) {
                const incoming = exportAction.export_to_file_source;
                // Only update exportConfig if content actually changed, to avoid circular watcher loop:
                // state change → emit("update:modelValue") → props.modelValue update → state change → ...
                if (JSON.stringify(incoming) !== JSON.stringify(state.exportConfig)) {
                    state.exportEnabled = true;
                    state.exportConfig = { ...incoming };
                }
            }
            const eventAction = newValue.find((a) => "send_event" in a);
            if (eventAction && eventAction.send_event) {
                state.eventTargetEnabled = true;
                state.eventTargetUuid = eventAction.send_event.target;
            }
        }
    },
    { immediate: true },
);

// Emit changes when state changes
watch(
    () => [state.exportEnabled, state.exportConfig, state.eventTargetEnabled, state.eventTargetUuid],
    () => {
        emitOnComplete();
    },
    { deep: true },
);

function emitOnComplete() {
    const actions: OnCompleteAction[] = [];
    if (state.exportEnabled && state.exportConfig.target_uri) {
        actions.push({ export_to_file_source: { ...state.exportConfig } });
    }
    if (state.eventTargetEnabled && state.eventTargetUuid) {
        actions.push({ send_event: { target: state.eventTargetUuid } });
    }
    emit("update:modelValue", actions);
}

// Pick the first event target when the switch is turned on without a selection.
watch(
    () => state.eventTargetEnabled,
    (enabled) => {
        const firstOption = eventTargetOptions.value[0];
        if (enabled && !state.eventTargetUuid && firstOption) {
            state.eventTargetUuid = firstOption.value;
        }
    },
);

function onExportConfigured(config: WriteStoreToPayload) {
    state.exportConfig = config;
    state.exportEnabled = true;
    showExportWizard.value = false;
}

function openExportWizard() {
    showExportWizard.value = true;
}

function clearExport() {
    state.exportEnabled = false;
    state.exportConfig = { ...defaultExportConfig };
}

const exportSummary = computed(() => {
    if (!state.exportEnabled || !state.exportConfig.target_uri) {
        return null;
    }
    return state.exportConfig;
});
</script>

<template>
    <FormCard v-if="hasWritableFileSources || hasEventTargets" title="Completion Actions">
        <template v-slot:body>
            <p class="text-muted">Configure actions to run automatically when this workflow invocation completes.</p>

            <BFormGroup v-if="hasWritableFileSources">
                <div class="d-flex align-items-start">
                    <GCheckbox
                        v-model="state.exportEnabled"
                        switch
                        class="align-items-start"
                        data-test-id="export-enabled-checkbox"
                        :disabled="!state.exportConfig.target_uri">
                        <span class="font-weight-bold">Export results on completion</span>
                        <br />
                        <small class="text-muted">
                            Automatically export the invocation to a remote storage location.
                        </small>
                    </GCheckbox>
                </div>

                <div v-if="exportSummary" class="mt-2 ml-4 p-2 border rounded bg-light">
                    <div class="d-flex justify-content-between align-items-center">
                        <div>
                            <strong>Export destination:</strong>
                            <FileSourceNameSpan :uri="exportSummary.target_uri" class="text-primary" />
                            <br />
                            <small class="text-muted">
                                Format: {{ exportSummary.model_store_format }}
                                <span v-if="exportSummary.include_files">, with files</span>
                            </small>
                        </div>
                        <div>
                            <GButton size="small" color="blue" outline @click="openExportWizard">
                                <span class="fa fa-edit" /> Edit
                            </GButton>
                            <GButton size="small" color="red" outline class="ml-1" @click="clearExport">
                                <span class="fa fa-times" /> Remove
                            </GButton>
                        </div>
                    </div>
                </div>

                <GButton
                    v-else
                    color="blue"
                    outline
                    size="small"
                    class="mt-2 ml-4"
                    data-test-id="configure-export-button"
                    @click="openExportWizard">
                    <span class="fa fa-cog" /> Configure Export
                </GButton>
            </BFormGroup>

            <BFormGroup v-if="hasEventTargets">
                <GCheckbox
                    v-model="state.eventTargetEnabled"
                    switch
                    class="align-items-start"
                    data-test-id="event-target-enabled-checkbox">
                    <span class="font-weight-bold">Send an event on completion</span>
                    <br />
                    <small class="text-muted">
                        Automatically notify one of your event targets, such as a webhook or a GitHub repository.
                    </small>
                </GCheckbox>
                <select
                    v-if="state.eventTargetEnabled"
                    v-model="state.eventTargetUuid"
                    class="form-control form-control-sm mt-2 ml-4 w-auto"
                    aria-label="Event target"
                    data-test-id="event-target-select">
                    <option v-for="option in eventTargetOptions" :key="option.value" :value="option.value">
                        {{ option.text }}
                    </option>
                </select>
            </BFormGroup>

            <GModal
                v-model:show="showExportWizard"
                title="Configure Export on Completion"
                size="medium"
                data-test-id="export-wizard-modal">
                <ExportOnCompleteWizard
                    :initial-config="state.exportConfig"
                    @configured="onExportConfigured"
                    @cancel="showExportWizard = false" />
            </GModal>
        </template>
    </FormCard>
</template>
