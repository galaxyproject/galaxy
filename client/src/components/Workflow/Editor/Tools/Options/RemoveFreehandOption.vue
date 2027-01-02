<script setup lang="ts">
import { RemoveAllFreehandCommentsAction } from "@/components/Workflow/Editor/Actions/commentActions";
import { useWorkflowStores } from "@/composables/workflowStores";

import ToolOption from "./ToolOption.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const { undoRedoStore, commentStore } = useWorkflowStores();

function onRemoveAllFreehand() {
    undoRedoStore.applyAction(new RemoveAllFreehandCommentsAction(commentStore));
}
</script>

<template>
    <ToolOption>
        <GButton
            class="button"
            data-option="remove-freehand"
            title="Remove all freehand comments"
            @click="onRemoveAllFreehand">
            Remove all
        </GButton>
    </ToolOption>
</template>
