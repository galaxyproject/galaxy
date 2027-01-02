<script setup lang="ts">
import { faChevronDown, faChevronUp } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { storeToRefs } from "pinia";
import { computed } from "vue";

import { useWorkflowStores } from "@/composables/workflowStores";

import { activateTool, isToolPressed, modeTools, optionComponents, toolGroups, toolTitle } from "./toolRegistry";
import { useToolLogic } from "./useToolLogic";
import { useToolShortcuts } from "./useToolShortcuts";

import SelectionOptions from "./SelectionOptions.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";

const stores = useWorkflowStores();
const { toolbarStore } = stores;

const { toolbarVisible } = storeToRefs(toolbarStore);

useToolShortcuts(stores);
useToolLogic(stores);

const toggleVisibilityButtonTitle = computed(() => (toolbarVisible.value ? "hide Toolbar" : "show Toolbar"));

const activeOptions = computed(() => modeTools.find((tool) => tool.name === toolbarStore.currentTool)?.options);
</script>

<template>
    <div class="workflow-editor-toolbar">
        <div class="tools">
            <template v-if="toolbarVisible">
                <GButtonGroup v-for="(group, index) in toolGroups" :key="index" vertical>
                    <GButton
                        v-for="tool in group"
                        :key="tool.name"
                        tooltip
                        tooltip-placement="right"
                        outline
                        color="blue"
                        class="button"
                        :data-tool="tool.name"
                        :title="toolTitle(tool, stores)"
                        :pressed="isToolPressed(tool, stores)"
                        @click="activateTool(tool, stores)">
                        <FontAwesomeIcon v-if="'iconName' in tool.icon" :icon="tool.icon" size="lg" />
                        <component :is="tool.icon" v-else />
                    </GButton>
                </GButtonGroup>
            </template>

            <GButton
                tooltip
                tooltip-placement="right"
                outline
                color="blue"
                class="toggle-visibility-button"
                :title="toggleVisibilityButtonTitle"
                @click="toolbarVisible = !toolbarVisible">
                <FontAwesomeIcon v-if="toolbarVisible" :icon="faChevronUp" />
                <FontAwesomeIcon v-else :icon="faChevronDown" />
            </GButton>
        </div>
        <div v-if="toolbarVisible" class="options">
            <SelectionOptions />
            <component :is="optionComponents[option]" v-for="option in activeOptions" :key="option" />
        </div>
    </div>
</template>

<style scoped lang="scss">
.workflow-editor-toolbar {
    position: absolute;
    top: 0;
    left: 0;
    z-index: 2000;
    pointer-events: none;
    display: flex;
    width: 100%;

    .tools {
        display: flex;
        flex-direction: column;
        padding: 0.25rem;
        gap: 0.25rem;
        pointer-events: auto;

        .button {
            padding: 0;
            display: grid;
            place-items: center;
            height: 2.25rem;
            width: 2.25rem;
        }
    }

    .toggle-visibility-button {
        height: 1.5rem;
        display: grid;
        place-items: center;
        padding: 0;
        width: 2.25rem;
    }

    .options {
        display: flex;
        height: 3rem;
        padding: 0.25rem;
        gap: 1rem;
        pointer-events: auto;
    }
}
</style>
