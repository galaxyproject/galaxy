<script lang="ts" setup>
import type { EventTargetTemplateSummary } from "@/api/eventTargets";

import TemplateSummary from "./TemplateSummary.vue";
import TemplateSummaryPopover from "@/components/ConfigTemplates/TemplateSummaryPopover.vue";

interface Props {
    target: string;
    template: EventTargetTemplateSummary;
}

defineProps<Props>();
</script>

<template>
    <TemplateSummaryPopover :target="target" :template="template">
        <TemplateSummary :template="template" />
    </TemplateSummaryPopover>
</template>
