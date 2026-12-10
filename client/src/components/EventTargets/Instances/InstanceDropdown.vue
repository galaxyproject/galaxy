<script setup lang="ts">
import { computed } from "vue";

import { GalaxyApi } from "@/api";
import type { UserEventTargetModel } from "@/api/eventTargets";
import { Toast } from "@/composables/toast";
import { useEventTargetTemplatesStore } from "@/stores/eventTargetTemplatesStore";
import { errorMessageAsString } from "@/utils/simple-error";

import InstanceDropdown from "@/components/ConfigTemplates/InstanceDropdown.vue";

const eventTargetTemplatesStore = useEventTargetTemplatesStore();

interface Props {
    eventTarget: UserEventTargetModel;
}

const props = defineProps<Props>();
const routeEdit = computed(() => `/event_target_instances/${props.eventTarget.uuid}/edit`);
const routeUpgrade = computed(() => `/event_target_instances/${props.eventTarget.uuid}/upgrade`);
const isUpgradable = computed(() =>
    eventTargetTemplatesStore.canUpgrade(props.eventTarget.template_id, props.eventTarget.template_version),
);

async function onRemove() {
    const { error } = await GalaxyApi().PUT("/api/event_target_instances/{uuid}", {
        params: { path: { uuid: props.eventTarget.uuid } },
        body: {
            hidden: true,
        },
    });

    if (error) {
        Toast.error(errorMessageAsString(error, "Failed to remove instance."), "Failed to remove instance");
        return;
    }

    emit("entryRemoved");
}

const emit = defineEmits<{
    (e: "entryRemoved"): void;
    (e: "test"): void;
}>();
</script>

<template>
    <InstanceDropdown
        prefix="event-target"
        :name="eventTarget.name || ''"
        :is-upgradable="isUpgradable"
        :route-upgrade="routeUpgrade"
        :route-edit="routeEdit"
        @test="emit('test')"
        @remove="onRemove" />
</template>
