<script setup lang="ts">
import { computed, onMounted } from "vue";

import { EventTargetsValidFilters, templateTypes } from "@/api/eventTargets";
import { useEventTargetTemplatesStore } from "@/stores/eventTargetTemplatesStore";
import { useUserStore } from "@/stores/userStore";

import SourceOptionsList from "@/components/ConfigTemplates/SourceOptionsList.vue";

const breadcrumbItems = [
    { title: "User Preferences", to: "/user" },
    { title: "My Event Targets", to: "/event_target_instances/index" },
    { title: "Create New" },
];

const userStore = useUserStore();
const eventTargetTemplatesStore = useEventTargetTemplatesStore();

const currentListView = computed(() => userStore.currentListViewPreferences.eventTargetOptions || "grid");
const templates = computed(() => eventTargetTemplatesStore.latestTemplates);

onMounted(() => {
    eventTargetTemplatesStore.ensureTemplates();
});
</script>

<template>
    <SourceOptionsList
        title="event target option"
        list-id="eventTargetOptions"
        :loading="eventTargetTemplatesStore.loading"
        :grid-view="currentListView === 'grid'"
        route-path="event_target_templates"
        :breadcrumb-items="breadcrumbItems"
        :option-types="templateTypes"
        :valid-filters="EventTargetsValidFilters"
        :templates="templates" />
</template>
