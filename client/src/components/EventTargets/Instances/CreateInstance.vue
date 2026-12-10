<script setup lang="ts">
import { computed } from "vue";

import type { UserEventTargetModel } from "@/api/eventTargets";
import { useEventTargetTemplatesStore } from "@/stores/eventTargetTemplatesStore";

import { useInstanceRouting } from "./routing";

import BreadcrumbHeading from "@/components/Common/BreadcrumbHeading.vue";
import CreateForm from "@/components/EventTargets/Instances/CreateForm.vue";

interface Props {
    templateId: string;
    uuid?: string;
}

const eventTargetTemplatesStore = useEventTargetTemplatesStore();
eventTargetTemplatesStore.fetchTemplates();

const { goToIndex } = useInstanceRouting();

const props = defineProps<Props>();

const breadcrumbItems = computed(() => [
    { title: "User Preferences", to: "/user" },
    { title: "My Event Targets", to: "/event_target_instances/index" },
    { title: "Create New", to: "/event_target_instances/create" },
    { title: template.value?.name || "Option" },
]);

const template = computed(() => eventTargetTemplatesStore.getLatestTemplate(props.templateId));

function onCreated(eventTarget: UserEventTargetModel) {
    const message = `Created event target ${eventTarget.name}`;

    goToIndex({ message });
}
</script>

<template>
    <div>
        <div class="d-flex">
            <BreadcrumbHeading :items="breadcrumbItems" />
        </div>

        <CreateForm v-if="template" :uuid="uuid" :template="template" @created="onCreated" />
    </div>
</template>
