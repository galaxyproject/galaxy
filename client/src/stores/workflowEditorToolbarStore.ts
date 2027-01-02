import { createEventHook } from "@vueuse/core";
import { computed, reactive, ref, watch } from "vue";

import { useMagicKeys } from "@/composables/useMagicKeys";
import { useUserLocalStorage } from "@/composables/userLocalStorage";
import type { Rectangle, Vector } from "@/utils/geometry";

import { defineScopedStore } from "./scopedStore";
import type { WorkflowCommentColor } from "./workflowEditorCommentStore";

export const SNAP_DISTANCES = [10, 20, 50, 100, 200] as const;
export type SnapDistance = (typeof SNAP_DISTANCES)[number];

export const EDITOR_TOOLS = [
    "pointer",
    "text_comment",
    "markdown_comment",
    "frame_comment",
    "freehand_pen",
    "freehand_eraser",
    "box_select",
] as const;
export type EditorTool = (typeof EDITOR_TOOLS)[number];

export type InputCatcherEvent =
    | { type: "pointerdown" | "pointermove"; position: Vector }
    | { type: "pointerup" | "pointerleave" | "interrupt" };

export type WorkflowEditorToolbarStore = ReturnType<typeof useWorkflowEditorToolbarStore>;

export const useWorkflowEditorToolbarStore = defineScopedStore("workflowEditorToolbarStore", () => {
    const snapActive = useUserLocalStorage("workflow-editor-toolbar-snap-active", false);
    const currentTool = ref<EditorTool>("pointer");
    const snapDistance = ref<SnapDistance>(10);
    const toolbarVisible = useUserLocalStorage("workflow-editor-toolbar-visible", true);
    const boxSelectMode = ref<"add" | "remove">("add");
    const boxSelectRect = ref<Rectangle>({ x: 0, y: 0, width: 0, height: 0 });

    const commentOptions = reactive({
        bold: false,
        italic: false,
        color: "none" as WorkflowCommentColor,
        textSize: 2,
        lineThickness: 5,
        smoothing: 2,
    });

    const inputCatcherPressed = ref(false);

    function resetBoxSelect() {
        boxSelectRect.value = {
            x: 0,
            y: 0,
            width: 0,
            height: 0,
        };
    }

    const { shift, space, alt, ctrl } = useMagicKeys();
    const modifierPressed = computed(() => shift?.value || space?.value || alt?.value || ctrl?.value);
    const inputCatcherTemporarilyDisabled = ref(false);

    const inputCatcherEnabled = computed(() => !modifierPressed.value && !inputCatcherTemporarilyDisabled.value);
    const inputCatcherActive = computed(() => currentTool.value !== "pointer" && inputCatcherEnabled.value);

    const inputCatcherEvent = createEventHook<InputCatcherEvent>();

    function emitInputCatcherEvent(event: InputCatcherEvent) {
        if (event.type === "pointerdown") {
            inputCatcherPressed.value = true;
        } else if (event.type === "pointerup" || event.type === "interrupt") {
            inputCatcherPressed.value = false;
        }
        inputCatcherEvent.trigger(event);
    }

    watch(
        [currentTool, inputCatcherEnabled],
        () => {
            if (inputCatcherPressed.value) {
                emitInputCatcherEvent({ type: "interrupt" });
            }
        },
        { flush: "sync" },
    );

    return {
        toolbarVisible,
        snapActive,
        snapDistance,
        currentTool,
        inputCatcherActive,
        inputCatcherEnabled,
        inputCatcherTemporarilyDisabled,
        commentOptions,
        inputCatcherPressed,
        onInputCatcherEvent: inputCatcherEvent.on,
        emitInputCatcherEvent,
        boxSelectMode,
        boxSelectRect,
        resetBoxSelect,
    };
});
