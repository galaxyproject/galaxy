<script setup lang="ts">
import { computed } from "vue";

import type { EventTargetTypes } from "@/api/eventTargets";
import { templateTypes } from "@/api/eventTargets";

interface Props {
    type: EventTargetTypes;
}

const props = defineProps<Props>();
const title = computed<string>(() => templateTypes[props.type]?.message ?? "");
</script>

<template>
    <span v-g-tooltip.hover class="event-target-type" :title="title">{{ type }}</span>
</template>
