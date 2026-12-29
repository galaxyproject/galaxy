<script setup lang="ts">
/**
 * Mode 1: Full Replacement diff view.
 * Shows a unified line-level diff between the original and proposed content,
 * with Accept/Reject buttons.
 */
import { faCheck, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import { computeLineDiff } from "./sectionDiffUtils";

import LineDiff from "./LineDiff.vue";
import LineDiffStats from "./LineDiffStats.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const props = defineProps<{
    original: string;
    proposed: string;
    stale?: boolean;
}>();

const emit = defineEmits<{
    (e: "accept"): void;
    (e: "reject"): void;
}>();

const changes = computed(() => computeLineDiff(props.original, props.proposed));
</script>

<template>
    <div class="proposal-diff-view" data-description="proposal diff view">
        <div class="diff-header d-flex align-items-center justify-content-between p-2">
            <LineDiffStats :changes="changes" />
            <span
                class="diff-actions"
                :title="stale ? 'Document has changed and this suggestion no longer applies.' : undefined">
                <GButton
                    color="green"
                    size="small"
                    :disabled="stale"
                    data-description="accept proposal"
                    @click="emit('accept')">
                    <FontAwesomeIcon :icon="faCheck" />
                    Accept
                </GButton>
                <GButton
                    color="red"
                    outline
                    size="small"
                    class="ml-1"
                    :disabled="stale"
                    data-description="reject proposal"
                    @click="emit('reject')">
                    <FontAwesomeIcon :icon="faTimes" />
                    Reject
                </GButton>
            </span>
        </div>
        <LineDiff class="diff-content" :changes="changes" />
    </div>
</template>

<style scoped>
.proposal-diff-view {
    border: 1px solid var(--border-color, #dee2e6);
    border-radius: 4px;
    margin: 0.5rem 0;
    font-size: 0.85rem;
}

.diff-header {
    background: var(--panel-header-bg, #f8f9fa);
    border-bottom: 1px solid var(--border-color, #dee2e6);
}

.diff-content {
    max-height: 400px;
    overflow: auto;
    padding: 0;
}
</style>
