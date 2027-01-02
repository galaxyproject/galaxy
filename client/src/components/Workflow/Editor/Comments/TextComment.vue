<script setup lang="ts">
import { faTrashAlt } from "@fortawesome/free-regular-svg-icons";
import { faPalette } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import type { Position, UseElementBoundingReturn } from "@vueuse/core";
import purify from "dompurify";
import { computed, onMounted, reactive, ref, watch } from "vue";

import { textLarger, textSmaller } from "@/components/icons/galaxyIcons";
import { useFocusWithin } from "@/composables/useActiveElement";
import { useWorkflowStores } from "@/composables/workflowStores";
import type { TextWorkflowComment, WorkflowCommentColor } from "@/stores/workflowEditorCommentStore";

import { colors } from "./colors";
import { useResizable } from "./useResizable";
import { keepFocusOnButtonPress, selectAllText } from "./utilities";

import ColorSelector from "./ColorSelector.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";
import DraggablePan from "@/components/Workflow/Editor/DraggablePan.vue";

const props = defineProps<{
    comment: TextWorkflowComment;
    rootOffset: UseElementBoundingReturn;
    scale: number;
    readonly?: boolean;
}>();

const emit = defineEmits<{
    (e: "change", data: TextWorkflowComment["data"]): void;
    (e: "resize", size: [number, number]): void;
    (e: "move", position: [number, number]): void;
    (e: "pan-by", position: { x: number; y: number }): void;
    (e: "remove"): void;
    (e: "set-color", color: WorkflowCommentColor): void;
}>();

const resizeContainer = ref<HTMLDivElement>();

useResizable(
    resizeContainer,
    computed(() => props.comment.size),
    ([width, height]) => {
        emit("resize", [width, height]);
        saveText();
    },
);

function escapeAndSanitize(text: string) {
    return purify.sanitize(text, { ALLOWED_TAGS: ["br"] }).replace(/(?:^(\s|&nbsp;)+)|(?:(\s|&nbsp;)+$)/g, "");
}

const editableElement = ref<HTMLSpanElement>();

function getInnerText() {
    const element = editableElement.value;

    if (element) {
        const value = element.innerHTML ?? "";
        return escapeAndSanitize(value);
    } else {
        return "";
    }
}

function saveText() {
    const text = getInnerText();

    if (text !== props.comment.data.text) {
        emit("change", { ...props.comment.data, text });
    }
}

function toggleBold() {
    if (props.comment.data.bold) {
        const { bold: _bold, ...data } = props.comment.data;
        emit("change", data);
    } else {
        emit("change", { ...props.comment.data, bold: true });
    }
}

function toggleItalic() {
    if (props.comment.data.italic) {
        const { italic: _italic, ...data } = props.comment.data;
        emit("change", data);
    } else {
        emit("change", { ...props.comment.data, italic: true });
    }
}

const fontSize = computed(() => props.comment.data.size);
const canIncreaseFontSize = computed(() => fontSize.value < 5);
const canDecreaseFontSize = computed(() => fontSize.value > 1);

function increaseFontSize() {
    if (canIncreaseFontSize.value) {
        emit("change", { ...props.comment.data, size: fontSize.value + 1 });
    }
}

const increaseFontSizeTitle = computed(() =>
    canIncreaseFontSize.value ? `Increase font size to ${fontSize.value + 1}` : "Maximum font size",
);

function decreaseFontSize() {
    if (canDecreaseFontSize.value) {
        emit("change", { ...props.comment.data, size: fontSize.value - 1 });
    }
}

const decreaseFontSizeTitle = computed(() =>
    canDecreaseFontSize.value ? `Decrease font size to ${fontSize.value - 1}` : "Minimum font size",
);

function onRootClick() {
    if (!props.readonly) {
        editableElement.value?.focus();
    }
}

function onMove(position: { x: number; y: number }) {
    emit("move", [position.x, position.y]);
}

const showColorSelector = ref(false);
const rootElement = ref<HTMLDivElement>();

const { focused } = useFocusWithin(rootElement);

watch(
    () => focused.value,
    () => {
        if (!focused.value) {
            showColorSelector.value = false;

            if (getInnerText() === "") {
                emit("remove");
            } else {
                saveText();
            }
        }
    },
);

function onSetColor(color: WorkflowCommentColor) {
    emit("set-color", color);
}

const cssVariables = computed(() => {
    const vars: Record<string, string> = {
        "--font-size": `${fontSize.value}rem`,
    };

    if (props.comment.color !== "none") {
        vars["--font-color"] = colors[props.comment.color];
    }

    return vars;
});

const { commentStore } = useWorkflowStores();

function onDoubleClick() {
    if (editableElement.value) {
        selectAllText(editableElement.value);
    }
}

onMounted(() => {
    if (commentStore.isJustCreated(props.comment.id) && editableElement.value) {
        selectAllText(editableElement.value);
    }
});

const position = computed(() => ({ x: props.comment.position[0], y: props.comment.position[1] }));
</script>

<template>
    <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
    <div ref="rootElement" class="text-workflow-comment" @mousedown="keepFocusOnButtonPress">
        <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions vuejs-accessibility/click-events-have-key-events -->
        <div
            ref="resizeContainer"
            class="resize-container"
            :class="{
                resizable: !props.readonly,
                'prevent-zoom': !props.readonly,
                'multi-selected': commentStore.getCommentMultiSelected(props.comment.id),
            }"
            :style="cssVariables"
            @click="onRootClick">
            <DraggablePan
                v-if="!props.readonly"
                :root-offset="reactive(props.rootOffset)"
                :scale="props.scale"
                :position="position"
                :selected="commentStore.getCommentMultiSelected(props.comment.id)"
                class="draggable-pan"
                @move="onMove"
                @mouseup="saveText"
                @pan-by="(p: Position) => emit('pan-by', p)" />
            <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -->
            <span
                ref="editableElement"
                v-sanitize-html="escapeAndSanitize(props.comment.data.text)"
                :contenteditable="!props.readonly"
                class="prevent-zoom"
                spellcheck="false"
                :class="{
                    bold: props.comment.data.bold,
                    italic: props.comment.data.italic,
                }"
                @blur="saveText"
                @mouseup.stop
                @dblclick.prevent="onDoubleClick" />
        </div>

        <GButtonGroup v-if="!props.readonly" class="style-buttons">
            <GButton
                class="button font-weight-bold prevent-zoom"
                color="blue"
                outline
                :title="props.comment.data.bold ? 'Reset bold' : 'Make bold'"
                :pressed="props.comment.data.bold ?? false"
                @click="toggleBold">
                B
            </GButton>
            <GButton
                class="button font-italic prevent-zoom"
                color="blue"
                outline
                :title="props.comment.data.italic ? 'Reset italic' : 'Make italic'"
                :pressed="props.comment.data.italic ?? false"
                @click="toggleItalic">
                I
            </GButton>
            <GButton
                class="button prevent-zoom"
                color="blue"
                outline
                title="Color"
                :pressed="showColorSelector"
                @click="() => (showColorSelector = !showColorSelector)">
                <FontAwesomeIcon :icon="faPalette" class="prevent-zoom" />
            </GButton>
            <GButton
                class="button prevent-zoom"
                color="blue"
                outline
                :title="decreaseFontSizeTitle"
                @click="decreaseFontSize">
                <FontAwesomeIcon :icon="textSmaller" class="prevent-zoom" />
            </GButton>
            <GButton
                class="button prevent-zoom"
                color="blue"
                outline
                :title="increaseFontSizeTitle"
                @click="increaseFontSize">
                <FontAwesomeIcon :icon="textLarger" class="prevent-zoom" />
            </GButton>
            <GButton
                class="button prevent-zoom"
                color="blue"
                outline
                title="Delete comment"
                @click="() => emit('remove')">
                <FontAwesomeIcon :icon="faTrashAlt" class="prevent-zoom" />
            </GButton>
        </GButtonGroup>

        <ColorSelector
            v-if="showColorSelector"
            class="color-selector"
            :color="props.comment.color"
            @set-color="onSetColor" />
    </div>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "buttonGroup.scss";

.text-workflow-comment {
    position: absolute;
    width: 100%;
    height: 100%;

    .resize-container {
        z-index: 200;
    }

    &:focus-within {
        .style-buttons {
            visibility: visible;
        }

        .color-selector {
            visibility: visible;
        }

        .resize-container {
            resize: both;
            border-color: $brand-primary;
        }
    }

    .style-buttons {
        visibility: hidden;
        @include button-group-style;
    }
}

.resize-container {
    --font-size: 1rem;
    --font-color: #{$brand-primary};

    color: var(--font-color);
    font-size: var(--font-size);

    width: 100%;
    height: 100%;

    min-height: calc(1em + 10px);
    min-width: calc(1em + 20px);

    border-color: transparent;
    border-radius: 0.25rem;
    border-width: 2px;
    border-style: solid;

    overflow: hidden;

    position: absolute;

    span {
        position: absolute;
        margin: 5px 10px;
        line-height: 1;

        &.bold {
            font-weight: 700;
        }

        &.italic {
            font-style: italic;
        }

        &:focus,
        &:focus-visible {
            border: none;
            outline: none;
        }
    }

    .draggable-pan {
        cursor: move;
        position: absolute;
        width: 100%;
        height: 100%;
        top: 0;
    }

    &.resizable:focus-within,
    &.resizable:focus {
        resize: both;
        border-color: $brand-primary;
    }

    &.multi-selected {
        box-shadow:
            0 0 0 2px $white,
            0 0 0 4px lighten($brand-info, 20%);
    }
}

.color-selector {
    visibility: hidden;
    right: 0.75rem;
    top: -4.5rem;
}
</style>
