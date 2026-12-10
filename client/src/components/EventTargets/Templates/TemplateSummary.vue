<script setup lang="ts">
import { computed } from "vue";

import type { EventTargetTemplateSummary } from "@/api/eventTargets";

import EventTargetTypeSpan from "@/components/EventTargets/EventTargetTypeSpan.vue";
import ConfigurationMarkdown from "@/components/ObjectStore/ConfigurationMarkdown.vue";

interface Props {
    template: EventTargetTemplateSummary;
}

const props = defineProps<Props>();
const eventTargetType = computed(() => props.template.type);
</script>

<template>
    <div>
        <div>This template produces event targets of type <EventTargetTypeSpan :type="eventTargetType" />.</div>
        <ConfigurationMarkdown :markdown="template.description || ''" :admin="true" />
    </div>
</template>
