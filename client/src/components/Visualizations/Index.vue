<template>
    <div class="visualizations-list">
        <DisplayApplications v-if="datasetId" :dataset-id="datasetId" />
        <VisualizationPanel :dataset-id="datasetId" />
    </div>
</template>

<script setup lang="ts">
import DisplayApplications from "./DisplayApplications.vue";
import VisualizationPanel from "@/components/Visualizations/VisualizationPanel.vue";

defineProps<{
    datasetId: string;
}>();
</script>

<style scoped>
.visualizations-list {
    display: flex;
    flex: 1 1 auto;
    flex-direction: column;
    min-height: 0;
}
</style>
