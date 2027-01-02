<script setup lang="ts">
import { useWorkflowStores } from "@/composables/workflowStores";
import type { WorkflowCommentColor } from "@/stores/workflowEditorCommentStore";

import ToolOption from "./ToolOption.vue";
import ColorSelector from "@/components/Workflow/Editor/Comments/ColorSelector.vue";

const { toolbarStore } = useWorkflowStores();
const { commentOptions } = toolbarStore;

function onSetColor(color: WorkflowCommentColor) {
    commentOptions.color = color;
}
</script>

<template>
    <ToolOption>
        <ColorSelector :color="commentOptions.color" class="color-selector" @set-color="onSetColor" />
    </ToolOption>
</template>

<style scoped lang="scss">
.color-selector {
    position: relative;
}
</style>
