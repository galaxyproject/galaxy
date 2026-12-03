<script setup lang="ts">
import { computed, ref, watch } from "vue";

import { GalaxyApi } from "@/api";
import type { InvocationMessage, StepJobSummary, WorkflowInvocationElementView } from "@/api/invocations";
import type { WorkflowStepTyped } from "@/api/workflows";
import { useConfig } from "@/composables/config";
import { stepJobSummaryLookup, useInvocationGraph } from "@/composables/useInvocationGraph";
import { useWorkflowInstance } from "@/composables/useWorkflowInstance";
import { errorMessageAsString } from "@/utils/simple-error";

import { isWorkflowInput } from "../Workflow/constants";
import { errorCount } from "./util";

import EmailReportForm from "../Common/EmailReportForm.vue";
import InvocationMessageView from "./InvocationMessage.vue";
import WorkflowInvocationStep from "./WorkflowInvocationStep.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import ExternalLink from "@/components/ExternalLink.vue";

const props = defineProps<{
    invocationId: string;
    stepsJobsSummary: StepJobSummary[];
    invocation: WorkflowInvocationElementView;
    invocationMessages: InvocationMessage[];
}>();

const { config, isConfigLoaded } = useConfig();

const { workflow } = useWorkflowInstance(props.invocation.workflow_id);

const { steps, loadInvocationGraph } = useInvocationGraph(
    computed(() => props.invocation),
    computed(() => props.stepsJobsSummary),
    computed(() => workflow.value?.id),
    computed(() => workflow.value?.version),
);

const stepsError = ref("");

watch(
    () => workflow.value?.id,
    async (newVal) => {
        if (newVal) {
            try {
                await loadInvocationGraph(false);
                stepsError.value = "";
            } catch (e) {
                stepsError.value = errorMessageAsString(e);
            }
        }
    },
    { immediate: true },
);

const stepsWithErrors = computed(() => {
    if (steps.value) {
        const findStepJobSummary = stepJobSummaryLookup(props.stepsJobsSummary);
        const invocationSteps = new Map(props.invocation.steps.map((step) => [step.order_index, step]));
        return Object.entries(steps.value)
            .filter(([index, step]) => {
                if (!isWorkflowInput(step.type)) {
                    const invocationStep = invocationSteps.get(Number(index));
                    const invocationStepSummary = invocationStep && findStepJobSummary(invocationStep);
                    if (invocationStepSummary) {
                        return errorCount(invocationStepSummary) > 0;
                    }
                }
                return false;
            })
            .map(([_, step]) => step as unknown as WorkflowStepTyped);
    }
    return [];
});

async function submit(message: string): Promise<string[][] | undefined> {
    const { data, error } = await GalaxyApi().POST("/api/invocations/{invocation_id}/error", {
        params: {
            path: { invocation_id: props.invocation.id },
        },
        body: {
            invocation_id: props.invocation.id,
            message: message,
            // Not including the "email" key here, the backend endpoint will automatically use the current user's email.
        },
    });

    if (error) {
        // just pass the error message to the child component which already handles that
        return [[errorMessageAsString(error), "danger"]];
    }

    if (data?.messages?.length) {
        return data.messages;
    }

    return [["Your email has been sent successfully. Thank you for your report.", "success"]];
}
</script>

<template>
    <div>
        <h3 class="h-lg mt-2">Debug Workflow Run</h3>

        <p>
            <span v-localize>
                You can use the following information to troubleshoot any issues, and then report any concerns via the
                form below.
            </span>
        </p>

        <div v-if="props.invocationMessages.length">
            <h4 class="mb-3 h-md">Invocation Messages</h4>

            <p>
                <span v-localize>
                    The workflow invocation produced the following message{{
                        props.invocationMessages.length > 1 ? "s" : ""
                    }}:
                </span>
            </p>

            <InvocationMessageView
                v-for="message in props.invocationMessages"
                :key="message.reason"
                :invocation-message="message"
                :invocation="props.invocation" />
        </div>

        <GAlert v-if="stepsError" variant="warning">
            <span v-localize>Steps with errors could not be loaded:</span>
            {{ stepsError }}
        </GAlert>
        <div v-else-if="steps && stepsWithErrors.length">
            <h4 class="mb-3 h-md">Steps with Errors</h4>

            <p>
                <span v-localize>
                    The following step{{ stepsWithErrors.length > 1 ? "s have" : " has" }} at least one failed job. You
                    can review {{ stepsWithErrors.length > 1 ? "each step" : "the step" }} for details.
                </span>
            </p>

            <div v-for="step in stepsWithErrors" :key="step.id">
                <WorkflowInvocationStep
                    :data-index="step.id"
                    :invocation="props.invocation"
                    :workflow-step="step"
                    :graph-step="steps[step.id]"
                    :expanded="undefined" />
            </div>
        </div>

        <EmailReportForm
            v-if="isConfigLoaded && config.enable_user_invocation_error_reports"
            class="mt-3"
            require-login
            :submit="submit" />
        <p v-else-if="isConfigLoaded" class="mt-3" data-description="error-reporting-disabled">
            <span v-localize>
                Error reporting is not configured for this Galaxy instance. Please contact the instance administrators
                for assistance.
            </span>
            <ExternalLink v-if="config.support_url" :href="config.support_url">
                <span v-localize>Get Support</span>
            </ExternalLink>
        </p>
    </div>
</template>
