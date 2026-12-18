<script setup lang="ts">
import { computed, toRef } from "vue";

import { useProtectedInputsDeadline } from "@/composables/datasetProtection";
import localize from "@/utils/localization";

import GAlert from "@/components/BaseComponents/GAlert.vue";

const props = defineProps<{
    /** Values of the workflow inputs, keyed by step. */
    inputs: Record<string, unknown>;
}>();

const { notAuthorizedCount, startBefore } = useProtectedInputsDeadline(toRef(props, "inputs"));

const notAuthorizedText = computed(() => {
    if (notAuthorizedCount.value === 1) {
        return localize(
            "One of the selected encrypted datasets is not authorized for your jobs. Authorize it with the key icon in your history before running the workflow.",
        );
    }
    return `${notAuthorizedCount.value} ${localize("of the selected encrypted datasets are not authorized for your jobs. Authorize them with the key icon in your history before running the workflow.")}`;
});
const startBeforeText = computed(() => startBefore.value?.toLocaleString());
</script>

<template>
    <div>
        <GAlert v-if="notAuthorizedCount" class="workflow-protected-inputs-not-authorized" variant="warning" show>
            {{ notAuthorizedText }}
        </GAlert>
        <GAlert v-if="startBeforeText" class="workflow-protected-inputs-start-before" variant="info" show>
            {{ localize("Steps that use the selected encrypted datasets must start before") }}
            <b>{{ startBeforeText }}</b
            >.
            {{ localize("A step that is still waiting then fails; authorize its inputs again and run it again.") }}
        </GAlert>
    </div>
</template>
