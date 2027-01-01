<script setup lang="ts">
import GLink from "@/components/BaseComponents/GLink.vue";

interface Props {
    /**
     * Suggested replacement for the current search term, or null when there is none
     * @default null
     */
    term?: string | null;
}

withDefaults(defineProps<Props>(), {
    term: null,
});

const emit = defineEmits<{
    /** The user chose the suggestion */
    (e: "select", term: string): void;
}>();
</script>

<template>
    <!-- The live region stays mounted so screen readers announce the suggestion only when it changes -->
    <div aria-live="polite" aria-atomic="true" data-description="did you mean">
        <div v-if="term" class="did-you-mean">
            Did you mean
            <GLink
                class="did-you-mean-link"
                thin
                data-description="did you mean suggestion"
                @click="emit('select', term)">
                {{ term }} </GLink
            >?
        </div>
    </div>
</template>

<style scoped lang="scss">
.did-you-mean .did-you-mean-link {
    text-decoration: underline;
    // Padding gives the focus ring (2px width + 2px offset) room around the word; the margin keeps it off the text around it
    padding: var(--spacing-1);
    border-radius: var(--spacing-1);
    margin-inline: var(--spacing-1);
}
</style>
