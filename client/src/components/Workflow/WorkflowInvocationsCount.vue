<script setup lang="ts">
import { faList } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed } from "vue";

import type { StoredWorkflowDetailed } from "@/api/workflows";
import { useInvocationStore } from "@/stores/invocationStore";
import localize from "@/utils/localization";

import LoadingSpan from "../LoadingSpan.vue";
import GBadge from "@/components/BaseComponents/GBadge.vue";

interface Props {
    workflow: StoredWorkflowDetailed;
}

const props = defineProps<Props>();

const invocationStore = useInvocationStore();

const count = computed(() => invocationStore.getInvocationCountByWorkflowId(props.workflow.id));
</script>

<template>
    <div class="workflow-invocations-count d-flex align-items-center flex-gapx-1">
        <GBadge v-if="count === null" pill>
            <LoadingSpan message="workflow runs:" />
        </GBadge>

        <GBadge v-else-if="count === 0" pill>
            <FontAwesomeIcon :icon="faList" fixed-width />
            <span>never run</span>
        </GBadge>

        <GBadge
            v-else-if="count > 0"
            v-g-tooltip.hover
            pill
            variant="outline-primary"
            :title="localize('View workflow invocations')"
            :to="`/workflows/${props.workflow.id}/invocations`">
            <FontAwesomeIcon :icon="faList" fixed-width />

            <span>
                workflow runs:
                {{ count }}
            </span>
        </GBadge>
    </div>
</template>
