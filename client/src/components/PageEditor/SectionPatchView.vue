<script setup lang="ts">
/**
 * Mode 2: Section-level patch view.
 * Shows per-section diffs with checkboxes. User picks which sections to apply.
 */
import { faCheck, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import { applySectionPatches, type SectionChange, sectionDiff } from "./sectionDiffUtils";

import LineDiff from "./LineDiff.vue";
import LineDiffStats from "./LineDiffStats.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";

const props = defineProps<{
    original: string;
    proposed: string;
    stale?: boolean;
}>();

const emit = defineEmits<{
    (e: "accept", patchedContent: string): void;
    (e: "reject"): void;
}>();

const sections = computed(() => sectionDiff(props.original, props.proposed));
const changedSections = computed(() => sections.value.filter((s) => s.hasChanges));

// Track accepted section headings
const accepted = ref(new Set<string>());

function toggleSection(heading: string) {
    const next = new Set(accepted.value);
    if (next.has(heading)) {
        next.delete(heading);
    } else {
        next.add(heading);
    }
    accepted.value = next;
}

function selectAll() {
    accepted.value = new Set(changedSections.value.map((s) => sectionHeading(s)));
}

function selectNone() {
    accepted.value = new Set();
}

const acceptedCount = computed(() => accepted.value.size);

function applySelected() {
    const result = applySectionPatches(props.original, props.proposed, accepted.value);
    emit("accept", result);
}

function sectionHeading(sc: SectionChange): string {
    return sc.newSection?.heading ?? sc.oldSection?.heading ?? "";
}

function sectionLabel(sc: SectionChange): string {
    const heading = sectionHeading(sc);
    if (!heading) {
        return "(preamble)";
    }
    if (sc.oldSection === null) {
        return `${heading} (new)`;
    }
    if (sc.newSection === null) {
        return `${heading} (removed)`;
    }
    return heading;
}
</script>

<template>
    <div class="section-patch-view" data-description="section patch view">
        <div class="patch-header d-flex align-items-center justify-content-between p-2">
            <span>
                {{ changedSections.length }} section{{ changedSections.length !== 1 ? "s" : "" }} changed
                <template v-if="acceptedCount > 0"> &middot; {{ acceptedCount }} selected</template>
            </span>
            <span
                class="patch-actions"
                :title="stale ? 'Document has changed and this suggestion no longer applies.' : undefined">
                <GButton transparent color="blue" size="small" :disabled="stale" @click="selectAll">All</GButton>
                <GButton transparent color="blue" size="small" :disabled="stale" @click="selectNone">None</GButton>
                <GButton
                    color="green"
                    size="small"
                    :disabled="stale || acceptedCount === 0"
                    data-description="apply selected patches"
                    @click="applySelected">
                    <FontAwesomeIcon :icon="faCheck" />
                    Apply ({{ acceptedCount }})
                </GButton>
                <GButton
                    color="red"
                    outline
                    size="small"
                    class="ml-1"
                    :disabled="stale"
                    data-description="reject all patches"
                    @click="emit('reject')">
                    <FontAwesomeIcon :icon="faTimes" />
                    Reject
                </GButton>
            </span>
        </div>
        <div class="patch-sections">
            <div
                v-for="(sc, idx) in changedSections"
                :key="idx"
                class="patch-section"
                :class="{ 'section-accepted': accepted.has(sectionHeading(sc)) }">
                <div class="section-header d-flex align-items-center p-2">
                    <GCheckbox
                        :model-value="accepted.has(sectionHeading(sc))"
                        :data-description="`toggle section ${sectionHeading(sc)}`"
                        @update:model-value="toggleSection(sectionHeading(sc))">
                        <strong>{{ sectionLabel(sc) }}</strong>
                    </GCheckbox>
                    <LineDiffStats class="ml-auto diff-stats-inline" :changes="sc.changes" compact />
                </div>
                <LineDiff class="section-diff" :changes="sc.changes" />
            </div>
        </div>
    </div>
</template>

<style scoped>
.section-patch-view {
    border: 1px solid var(--border-color, #dee2e6);
    border-radius: 4px;
    margin: 0.5rem 0;
    font-size: 0.85rem;
}

.patch-header {
    background: var(--panel-header-bg, #f8f9fa);
    border-bottom: 1px solid var(--border-color, #dee2e6);
}

.patch-section {
    border-bottom: 1px solid var(--border-color, #dee2e6);
}

.patch-section:last-child {
    border-bottom: none;
}

.section-accepted {
    background-color: rgba(40, 167, 69, 0.04);
}

.section-header {
    background: var(--panel-header-bg, #f8f9fa);
}

.section-diff {
    max-height: 200px;
    overflow: auto;
}

.diff-stats-inline {
    font-size: 0.75rem;
}
</style>
