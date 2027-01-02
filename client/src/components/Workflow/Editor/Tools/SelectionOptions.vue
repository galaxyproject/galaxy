<script setup lang="ts">
import { faClone, faTimes, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";

import { useSelectionOperations } from "./useSelectionOperations";

import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

const { anySelected, selectedCountText, deleteSelection, deselectAll, duplicateSelection } = useSelectionOperations();
</script>

<template>
    <div v-if="anySelected" class="selection-options">
        <span>{{ selectedCountText }}</span>

        <GButtonGroup>
            <GButton class="button" title="clear selection" @click="deselectAll">
                Clear <FontAwesomeIcon :icon="faTimes" />
            </GButton>
            <GButton class="button" title="duplicate selected" @click="duplicateSelection">
                Duplicate <FontAwesomeIcon :icon="faClone" />
            </GButton>
            <GButton class="button" title="delete selected" @click="deleteSelection">
                Delete <FontAwesomeIcon :icon="faTrash" />
            </GButton>
        </GButtonGroup>
    </div>
</template>

<style scoped lang="scss">
.selection-options {
    flex: 1;
    pointer-events: none;
    display: flex;
    padding: 0.25rem;
    gap: 0.25rem;
    align-items: flex-start;
    flex-direction: column-reverse;
    align-self: flex-start;

    > * {
        pointer-events: auto;
    }

    .button {
        height: 2rem;
        padding: 0 0.5rem;
    }
}
</style>
