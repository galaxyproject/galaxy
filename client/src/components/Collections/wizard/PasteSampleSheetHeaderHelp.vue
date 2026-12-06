<script setup lang="ts">
import { faCopy } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";

import { copy } from "@/utils/clipboard";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GButton from "@/components/BaseComponents/GButton.vue";

const props = defineProps<{
    header: string[];
    error?: string;
}>();

function copyHeader() {
    copy(props.header.join("\t"), "Header row copied to clipboard.");
}
</script>

<template>
    <div class="paste-sample-sheet-header-help">
        <p class="mb-1">
            Paste one URI per line, or a table copied from a spreadsheet. A table that starts with a header row is read
            like an uploaded workbook, with its columns in this order:
            <code data-description="sample sheet paste header">{{ header.join(" | ") }}</code>
        </p>
        <GButton size="small" data-description="copy sample sheet paste header" @click="copyHeader">
            <FontAwesomeIcon :icon="faCopy" fixed-width />
            Copy header row
        </GButton>
        <GAlert v-if="error" class="mt-2" variant="danger" show data-description="sample sheet paste error">
            {{ error }}
        </GAlert>
    </div>
</template>
