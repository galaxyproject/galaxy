<script setup lang="ts">
import { useWorkflowStores } from "@/composables/workflowStores";

import ToolRangeOption from "./ToolRangeOption.vue";

const { toolbarStore } = useWorkflowStores();
const { commentOptions } = toolbarStore;
</script>

<template>
    <ToolRangeOption
        v-model="commentOptions.textSize"
        label="Text Size"
        :display="`${commentOptions.textSize}00%`"
        option="font-size"
        :min="1"
        :max="5" />
</template>
