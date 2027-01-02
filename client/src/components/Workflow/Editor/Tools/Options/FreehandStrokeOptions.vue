<script setup lang="ts">
import { useWorkflowStores } from "@/composables/workflowStores";

import ToolRangeOption from "./ToolRangeOption.vue";

const { toolbarStore } = useWorkflowStores();
const { commentOptions } = toolbarStore;
</script>

<template>
    <ToolRangeOption
        v-model="commentOptions.lineThickness"
        label="Size"
        :display="`${commentOptions.lineThickness} pixels`"
        option="line-thickness"
        :min="4"
        :max="20" />
    <ToolRangeOption
        v-model="commentOptions.smoothing"
        label="Smoothing"
        :display="`${commentOptions.smoothing}`"
        option="smoothing"
        :min="1"
        :max="10" />
</template>
