<script setup lang="ts">
import { computed } from "vue";

import { useWorkflowStores } from "@/composables/workflowStores";
import { SNAP_DISTANCES } from "@/stores/workflowEditorToolbarStore";

import ToolRangeOption from "./ToolRangeOption.vue";

const { toolbarStore } = useWorkflowStores();

const step = computed({
    get: () => SNAP_DISTANCES.indexOf(toolbarStore.snapDistance) + 1,
    set: (value: number) => {
        toolbarStore.snapDistance = SNAP_DISTANCES[value - 1] ?? toolbarStore.snapDistance;
    },
});
</script>

<template>
    <ToolRangeOption
        v-if="toolbarStore.snapActive"
        v-model="step"
        label="Snapping Distance"
        :display="`${toolbarStore.snapDistance} pixels`"
        option="snapping-distance"
        layout="wide"
        :min="1"
        :max="SNAP_DISTANCES.length" />
</template>
