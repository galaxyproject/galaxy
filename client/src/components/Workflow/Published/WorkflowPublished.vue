<script setup lang="ts">
import { faSpinner } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { until } from "@vueuse/core";
import { BCard } from "bootstrap-vue";
import { computed, nextTick, onMounted, ref, watch } from "vue";

import { getWorkflowInfo, type StoredWorkflowDetailed } from "@/api/workflows";
import { fromSimple } from "@/components/Workflow/Editor/modules/model";
import { getWorkflowFull } from "@/components/Workflow/workflows.services";
import { useDatatypesMapper } from "@/composables/datatypesMapper";
import { useCompactShell } from "@/composables/useCompactShell";
import { provideScopedWorkflowStores } from "@/composables/workflowStores";
import type { Steps } from "@/stores/workflowStepStore";
import { assertDefined } from "@/utils/assertions";
import { errorMessageAsString } from "@/utils/simple-error";

import ActivityBar from "@/components/ActivityBar/ActivityBar.vue";
import GAlert from "@/components/BaseComponents/GAlert.vue";
import Heading from "@/components/Common/Heading.vue";
import WorkflowGraph from "@/components/Workflow/Editor/WorkflowGraph.vue";
import WorkflowInformation from "@/components/Workflow/Published/WorkflowInformation.vue";
import WorkflowPublishedButtons from "@/components/Workflow/Published/WorkflowPublishedButtons.vue";

interface Props {
    id: string;
    version?: number;
    zoom?: number;
    embed?: boolean;
    initialX?: number;
    initialY?: number;
    quickView?: boolean;
    showAbout?: boolean;
    showHeading?: boolean;
    showMinimap?: boolean;
    showButtons?: boolean;
    showZoomControls?: boolean;
}

const props = withDefaults(defineProps<Props>(), {
    version: undefined,
    zoom: 0.75,
    embed: false,
    initialX: -20,
    initialY: -20,
    quickView: false,
    showAbout: true,
    showHeading: true,
    showMinimap: true,
    showButtons: true,
    showZoomControls: true,
});

const { datatypesMapper } = useDatatypesMapper();

const showActivityBar = computed(() => !props.embed && !props.quickView);
const { isCompact } = useCompactShell();

const { stateStore } = provideScopedWorkflowStores(props.id);

const loading = ref(true);
const errorMessage = ref("");
const workflowInfo = ref<StoredWorkflowDetailed>();
const workflow = ref<StoredWorkflowDetailed | null>(null);

const hasError = computed(() => !!errorMessage.value);

const initialPosition = computed(() => ({
    x: -props.initialX * props.zoom,
    y: -props.initialY * props.zoom,
}));

/** Workflow steps force typed as `Steps` from the `workflowStepStore` */
const workflowSteps = computed(() => (workflow.value?.steps as unknown as Steps) ?? []);

const showHeader = computed(() => props.showHeading || props.showButtons);

async function load() {
    errorMessage.value = "";

    try {
        const [workflowInfoData, fullWorkflow] = await Promise.all([
            getWorkflowInfo(props.id, props.version),
            getWorkflowFull(props.id, props.version),
        ]);

        assertDefined(workflowInfoData.name);

        workflowInfo.value = workflowInfoData;
        workflow.value = fullWorkflow;

        fromSimple(props.id, fullWorkflow);
    } catch (e) {
        errorMessage.value = errorMessageAsString(e);
    } finally {
        loading.value = false;
    }
}

watch(
    () => props.zoom,
    () => (stateStore.scale = props.zoom),
    { immediate: true },
);

const workflowGraph = ref<InstanceType<typeof WorkflowGraph> | null>(null);

onMounted(async () => {
    await load();
    await until(workflow).toBeTruthy();
    await nextTick();

    // @ts-ignore: TS2339 component method not exposed in template ref type
    workflowGraph.value?.fitWorkflow(0.25, 1.5, 20.0);
});

defineExpose({
    workflow,
    workflowInfo,
});
</script>

<template>
    <div id="columns" class="workflow-published" :class="{ 'compact-shell': isCompact && showActivityBar }">
        <ActivityBar v-if="showActivityBar" />

        <div id="center" class="container-root" :class="{ 'p-3': !props.quickView }">
            <div v-if="loading">
                <Heading h1 separator size="lg">
                    <FontAwesomeIcon :icon="faSpinner" spin />
                    Loading Workflow
                </Heading>
            </div>
            <div v-else-if="hasError">
                <Heading h1 separator size="lg"> Failed to load published Workflow </Heading>

                <GAlert show variant="danger">
                    {{ errorMessage }}
                </GAlert>
            </div>
            <div v-else-if="workflowInfo" class="published-workflow" :class="{ 'has-header': showHeader }">
                <div v-if="showHeader" class="workflow-header">
                    <Heading v-if="props.showHeading" h1 separator inline size="lg" class="flex-grow-1 mb-0">
                        <span v-if="props.showAbout"> Workflow Preview </span>
                        <span v-else> {{ workflowInfo.name }} </span>
                    </Heading>

                    <WorkflowPublishedButtons
                        v-if="props.showButtons"
                        :id="props.id"
                        :embed="props.embed"
                        :workflow-info="workflowInfo" />
                </div>

                <BCard class="workflow-preview" :class="{ 'only-preview': !props.showAbout }">
                    <WorkflowGraph
                        v-if="workflow && datatypesMapper"
                        ref="workflowGraph"
                        :steps="workflowSteps"
                        :datatypes-mapper="datatypesMapper"
                        :initial-position="initialPosition"
                        :show-minimap="props.showMinimap"
                        :show-zoom-controls="props.showZoomControls"
                        readonly />
                </BCard>

                <WorkflowInformation
                    v-if="props.showAbout && workflowInfo"
                    class="workflow-information-container"
                    :workflow-info="workflowInfo"
                    :embedded="props.embed" />
            </div>
        </div>
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";

.workflow-published {
    display: flex;
    height: 100%;

    .container-root {
        container-type: inline-size;
        width: 100%;
        height: 100%;
        min-height: 0;
        overflow: auto;
    }

    .published-workflow {
        display: grid;
        gap: 0.5rem 1rem;
        grid-template-columns: minmax(0, 1fr) minmax(18rem, 30%);
        grid-template-rows: minmax(0, 1fr);

        height: 100%;
        min-height: 0;

        &.has-header {
            grid-template-rows: auto minmax(0, 1fr);
        }

        .workflow-header {
            grid-column: 1 / -1;

            display: flex;
            align-items: center;
            gap: 1rem;
            justify-content: flex-end;
        }

        .workflow-preview {
            grid-column: 1;
            min-height: 0;

            &.only-preview {
                grid-column: 1 / -1;
            }

            &:deep(.card-body) {
                height: 100%;
                min-height: 0;
            }
        }

        &:deep(.workflow-information-container) {
            height: 100%;
            max-width: 500px;
            align-self: stretch;
            overflow: auto;
        }
    }

    @container (max-width: 900px) {
        .published-workflow {
            height: unset;
            grid-template-columns: minmax(0, 1fr);
            grid-template-rows: auto auto auto;

            .workflow-preview {
                grid-column: 1;
                height: 450px;
            }

            &:deep(.workflow-information-container) {
                max-width: unset;
                height: unset;
            }

            .workflow-information-container {
                grid-column: 1;
            }
        }
    }

    .view-button {
        --fa-secondary-color: #{$brand-toggle};
        --fa-secondary-opacity: 1;
    }
}
</style>
