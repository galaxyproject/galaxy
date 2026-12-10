<script lang="ts" setup>
import { computed, toRef } from "vue";

import type { EventTargetTemplateSummary, UserEventTargetModel } from "@/api/eventTargets";
import { useConfigurationTemplateCreation } from "@/components/ConfigTemplates/useConfigurationTesting";

const createUrl = "/api/event_target_instances";
const createTestUrl = "/api/event_target_instances/test";

interface CreateFormProps {
    template: EventTargetTemplateSummary;
    uuid?: string;
}
const props = defineProps<CreateFormProps>();
const title = computed(() => `Create a ${props.template.name} Event Target`);

const emit = defineEmits<{
    (e: "created", eventTarget: UserEventTargetModel): void;
}>();

const { ActionSummary, error, inputs, InstanceForm, onSubmit, submitTitle, loadingMessage, testRunning, testResults } =
    useConfigurationTemplateCreation(
        "event target",
        toRef(props, "template"),
        toRef(props, "uuid"),
        createTestUrl,
        createUrl,
        (eventTarget: UserEventTargetModel) => emit("created", eventTarget),
    );
</script>
<template>
    <div id="create-event-target-landing">
        <ActionSummary
            error-data-description="event-target-creation-error"
            :test-results="testResults"
            :error="error" />
        <InstanceForm
            :inputs="inputs"
            :title="title"
            :submit-title="submitTitle"
            :loading-message="loadingMessage"
            :busy="testRunning"
            @onSubmit="onSubmit" />
    </div>
</template>
