<script setup lang="ts">
import { computed } from "vue";

import { GalaxyApi } from "@/api";
import type { EventTargetTemplateSummary, UserEventTargetModel } from "@/api/eventTargets";
import { rethrowSimple } from "@/utils/simple-error";

import EditSecretsForm from "@/components/ConfigTemplates/EditSecretsForm.vue";

interface Props {
    eventTarget: UserEventTargetModel;
    template: EventTargetTemplateSummary;
}
const props = defineProps<Props>();
const title = computed(() => `Update Event Target ${props.eventTarget?.name} Secrets`);

async function onUpdate(secretName: string, secretValue: string) {
    const { error } = await GalaxyApi().PUT("/api/event_target_instances/{uuid}", {
        params: { path: { uuid: props.eventTarget.uuid } },
        body: {
            secret_name: secretName,
            secret_value: secretValue,
        },
    });

    if (error) {
        rethrowSimple(error);
    }
}
</script>
<template>
    <EditSecretsForm :title="title" :template="template" @update="onUpdate" />
</template>
