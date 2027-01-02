<script setup lang="ts">
import { faCog, faCompress, faExpand, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { ArrowLeftFromLine, ArrowRightToLine } from "@lucide/vue";
import { computed, ref } from "vue";

import { useCompactViewport } from "@/composables/useCompactViewport";
import { useWorkflowStores } from "@/composables/workflowStores";
import { useWorkflowNodeInspectorStore } from "@/stores/workflowNodeInspectorStore";
import type { PostJobActions, Step } from "@/stores/workflowStepStore";

import { STEP_FORM_SHEET } from "./modules/stepFormSheet";

import FormDefault from "./Forms/FormDefault.vue";
import FormTool from "./Forms/FormTool.vue";
import MissingToolForm from "./Forms/MissingToolForm.vue";
import GButton from "@/components/BaseComponents/GButton.vue";
import GButtonGroup from "@/components/BaseComponents/GButtonGroup.vue";
import GCheckbox from "@/components/BaseComponents/GCheckbox.vue";
import GDropdown from "@/components/BaseComponents/GDropdown.vue";
import GDropdownForm from "@/components/BaseComponents/GDropdownForm.vue";
import GDropdownItemButton from "@/components/BaseComponents/GDropdownItemButton.vue";
import DraggableSeparator from "@/components/Common/DraggableSeparator.vue";
import Heading from "@/components/Common/Heading.vue";
import IdleLoad from "@/components/Common/IdleLoad.vue";
import LoadingSpan from "@/components/LoadingSpan.vue";

const props = defineProps<{
    step: Step;
    datatypes: string[];
}>();

const emit = defineEmits<{
    (e: "postJobActionsChanged", id: number, postJobActions: PostJobActions): void;
    (e: "annotationChanged", id: string, annotation: string): void;
    (e: "labelChanged", id: string, label: string): void;
    (e: "dataChanged", id: number, data: object): void;
    (e: "stepUpdated", id: number, step: Partial<Step>): void;
    (e: "editSubworkflow", id: string): void;
    (e: "attemptRefactor", ...args: any[]): void;
    (e: "close"): void;
}>();

const inspectorStore = useWorkflowNodeInspectorStore();
// On a compact viewport the inspector is a sheet over part of the canvas, so that the step it edits
// stays in view, and expands to cover all of it. It has no size to set.
const { isCompact } = useCompactViewport();
const sheetExpanded = ref(false);

// Typing brings up the on-screen keyboard, which leaves no room for half a sheet.
function onFocusIn(event: FocusEvent) {
    const target = event.target;
    const typesText =
        target instanceof HTMLTextAreaElement ||
        (target instanceof HTMLInputElement && !["checkbox", "radio", "button", "range"].includes(target.type));
    if (isCompact.value && typesText) {
        sheetExpanded.value = true;
    }
}

// The handle expands the sheet with a swipe up and shrinks it with a swipe down. A tap toggles it.
const swipeThreshold = 24;
let handlePressedAt: number | null = null;
let swiped = false;

function onHandlePointerDown(event: PointerEvent) {
    handlePressedAt = event.clientY;
    swiped = false;
}

function onHandlePointerUp(event: PointerEvent) {
    const start = handlePressedAt;
    handlePressedAt = null;
    if (start !== null && Math.abs(event.clientY - start) > swipeThreshold) {
        sheetExpanded.value = event.clientY < start;
        swiped = true;
    }
}

function onHandleClick() {
    if (!swiped) {
        sheetExpanded.value = !sheetExpanded.value;
    }
    swiped = false;
}
const { stateStore } = useWorkflowStores();

const maximized = computed(() => inspectorStore.maximized(props.step));
const width = computed(() => inspectorStore.width(props.step));

const cssVars = computed(() => ({
    "--width": `${width.value}px`,
    "--sheet-height": `${STEP_FORM_SHEET.portraitHeight * 100}%`,
    "--sheet-width": `${STEP_FORM_SHEET.landscapeWidth * 100}%`,
}));

const isTool = computed(() => props.step.type === "tool");
// a tool step gets its config form from the server, unless the tool is not installed or loading it failed
const hasConfigForm = computed(() => Boolean(props.step.config_form?.id));
const toolError = computed(() => {
    const error = props.step.errors || stateStore.getStepLoadingState(props.step.id)?.error;
    // the editor payload sends a plain string here despite the Step typing
    return error ? String(error) : undefined;
});

const title = computed(() => `${props.step.id + 1}: ${props.step.label ?? props.step.name}`);

function close() {
    inspectorStore.generalMaximized = false;
    emit("close");
}

function updateStored(v: boolean) {
    inspectorStore.setStored(props.step, v);
}
</script>

<template>
    <section
        class="tool-inspector"
        :class="{ maximized, 'sheet-expanded': sheetExpanded }"
        :style="cssVars"
        @focusin="onFocusIn">
        <button
            v-if="isCompact"
            class="sheet-handle"
            :aria-label="sheetExpanded ? 'Shrink the form' : 'Expand the form'"
            @pointerdown="onHandlePointerDown"
            @pointerup="onHandlePointerUp"
            @click="onHandleClick"></button>

        <DraggableSeparator
            v-if="!maximized && !isCompact"
            inner
            :position="width"
            side="right"
            :min="100"
            :max="1200"
            @positionChanged="(v: number) => inspectorStore.setWidth(props.step, v)"></DraggableSeparator>

        <div class="inspector-heading">
            <Heading h2 inline size="sm"> {{ title }} </Heading>

            <GButtonGroup>
                <GButton
                    v-if="!maximized && !isCompact"
                    class="heading-button"
                    transparent
                    title="maximize"
                    @click="inspectorStore.setMaximized(props.step, true)">
                    <ArrowLeftFromLine non-scaling-stroke :size="17" />
                </GButton>
                <GButton
                    v-else-if="!isCompact"
                    class="heading-button"
                    transparent
                    title="minimize"
                    @click="inspectorStore.setMaximized(props.step, false)">
                    <ArrowRightToLine non-scaling-stroke :size="17" />
                </GButton>

                <GDropdown
                    v-if="!isCompact"
                    class="dropdown"
                    toggle-class="heading-button"
                    variant="link"
                    size="md"
                    no-caret
                    aria-label="Inspector options">
                    <template v-slot:button-content>
                        <FontAwesomeIcon :icon="faCog" fixed-width />
                    </template>

                    <GDropdownForm form-class="px-2" title="remember size for all steps using this tool">
                        <GCheckbox
                            :model-value="inspectorStore.isStored(props.step)"
                            @update:model-value="updateStored">
                            remember size
                        </GCheckbox>
                    </GDropdownForm>

                    <GDropdownItemButton @click="inspectorStore.clearAllStored">
                        reset all stored sizes
                    </GDropdownItemButton>
                </GDropdown>

                <GButton
                    v-if="isCompact"
                    class="heading-button"
                    transparent
                    :title="sheetExpanded ? 'shrink' : 'expand'"
                    data-description="expand step form"
                    @click="sheetExpanded = !sheetExpanded">
                    <FontAwesomeIcon :icon="sheetExpanded ? faCompress : faExpand" fixed-width />
                </GButton>

                <GButton class="heading-button" transparent title="close" @click="close">
                    <FontAwesomeIcon :icon="faTimes" fixed-width />
                </GButton>
            </GButtonGroup>
        </div>

        <div class="inspector-content">
            <IdleLoad :key="props.step.id" spinner center class="w-100 h-50">
                <FormTool
                    v-if="isTool && hasConfigForm"
                    class="w-100"
                    :step="props.step"
                    :datatypes="props.datatypes"
                    @onSetData="(id: number, d: object) => emit('dataChanged', id, d)"
                    @onUpdateStep="(id: number, s: Step) => emit('stepUpdated', id, s)"
                    @onChangePostJobActions="(id: number, a: PostJobActions) => emit('postJobActionsChanged', id, a)"
                    @onAnnotation="(id: string, a: string) => emit('annotationChanged', id, a)"
                    @onLabel="(id: string, l: string) => emit('labelChanged', id, l)"></FormTool>
                <MissingToolForm
                    v-else-if="isTool && toolError"
                    class="w-100"
                    :step="props.step"
                    :error="toolError"
                    @onUpdateStep="(id: number, s: Partial<Step>) => emit('stepUpdated', id, s)"
                    @onAnnotation="(id: number, a: string) => emit('annotationChanged', String(id), a)"
                    @onLabel="(id: number, l: string) => emit('labelChanged', String(id), l)" />
                <LoadingSpan v-else-if="isTool" message="Loading tool" />
                <FormDefault
                    v-else
                    class="w-100"
                    :step="props.step"
                    :datatypes="datatypes"
                    @onSetData="(id: number, d: object) => emit('dataChanged', id, d)"
                    @onUpdateStep="(id: number, s: Step) => emit('stepUpdated', id, s)"
                    @onChangePostJobActions="(id: number, a: PostJobActions) => emit('postJobActionsChanged', id, a)"
                    @onAnnotation="(id: string, a: string) => emit('annotationChanged', id, a)"
                    @onLabel="(id: string, l: string) => emit('labelChanged', id, l)"
                    @onEditSubworkflow="(id: string) => emit('editSubworkflow', id)"
                    @onAttemptRefactor="(...args: any[]) => emit('attemptRefactor', ...args)" />
            </IdleLoad>
        </div>
    </section>
</template>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";
@import "@/style/scss/_breakpoints.scss";

.tool-inspector {
    --clearance: 8px;
    --width: 300px;

    position: absolute;
    right: 0;
    top: var(--clearance);
    bottom: var(--clearance);
    // add border width to node draggable separators width
    width: calc(var(--width) + 1px);
    max-width: calc(100% - var(--clearance));

    overflow: hidden;

    background-color: $white;

    z-index: 50000;
    border-color: $border-color;
    border-width: 1px;
    border-style: solid;
    border-radius: 0.5rem 0 0 0.5rem;
    display: flex;
    flex-direction: column;

    &.maximized {
        border-radius: 0.5rem;
        --clearance: 16px;
        right: var(--clearance);
        top: var(--clearance);
        bottom: var(--clearance);
        left: var(--clearance);
        width: calc(100% - var(--clearance) * 2);
    }

    .inspector-heading {
        padding: 0.25rem 0.5rem;
        display: flex;
        justify-content: space-between;

        h2 {
            word-break: break-word;
        }

        &:deep(.heading-button) {
            padding: 0.4rem;
            display: grid;
            place-items: center;
        }

        .dropdown.show {
            display: inline-flex;
        }
    }

    .inspector-content {
        overflow-y: auto;
        overflow-x: hidden;
        padding: 0.5rem 0.5rem;
        padding-top: 0;
    }
}

.sheet-handle {
    flex: none;
    width: 100%;
    height: 1.25rem;
    padding: 0;
    border: none;
    border-radius: 0;
    background: none;
    box-shadow: none;
    touch-action: none;

    &::before {
        display: block;
        width: 2.5rem;
        height: 0.25rem;
        margin: 0 auto;
        border-radius: 0.125rem;
        background-color: $border-color;
        content: "";
    }
}

@include compact-viewport {
    .tool-inspector,
    .tool-inspector.maximized {
        --clearance: 0px;
        inset: auto 0 0 0;
        width: auto;
        max-width: none;
        height: var(--sheet-height);
        border-style: solid none none;
        border-radius: 0.75rem 0.75rem 0 0;
        box-shadow: 0 -0.25rem 1rem rgba(0, 0, 0, 0.2);

        // a screen on its side has room for the form next to the step, not above or below it
        @media (orientation: landscape) {
            inset: 0 0 0 auto;
            width: var(--sheet-width);
            height: auto;
            border-style: none none none solid;
            border-radius: 0;

            .sheet-handle {
                display: none;
            }
        }

        &.sheet-expanded {
            inset: 0;
            width: auto;
            height: auto;
            border-style: none;
            border-radius: 0;
            box-shadow: none;
        }
    }
}
</style>
