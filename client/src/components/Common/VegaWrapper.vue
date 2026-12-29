<template>
    <div ref="outerContainer" :style="fillWidth ? 'overflow: hidden' : undefined">
        <GAlert v-if="errorMessage" class="p-2" variant="danger" show>
            {{ errorMessage }}
        </GAlert>
        <div ref="chartContainer" :class="fillWidth && 'w-100'" />
    </div>
</template>

<script setup lang="ts">
import { useResizeObserver } from "@vueuse/core";
import type { View } from "vega";
import embed, { type VisualizationSpec } from "vega-embed";
import { nextTick, onBeforeUnmount, onMounted, ref, toRaw, watch } from "vue";

import { localize } from "@/utils/localization";

import GAlert from "@/components/BaseComponents/GAlert.vue";

export interface VisSpec {
    spec: VisualizationSpec;
    fillWidth?: boolean;
}

const props = withDefaults(defineProps<VisSpec>(), {
    fillWidth: true,
});

const emit = defineEmits<{
    (e: "new-view", view: View): void;
}>();

const outerContainer = ref<HTMLDivElement | null>(null);
const chartContainer = ref<HTMLDivElement | null>(null);
const errorMessage = ref<string>("");

let vegaView: View | null = null;

async function embedChart() {
    try {
        await nextTick();
        if (vegaView) {
            vegaView.finalize();
        }
        const container = chartContainer.value;
        if (container !== null) {
            const result = await embed(container, toRaw(props.spec), { renderer: "svg" });
            vegaView = result.view;
            // vega-embed's actions menu opens from a bare icon
            container.querySelector("summary")?.setAttribute("aria-label", localize("Chart actions"));
            emit("new-view", vegaView);
        }
        errorMessage.value = "";
    } catch (e: any) {
        errorMessage.value = String(e);
    }
}

watch(props, embedChart, { deep: true });

useResizeObserver(outerContainer, () => {
    if (props.fillWidth && vegaView && outerContainer.value) {
        vegaView.width(outerContainer.value.clientWidth).runAsync();
    }
});

onMounted(() => embedChart());

// Cleanup the chart when the component is unmounted
onBeforeUnmount(() => {
    if (vegaView) {
        vegaView.finalize();
    }
});
</script>
