<script setup lang="ts">
import { useWorkflowStores } from "@/composables/workflowStores";

import ToolOption from "./ToolOption.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

const { toolbarStore } = useWorkflowStores();
const { commentOptions } = toolbarStore;
</script>

<template>
    <ToolOption>
        <GButtonGroup>
            <GButton
                v-model:pressed="commentOptions.bold"
                outline
                color="blue"
                class="button font-weight-bold"
                data-option="toggle-bold">
                Bold
            </GButton>
            <GButton
                v-model:pressed="commentOptions.italic"
                outline
                color="blue"
                class="button font-italic"
                data-option="toggle-italic">
                Italic
            </GButton>
        </GButtonGroup>
    </ToolOption>
</template>
