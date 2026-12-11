<script setup lang="ts">
import { ref, watch } from "vue";

import CopyToClipboard from "@/components/CopyToClipboard.vue";
import DecodedId from "@/components/DecodedId.vue";

const props = withDefaults(
    defineProps<{
        /** The encoded job ID to display. */
        id: string;
        /** Names the ID in the copy button's title and message, so several chips can be told apart. */
        label?: string;
    }>(),
    { label: "Job API ID" },
);

/** Briefly true right after `id` changes (e.g. paginating between jobs), to replay the reveal
 * animation on the short id text so the change is noticeable even if the text looks similar. */
const justChanged = ref(false);
let changeTimeout: ReturnType<typeof setTimeout> | undefined;
watch(
    () => props.id,
    (id, previousId) => {
        if (!id || !previousId || id === previousId) {
            return;
        }
        clearTimeout(changeTimeout);
        justChanged.value = true;
        changeTimeout = setTimeout(() => {
            justChanged.value = false;
        }, 900);
    },
);
</script>

<template>
    <span class="job-id-chip">
        <span class="job-id-chip-value" :class="{ 'job-id-chip-value-reveal': justChanged }">{{ props.id }}</span>
        <DecodedId :id="props.id" />
        <CopyToClipboard
            :message="`${props.label} was copied to your clipboard`"
            :text="props.id"
            :title="`Copy ${props.label}`"
            size="small" />
    </span>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";

.job-id-chip {
    display: block;
    font-family: $font-family-monospace;
    font-size: var(--font-size-small);
    font-weight: 600;
    color: var(--color-blue-600);
    background: var(--color-blue-100);
    border: 1px solid var(--color-grey-200);
    border-radius: 0.6em;
    padding: 0.15rem 0.6rem;
    width: max-content;
    max-width: 100%;

    :deep(svg) {
        color: var(--color-grey-500);

        &:hover {
            color: var(--color-blue-600);
        }
    }
}

.job-id-chip-value-reveal {
    animation: job-id-chip-reveal 0.3s ease;
}

@keyframes job-id-chip-reveal {
    0% {
        opacity: 0;
    }
    100% {
        opacity: 1;
    }
}
</style>
