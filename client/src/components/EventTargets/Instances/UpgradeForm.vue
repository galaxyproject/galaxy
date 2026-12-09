<script setup lang="ts">
import { computed, toRef } from "vue";

import type { EventTargetTemplateSummary, UserEventTargetModel } from "@/api/eventTargets";
import { useConfigurationTemplateUpgrade } from "@/components/ConfigTemplates/useConfigurationTesting";

import { useInstanceRouting } from "./routing";

const editTestUrl = "/api/event_target_instances/{uuid}/test";
const editUrl = "/api/event_target_instances/{uuid}";

interface Props {
    instance: UserEventTargetModel;
    latestTemplate: EventTargetTemplateSummary;
}

const props = defineProps<Props>();

const title = computed(() => `Upgrade Event Target ${props.instance.name}`);

const {
    error,
    ActionSummary,
    inputs,
    InstanceForm,
    loadingMessage,
    onForceSubmit,
    onSubmit,
    testRunning,
    testResults,
    showForceActionButton,
    submitTitle,
} = useConfigurationTemplateUpgrade(
    "event target",
    toRef(props, "instance"),
    toRef(props, "latestTemplate"),
    editTestUrl,
    editUrl,
    useInstanceRouting,
);
</script>
<template>
    <div>
        <ActionSummary error-data-description="event-target-upgrade-error" :test-results="testResults" :error="error" />
        <InstanceForm
            :inputs="inputs"
            :title="title"
            :submit-title="submitTitle"
            :loading-message="loadingMessage"
            :busy="testRunning"
            :show-force-action-button="showForceActionButton"
            @onForceSubmit="onForceSubmit"
            @onSubmit="onSubmit" />
    </div>
</template>
