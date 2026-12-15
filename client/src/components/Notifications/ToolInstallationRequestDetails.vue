<script setup lang="ts">
import { computed, ref, watch } from "vue";

import type { ToolInstallationRequestNotificationContent } from "@/api/notifications";
import { getWorkflowInfo } from "@/api/workflows";
import { toolLabel, toolRepositoryLabel } from "@/components/Notifications/toolInstallationRequest";

import GButton from "@/components/BaseComponents/GButton.vue";
import GLink from "@/components/BaseComponents/GLink.vue";

const props = defineProps<{
    content: ToolInstallationRequestNotificationContent;
}>();

/** Tools listed before the rest are folded behind a "Show all" button. */
const COLLAPSED_TOOL_COUNT = 5;

const showAllTools = ref(false);

/** Fold the list only when that hides more than one tool, or the button would take the space it saves. */
const collapsible = computed(() => props.content.tools.length > COLLAPSED_TOOL_COUNT + 1);

/** Name of the requested workflow; until it loads, or if it cannot be loaded, the link shows the workflow id. */
const workflowName = ref<string>();

watch(
    () => props.content.workflow_id,
    async (workflowId) => {
        workflowName.value = undefined;
        if (!workflowId) {
            return;
        }
        try {
            const workflow = await getWorkflowInfo(workflowId);
            if (props.content.workflow_id === workflowId) {
                workflowName.value = workflow.name;
            }
        } catch {
            // A deleted or no longer accessible workflow is still identified by its id.
        }
    },
    { immediate: true },
);

const visibleTools = computed(() =>
    collapsible.value && !showAllTools.value ? props.content.tools.slice(0, COLLAPSED_TOOL_COUNT) : props.content.tools,
);
</script>

<template>
    <div class="tool-request-details">
        <p
            v-if="props.content.requester_email || props.content.workflow_id"
            class="tool-request-summary mb-1 text-break">
            <template v-if="props.content.requester_email">
                Requested by
                <GLink :href="`mailto:${props.content.requester_email}`">{{ props.content.requester_email }}</GLink>
            </template>
            <template v-if="props.content.workflow_id">
                {{ props.content.requester_email ? " for workflow " : "For workflow "
                }}<RouterLink :to="`/workflows/run?id=${props.content.workflow_id}`">{{
                    workflowName || props.content.workflow_id
                }}</RouterLink>
            </template>
        </p>
        <ul class="tool-request-tools list-unstyled mb-0">
            <li v-for="(tool, index) in visibleTools" :key="index" class="tool-request-tool">
                <div class="d-flex align-items-baseline">
                    <span class="tool-request-tool-name text-truncate" :title="toolLabel(tool)">{{
                        toolLabel(tool)
                    }}</span>
                    <span
                        v-if="tool.requested_version"
                        class="tool-request-tool-version text-muted text-truncate ml-1"
                        :title="tool.requested_version"
                        >{{ tool.requested_version }}</span
                    >
                </div>
                <div
                    v-if="toolRepositoryLabel(tool)"
                    class="tool-request-tool-repository small text-muted text-truncate"
                    :title="tool.tool_shed_id ?? undefined">
                    {{ toolRepositoryLabel(tool) }}
                </div>
                <div
                    v-if="tool.tool_url && toolLabel(tool) !== tool.tool_url"
                    class="tool-request-tool-url small text-muted text-truncate"
                    :title="tool.tool_url">
                    {{ tool.tool_url }}
                </div>
                <div v-if="tool.scientific_domain" class="small">
                    <strong>Scientific domain:</strong> {{ tool.scientific_domain }}
                </div>
                <div v-if="tool.description" class="tool-request-tool-description small preserve-lines">
                    {{ tool.description }}
                </div>
            </li>
        </ul>
        <GButton
            v-if="collapsible"
            class="tool-request-toggle p-0"
            size="small"
            color="blue"
            transparent
            @click="showAllTools = !showAllTools">
            {{ showAllTools ? "Show fewer tools" : `Show all ${props.content.tools.length} tools` }}
        </GButton>
        <p v-if="props.content.additional_remarks" class="tool-request-remarks mt-1 mb-0">
            <strong>Remarks:</strong>
            <span class="preserve-lines">{{ props.content.additional_remarks }}</span>
        </p>
    </div>
</template>

<style scoped lang="scss">
.tool-request-tool + .tool-request-tool {
    margin-top: 0.25rem;
}

.tool-request-tool-name {
    font-weight: bold;
    min-width: 0;
}

.tool-request-tool-version {
    flex-shrink: 0;
    max-width: 50%;
}
</style>
