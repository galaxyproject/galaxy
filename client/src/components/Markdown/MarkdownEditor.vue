<template>
    <div id="columns">
        <LoadingOverlay v-if="props.loading" />
        <div id="center" class="d-flex flex-column h-100 w-100">
            <div class="unified-panel-header" unselectable="on">
                <div class="unified-panel-header-inner">
                    <div
                        class="markdown-editor-title my-1"
                        :class="{ 'markdown-editor-title-repeated': mode === 'page' }">
                        {{ title }}
                    </div>
                    <div class="markdown-editor-actions">
                        <GButton
                            v-if="isCompact && editor === 'text' && !hideToolbox"
                            class="align-middle"
                            size="small"
                            outline
                            color="blue"
                            data-description="markdown insert button"
                            @click="textEditor?.openToolBox()">
                            <FontAwesomeIcon :icon="faPlus" />
                            Insert
                        </GButton>
                        <GRadioGroup
                            v-if="!hasLabels"
                            v-model="editor"
                            v-g-tooltip.hover.bottom
                            buttons
                            button-variant="outline-blue"
                            class="d-inline-block align-middle"
                            size="small"
                            :aria-label="localize('Editor mode')"
                            :options="editorOptions"
                            :title="localize('Editor mode')" />
                        <slot name="buttons" />
                        <GButton v-g-tooltip.hover.bottom title="Help" transparent icon-only @click="onHelp">
                            <FontAwesomeIcon :icon="faQuestion" />
                        </GButton>
                    </div>
                </div>
            </div>
            <div class="unified-panel-body">
                <TextEditor
                    v-if="editor === 'text'"
                    ref="textEditor"
                    :title="title"
                    :markdown-text="markdownText"
                    :steps="steps"
                    :mode="mode"
                    :hide-toolbox="hideToolbox"
                    @update="emit('update', $event)" />
                <CellEditor v-else :markdown-text="markdownText" :labels="labels" @update="emit('update', $event)" />
            </div>
        </div>
        <GModal
            v-model:show="showHelpModal"
            size="medium"
            fixed-height
            :title="mode === 'page' ? 'Markdown Help for Pages' : 'Markdown Help for Invocation Reports'">
            <MarkdownHelp :mode="mode" />
        </GModal>
    </div>
</template>

<script setup lang="ts">
import { faPlus, faQuestion } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { computed, ref } from "vue";

import { useCompactViewport } from "@/composables/useCompactViewport";
import localize from "@/utils/localization";

import type { DirectiveMode } from "./directives";
import type { WorkflowLabel } from "./Editor/types";

import GButton from "../BaseComponents/GButton.vue";
import GModal from "../BaseComponents/GModal.vue";
import GRadioGroup from "../BaseComponents/GRadioGroup.vue";
import CellEditor from "./Editor/CellEditor.vue";
import TextEditor from "./Editor/TextEditor.vue";
import LoadingOverlay from "@/components/Common/LoadingOverlay.vue";
import MarkdownHelp from "@/components/Markdown/MarkdownHelp.vue";

const props = defineProps<{
    markdownText: string;
    mode: DirectiveMode;
    labels?: Array<WorkflowLabel>;
    loading?: boolean;
    steps?: Record<string, any>;
    title: string;
    hideToolbox?: boolean;
}>();

const emit = defineEmits<{
    (e: "update", markdownText: string): void;
}>();

const showHelpModal = ref<boolean>(false);

// On a compact viewport the toolbox of the text editor covers the text, and this opens it.
const { isCompact } = useCompactViewport();
const textEditor = ref<InstanceType<typeof TextEditor> | null>(null);

const hasLabels = computed(() => props.labels !== undefined);

const editor = ref("text");
const editorOptions = ref([
    { text: "Editor", value: "editor" },
    { text: "Text", value: "text" },
]);

function onHelp() {
    showHelpModal.value = true;
}
</script>

<style scoped lang="scss">
@import "@/style/scss/_breakpoints.scss";

// A long title takes what the actions leave, on one line.
@include compact-viewport {
    .unified-panel-header .unified-panel-header-inner {
        display: flex;
        align-items: center;
        gap: 0.5rem;
        min-width: 0;
    }

    .markdown-editor-title {
        flex: 1 1 0;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
    }

    // A page shows its title in the toolbar above the editor.
    .markdown-editor-title-repeated {
        visibility: hidden;
    }

    .markdown-editor-actions {
        flex: none;
    }
}
</style>
