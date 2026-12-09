<script setup lang="ts">
import { computed } from "vue";

import type { TableField } from "@/components/Common/GTable.types";
import { DESCRIPTION_FIELD, NAME_FIELD, TEMPLATE_FIELD, TYPE_FIELD } from "@/components/ConfigTemplates/fields";
import { useInstanceTesting } from "@/components/ConfigTemplates/useConfigurationTesting";
import { useFiltering } from "@/components/ConfigTemplates/useInstanceFiltering";
import { useEventTargetInstancesStore } from "@/stores/eventTargetInstancesStore";

import GAlert from "@/components/BaseComponents/GAlert.vue";
import GTable from "@/components/Common/GTable.vue";
import ManageIndexHeader from "@/components/ConfigTemplates/ManageIndexHeader.vue";
import EventTargetTypeSpan from "@/components/EventTargets/EventTargetTypeSpan.vue";
import InstanceDropdown from "@/components/EventTargets/Instances/InstanceDropdown.vue";
import TemplateSummarySpan from "@/components/EventTargets/Templates/TemplateSummarySpan.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const eventTargetInstancesStore = useEventTargetInstancesStore();

interface Props {
    message?: string;
}

defineProps<Props>();

const fields: TableField[] = [NAME_FIELD, DESCRIPTION_FIELD, TYPE_FIELD, TEMPLATE_FIELD];

const allItems = computed(() => eventTargetInstancesStore.getInstances);
const { activeInstances } = useFiltering(allItems);
const loading = computed(() => eventTargetInstancesStore.loading);
eventTargetInstancesStore.fetchInstances();

function reload() {
    eventTargetInstancesStore.fetchInstances();
}

const testInstanceUrl = "/api/event_target_instances/{uuid}/test";

const { ConfigurationTestSummaryModal, showTestResults, testResults, test, testingError } =
    useInstanceTesting(testInstanceUrl);
</script>

<template>
    <div>
        <ConfigurationTestSummaryModal
            :model-value="showTestResults"
            :error="testingError"
            :test-results="testResults"
            @update:model-value="(v: boolean) => (showTestResults = v)" />

        <ManageIndexHeader header="My Event Targets" :message="message" create-route="/event_target_instances/create" />

        <GTable
            id="user-event-targets-index"
            caption-top
            fixed
            hover
            show-empty
            striped
            :fields="fields"
            :items="activeInstances">
            <template v-slot:empty>
                <LoadingSpan v-if="loading" message="Loading your user's event target instances" />
                <GAlert v-else id="no-event-target-instances" variant="info" show>
                    No event target instances found for your users, click the create button to configure a new one.
                </GAlert>
            </template>

            <template v-slot:cell(name)="{ item }">
                <InstanceDropdown :event-target="item" @entryRemoved="reload" @test="test(item)" />
            </template>

            <template v-slot:cell(type)="{ item }">
                <EventTargetTypeSpan :type="item.type" />
            </template>

            <template v-slot:cell(template)="{ item }">
                <TemplateSummarySpan :template-version="item.template_version ?? 0" :template-id="item.template_id" />
            </template>
        </GTable>
    </div>
</template>
