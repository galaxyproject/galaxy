<script setup lang="ts">
import { useWorkflowStores } from "@/composables/workflowStores";

import ToolOption from "./ToolOption.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

const { toolbarStore } = useWorkflowStores();
</script>

<template>
    <ToolOption>
        <GButtonGroup>
            <GButton
                :pressed="toolbarStore.boxSelectMode === 'add'"
                class="button"
                outline
                color="blue"
                data-option="select-mode-add"
                title="add items to selection"
                @click="toolbarStore.boxSelectMode = 'add'">
                Add to selection
            </GButton>
            <GButton
                :pressed="toolbarStore.boxSelectMode === 'remove'"
                class="button"
                outline
                color="blue"
                data-option="select-mode-remove"
                title="remove items from selection"
                @click="toolbarStore.boxSelectMode = 'remove'">
                Remove from selection
            </GButton>
        </GButtonGroup>
    </ToolOption>
</template>
