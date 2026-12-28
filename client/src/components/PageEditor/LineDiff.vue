<script setup lang="ts">
import type { Change } from "diff";
import { computed } from "vue";

const props = defineProps<{
    changes: Change[];
}>();

/** One entry per line, marked the way unified diffs mark them */
const lines = computed(() =>
    props.changes.flatMap((change) => {
        const [marker, lineClass] = change.added
            ? ["+ ", "diff-added"]
            : change.removed
              ? ["- ", "diff-removed"]
              : ["  ", "diff-context"];
        // The last line of a document may have no newline to drop
        const texts = change.value.replace(/\n$/, "").split("\n");
        return texts.map((text) => ({ text: marker + text, lineClass }));
    }),
);
</script>

<template>
    <div>
        <pre v-for="(line, index) in lines" :key="index" class="diff-line" :class="line.lineClass">{{ line.text }}</pre>
    </div>
</template>

<style scoped>
.diff-line {
    margin: 0;
    padding: 1px 8px;
    font-family: monospace;
    font-size: 0.8rem;
    white-space: pre-wrap;
    word-break: break-all;
    line-height: 1.4;
}

.diff-added {
    background-color: rgba(40, 167, 69, 0.15);
    color: var(--color-green-700);
}

.diff-removed {
    background-color: rgba(220, 53, 69, 0.15);
    color: #bd2130;
}

.diff-context {
    color: var(--color-grey-500);
}
</style>
