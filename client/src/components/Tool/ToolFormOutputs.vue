<script setup lang="ts">
import { faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { watchDebounced } from "@vueuse/core";
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";

import {
    previewToolOutputs,
    type ToolOutputActions,
    type ToolOutputsPreview,
    type ToolOutputsPreviewRequest,
} from "@/api/tools";
import localize from "@/utils/localization";
import { errorMessageAsString } from "@/utils/simple-error";

import ToolFormOutput from "./ToolFormOutput.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCollapse from "@/components/BaseComponents/GCollapse.vue";
import Heading from "@/components/Common/Heading.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

type OutputActionsByName = Record<string, ToolOutputActions>;

const props = defineProps<{
    /** The tool request the outputs are described for, as the run would submit it. */
    request: ToolOutputsPreviewRequest;
    /** Changes asked for the outputs, by output name. */
    modelValue: OutputActionsByName;
    /** Whether the run is being submitted; no preview is asked for meanwhile. */
    submitting?: boolean;
}>();

const emit = defineEmits<{
    (e: "update:modelValue", value: OutputActionsByName): void;
}>();

// Open from the start when a rerun brings changes along, so they can be seen.
const expanded = ref(Object.keys(props.modelValue).length > 0);
const preview = ref<ToolOutputsPreview | null>(null);
const loading = ref(false);
const errorMessage = ref("");

const requestKey = computed(() => JSON.stringify(props.request));
const collapseState = computed(() => (expanded.value ? "open" : "closed"));
const unsupportedReason = computed(() =>
    preview.value && !preview.value.supported ? preview.value.unsupported_reason : null,
);
const outputs = computed(() => (preview.value?.supported ? (preview.value.outputs ?? []) : []));
/** The outputs shown as rows; none while the preview fails. */
const rows = computed(() => (errorMessage.value ? [] : outputs.value));
const jobCountText = computed(() => {
    const jobCount = preview.value?.supported ? preview.value.job_count : 1;
    return jobCount === 1 ? "" : `${localize("Jobs this run creates:")} ${jobCount}`;
});
const changedCount = computed(() => Object.keys(props.modelValue).length);
const changedText = computed(() => `${changedCount.value} ${localize("changed")}`);
const updating = computed(() => loading.value && preview.value !== null);
/** Changes of outputs that have no row, e.g. ones the current settings filter out. */
const hiddenChangeNames = computed(() => {
    const shown = new Set(rows.value.map((output) => output.name));
    return Object.keys(props.modelValue).filter((name) => !shown.has(name));
});
// Not while the first preview loads; the rows aren't known yet.
const showHiddenChanges = computed(() => hiddenChangeNames.value.length > 0 && !(loading.value && !preview.value));
const hiddenChangeNamesText = computed(() => hiddenChangeNames.value.join(", "));

let fetchedKey: string | null = null;
let controller: AbortController | null = null;
let unmounted = false;

async function fetchPreview() {
    if (unmounted || props.submitting || !expanded.value || requestKey.value === fetchedKey) {
        return;
    }
    fetchedKey = requestKey.value;
    controller?.abort();
    const currentController = new AbortController();
    controller = currentController;
    loading.value = true;
    try {
        const result = await previewToolOutputs(props.request, currentController.signal);
        preview.value = result;
        errorMessage.value = "";
    } catch (e) {
        if (currentController.signal.aborted) {
            return;
        }
        // Retry once the form changes or the section opens again.
        fetchedKey = null;
        errorMessage.value = errorMessageAsString(e);
    } finally {
        if (controller === currentController) {
            loading.value = false;
        }
    }
}

function hasChanges(actions: ToolOutputActions) {
    return Boolean(actions.rename || actions.add_tags?.length || actions.remove_tags?.length || actions.hide);
}

function onUpdateOutput(outputName: string, actions: ToolOutputActions) {
    const updated = { ...props.modelValue };
    if (hasChanges(actions)) {
        updated[outputName] = actions;
    } else {
        delete updated[outputName];
    }
    emit("update:modelValue", updated);
}

function onClearHiddenChanges() {
    const hidden = new Set(hiddenChangeNames.value);
    emit(
        "update:modelValue",
        Object.fromEntries(Object.entries(props.modelValue).filter(([name]) => !hidden.has(name))),
    );
}

function onToggle() {
    expanded.value = !expanded.value;
    fetchPreview();
}

watchDebounced(requestKey, fetchPreview, { debounce: 300 });

onMounted(fetchPreview);

function cancelPreview() {
    controller?.abort();
    // Ask again for an aborted preview if the form stays open.
    fetchedKey = null;
    loading.value = false;
}

// A preview asked for just before Run isn't needed once the run is submitted; ask again if it fails.
watch(
    () => props.submitting,
    (submitting) => (submitting ? cancelPreview() : fetchPreview()),
);

onBeforeUnmount(() => {
    unmounted = true;
    cancelPreview();
});
</script>

<template>
    <div class="tool-form-outputs" data-description="tool form outputs">
        <Heading h3 separator size="sm" :collapse="collapseState" @click="onToggle">
            {{ localize("Outputs") }}
            <GBadge v-if="changedCount" class="ml-1" data-description="outputs changed count">{{ changedText }}</GBadge>
            <FontAwesomeIcon
                v-if="updating"
                class="ml-1 text-muted"
                :icon="faSpinner"
                spin
                :title="localize('Updating the outputs')"
                data-description="outputs updating" />
        </Heading>
        <GCollapse v-model="expanded" :aria-busy="loading">
            <LoadingSpan v-if="loading && !preview" :message="localize('Finding the outputs of this run')" />
            <GAlert v-else-if="errorMessage" variant="info" data-description="outputs preview error">
                {{ localize("The outputs can be shown once the inputs are complete.") }} {{ errorMessage }}
            </GAlert>
            <GAlert v-else-if="unsupportedReason" variant="info" data-description="outputs preview unsupported">
                {{ unsupportedReason }}
            </GAlert>
            <div v-else>
                <p v-if="outputs.length" class="text-muted small mb-1">
                    {{
                        localize(
                            "Rename, tag or hide the outputs. In a new name, #{input_name} inserts the name of that input.",
                        )
                    }}
                    {{ jobCountText }}
                </p>
                <p v-else class="mb-0" data-description="outputs preview empty">
                    {{ localize("This run creates no outputs with the current settings.") }}
                </p>
                <ToolFormOutput
                    v-for="output in rows"
                    :key="output.name"
                    :output="output"
                    :actions="props.modelValue[output.name]"
                    @update="onUpdateOutput" />
            </div>
            <div v-if="showHiddenChanges" class="mb-2" data-description="outputs hidden changes">
                {{ localize("Changes to outputs not listed here are applied if the run creates them:") }}
                <span class="text-monospace" data-description="outputs hidden change names">{{
                    hiddenChangeNamesText
                }}</span>
                <GButton size="small" data-description="outputs clear changes" @click="onClearHiddenChanges">
                    {{ localize("Clear changes") }}
                </GButton>
            </div>
        </GCollapse>
    </div>
</template>
