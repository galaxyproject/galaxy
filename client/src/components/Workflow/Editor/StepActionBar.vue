<script setup lang="ts">
import { faCopy, faPen, faTimes, faTrash } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import type { Step } from "@/stores/workflowStepStore";

import GButton from "@/components/BaseComponents/GButton.vue";

/**
 * What can be done with the selected step, on a phone. There a tap on a step only selects it: its
 * form would cover the canvas, and the buttons in its title are too small for a finger.
 */
const props = defineProps<{
    step: Step;
}>();

const emit = defineEmits<{
    (e: "edit"): void;
    (e: "clone"): void;
    (e: "remove"): void;
    (e: "close"): void;
}>();

const title = computed(() => `${props.step.id + 1}: ${props.step.label || props.step.name}`);
const hasTerminals = computed(() => props.step.inputs.length > 0 || props.step.outputs.length > 0);
</script>

<template>
    <section class="step-action-bar" aria-label="Selected step" data-description="workflow step action bar">
        <div class="step-action-heading">
            <div class="step-action-title">{{ title }}</div>
            <div v-if="hasTerminals" class="step-action-hint">Tap one of its inputs or outputs to connect it.</div>
        </div>
        <div class="step-action-buttons">
            <GButton color="blue" data-description="edit selected step" @click="emit('edit')">
                <FontAwesomeIcon :icon="faPen" />
                Edit
            </GButton>
            <GButton color="blue" outline data-description="duplicate selected step" @click="emit('clone')">
                <FontAwesomeIcon :icon="faCopy" />
                Duplicate
            </GButton>
            <GButton color="red" outline data-description="delete selected step" @click="emit('remove')">
                <FontAwesomeIcon :icon="faTrash" />
                Delete
            </GButton>
        </div>
        <GButton
            class="step-action-close"
            transparent
            icon-only
            title="Deselect step"
            data-description="deselect step"
            @click="emit('close')">
            <FontAwesomeIcon :icon="faTimes" fixed-width />
        </GButton>
    </section>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";

.step-action-bar {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    grid-template-areas:
        "heading close"
        "buttons buttons";
    gap: 0.375rem 0.5rem;
    align-items: center;
    padding: 0.5rem 0.75rem;
    border-top: 1px solid $border-color;
    background-color: $white;

    .step-action-heading {
        grid-area: heading;
        min-width: 0;
    }

    .step-action-title {
        overflow: hidden;
        font-weight: 700;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    .step-action-hint {
        color: $text-muted;
        font-size: 0.8rem;
    }

    .step-action-close {
        grid-area: close;
    }

    .step-action-buttons {
        display: flex;
        grid-area: buttons;
        gap: 0.5rem;

        > * {
            flex: 1 1 0;
            justify-content: center;
            min-height: 2.5rem;
        }
    }

    // a screen on its side has the width for one row, and no height to spare
    @media (orientation: landscape) {
        grid-template-columns: minmax(0, 1fr) auto auto;
        grid-template-areas: "heading buttons close";

        .step-action-buttons > * {
            flex: none;
        }
    }
}
</style>
