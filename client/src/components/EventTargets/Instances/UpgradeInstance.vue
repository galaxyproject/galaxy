<script setup lang="ts">
import { computed, ref } from "vue";

import { useEventTargetTemplatesStore } from "@/stores/eventTargetTemplatesStore";

import { useInstanceAndTemplate } from "./instance";

import UpgradeForm from "./UpgradeForm.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

interface Props {
    instanceId: string;
}

const props = defineProps<Props>();
const { instance } = useInstanceAndTemplate(ref(props.instanceId));

const eventTargetTemplatesStore = useEventTargetTemplatesStore();

const latestTemplate = computed(
    () => instance.value && eventTargetTemplatesStore.getLatestTemplate(instance.value?.template_id),
);
</script>
<template>
    <LoadingSpan v-if="!instance || !latestTemplate" message="Loading event target instance and templates" />
    <UpgradeForm v-else :instance="instance" :latest-template="latestTemplate" />
</template>
