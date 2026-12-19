<script setup lang="ts">
import { computed, type PropType } from "vue";

import { useWorkflowStores } from "@/composables/workflowStores";
import { getConnectionId } from "@/stores/workflowConnectionStore";
import type { TerminalPosition } from "@/stores/workflowEditorStateStore";
import { outputsAreConditional } from "@/stores/workflowStepStore";
import type { Connection } from "@/stores/workflowStoreTypes";
import { curveBasisPath } from "@/utils/connectionPath";

const props = defineProps({
    id: String,
    connection: {
        type: Object as PropType<Connection>,
        required: true,
    },
    terminalPosition: {
        type: Object as PropType<TerminalPosition | null>,
        default: null,
    },
    focusedNodeIds: {
        type: Object as PropType<Set<number> | null>,
        default: null,
    },
});

const ribbonMargin = 4;

const { connectionStore, stateStore, stepStore } = useWorkflowStores();

const outputPos = computed(() => {
    if (props.terminalPosition) {
        return {
            startX: props.terminalPosition.startX,
            startY: props.terminalPosition.startY,
        };
    } else {
        const pos = stateStore.getOutputTerminalPosition(props.connection.output.stepId, props.connection.output.name);
        if (pos) {
            return pos;
        } else {
            return null;
        }
    }
});

const inputPos = computed(() => {
    if (props.terminalPosition) {
        return {
            endX: props.terminalPosition.endX,
            endY: props.terminalPosition.endY,
        };
    } else {
        const pos = stateStore.getInputTerminalPosition(props.connection.input.stepId, props.connection.input.name);
        if (pos) {
            return pos;
        } else {
            return null;
        }
    }
});

const connectionPosition = computed(() => {
    if (inputPos.value && outputPos.value) {
        return {
            startX: outputPos.value.startX,
            startY: outputPos.value.startY,
            endX: inputPos.value.endX,
            endY: inputPos.value.endY,
        };
    }

    return null;
});

const outputIsMappedOver = computed(() => stepStore.stepMapOver[props.connection.output.stepId]?.isCollection);
const inputIsMappedOver = computed(
    () => stepStore.stepInputMapOver[props.connection.input.stepId]?.[props.connection.input.name]?.isCollection,
);

const outputIsOptional = computed(() => {
    const step = stepStore.getStep(props.connection.output.stepId);
    return Boolean(
        outputsAreConditional(step) ||
            step?.outputs.find((output) => output.name === props.connection.output.name && output.optional),
    );
});

const connectionIsValid = computed(() => {
    return !connectionStore.invalidConnections[getConnectionId(props.connection)];
});

const lineOffsets = computed(() => getLineOffsets(inputIsMappedOver.value, outputIsMappedOver.value));

// minimum line shift
const baseLineShift = 15;

// how much the x distance influences line shift
const lineShiftGrowFactorX = 0.15;

// how much the y distance influences line shift
const lineShiftGrowFactorY = 0.08;

const lineShiftX = computed(() => {
    const position = connectionPosition.value;

    if (!position) {
        return baseLineShift;
    }

    const distanceX = Math.abs(position.endX - position.startX - baseLineShift);
    const distanceY = Math.abs(position.endY - position.startY);

    const forward = position.endX >= position.startX;

    if (forward) {
        const growX = distanceX * lineShiftGrowFactorX;
        const growY = distanceY * lineShiftGrowFactorY;

        return baseLineShift + growX + growY;
    } else {
        // reverse variant had reduced growth, but a higher base
        const growX = distanceX * lineShiftGrowFactorX * 0.5;
        const growY = distanceY * lineShiftGrowFactorY * 0.5;

        return baseLineShift * 2 + growX + growY;
    }
});

const paths = computed(() => {
    const position = connectionPosition.value;
    const offsets = lineOffsets.value;

    if (!position || !offsets) {
        return [];
    }

    const forward = position.endX >= position.startX;

    const lines = [...Array(offsets.numOffsets).keys()].map((offsetIndex) => {
        const startOffset = offsets.startOffsets[offsetIndex] || 0;
        const endOffset = offsets.endOffsets[offsetIndex] || 0;

        if (forward) {
            return [
                [position.startX, position.startY + startOffset],
                [position.startX + lineShiftX.value, position.startY + startOffset],
                [position.endX - lineShiftX.value, position.endY + endOffset],
                [position.endX, position.endY + endOffset],
            ] as [number, number][];
        } else {
            // reverse variant has two additional control points to smooth curve
            const lineShiftY = (position.endY - position.startY) / 2;

            return [
                [position.startX, position.startY + startOffset],
                [position.startX + lineShiftX.value, position.startY + startOffset],
                [position.startX + lineShiftX.value, position.startY + lineShiftY + startOffset],
                [position.endX - lineShiftX.value, position.endY - lineShiftY + endOffset],
                [position.endX - lineShiftX.value, position.endY + endOffset],
                [position.endX, position.endY + endOffset],
            ] as [number, number][];
        }
    });

    return lines.map((l) => curveBasisPath(l));
});

const lineWidth = computed(() => {
    if (inputIsMappedOver.value || outputIsMappedOver.value) {
        return 2;
    } else {
        return 4;
    }
});

/**
 * The connection is considered out of focus if either the input or output node is not focused.
 * The connection will never be considered out of focus if there are no focused nodes
 * (i.e. in non-focus mode).
 */
const isOutOfFocus = computed(() => {
    const ids = props.focusedNodeIds;
    if (!ids) {
        return false;
    }

    // make sure dragging connections are never dimmed (though we aren't passing the `focusedNodeIds`
    // prop to dragging connections for now, we add this check just in case)
    if (props.terminalPosition) {
        return false;
    }

    const { output, input } = props.connection;
    return !ids.has(output.stepId) || !ids.has(input.stepId);
});

const connectionClass = computed(() => {
    const classList = ["connection"];

    if (outputIsOptional.value) {
        classList.push("optional");
    }

    if (!connectionIsValid.value) {
        classList.push("invalid");
    }

    if (isOutOfFocus.value) {
        classList.push("out-of-focus");
    }

    return classList.join(" ");
});

function generateLineOffsets(inputIsMappedOver: boolean, outputIsMappedOver: boolean) {
    const offsets = [-2 * ribbonMargin, -ribbonMargin, 0, ribbonMargin, 2 * ribbonMargin];
    let startOffsets = [0];
    let endOffsets = [0];
    let numOffsets = 1;

    if (outputIsMappedOver) {
        startOffsets = offsets;
        numOffsets = offsets.length;
    }
    if (inputIsMappedOver) {
        endOffsets = offsets;
        numOffsets = offsets.length;
    }
    return { numOffsets, startOffsets, endOffsets };
}

const lineOffsetDictionary = {
    "false-false": generateLineOffsets(false, false),
    "true-false": generateLineOffsets(true, false),
    "false-true": generateLineOffsets(false, true),
    "true-true": generateLineOffsets(true, true),
} as const;

function getLineOffsets(inputIsMappedOver?: boolean, outputIsMappedOver?: boolean) {
    return lineOffsetDictionary[`${inputIsMappedOver ?? false}-${outputIsMappedOver ?? false}`];
}

function keyForIndex(index: number) {
    return `${props.id ?? "no-key"}-${index}`;
}
</script>

<template>
    <g :id="props.id" class="workflow-editor-drawable-connection">
        <path
            v-for="(path, index) in paths"
            :key="keyForIndex(index)"
            :class="connectionClass"
            :d="path"
            :stroke-width="lineWidth"
            fill="none">
        </path>
    </g>
</template>

<style lang="scss">
@import "bootstrap/scss/_functions.scss";
@import "@/style/scss/theme/blue.scss";

.workflow-editor-drawable-connection {
    .connection {
        stroke: #{$brand-primary};
        transition: opacity 0.2s ease;

        &.optional {
            stroke-dasharray: 5 3;
        }

        &.invalid {
            stroke: #{$brand-warning};
        }

        &.out-of-focus {
            opacity: 0.2;
        }
    }
}
</style>
