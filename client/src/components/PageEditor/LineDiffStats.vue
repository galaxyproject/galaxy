<script setup lang="ts">
import type { Change } from "diff";
import { computed } from "vue";

import { diffStats } from "./sectionDiffUtils";

const props = defineProps<{
    changes: Change[];
    /** Show the two counts only, for a row that is already about one section */
    compact?: boolean;
}>();

const stats = computed(() => diffStats(props.changes));
</script>

<template>
    <span class="diff-stats">
        <span class="diff-additions">+{{ stats.additions }}</span>
        <span v-if="!compact" class="mx-1">/</span>
        <span class="diff-deletions" :class="{ 'ml-1': compact }">-{{ stats.deletions }}</span>
        <template v-if="!compact"> lines </template>
    </span>
</template>

<style scoped>
.diff-additions {
    color: var(--color-green-700);
}

.diff-deletions {
    color: #bd2130;
}
</style>
