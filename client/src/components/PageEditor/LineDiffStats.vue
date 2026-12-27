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
        <span class="text-success">+{{ stats.additions }}</span>
        <span v-if="!compact" class="mx-1">/</span>
        <span class="text-danger" :class="{ 'ml-1': compact }">-{{ stats.deletions }}</span>
        <template v-if="!compact"> lines </template>
    </span>
</template>
