<template>
    <!-- On a phone the list is a sheet at the bottom of the screen: in the canvas it would be as
         small as the zoom makes it, and partly off the screen for a step near the edge. -->
    <Teleport to="body" :disabled="!isCompact">
        <BListGroup
            id="input-choices-menu"
            ref="menu"
            role="menu"
            :class="{ 'input-choices-sheet': isCompact }"
            @keyup.down="increment"
            @keyup.up="decrement">
            <template v-if="allElements.length === 0">
                <BListGroupItem ref="menuItem" tabindex="0" role="menuitem">
                    No compatible input found in workflow
                </BListGroupItem>
            </template>
            <template v-else>
                <BListGroupItem
                    v-for="(input, index) in allElements"
                    :key="input.inputLabel + input.stepId"
                    ref="menuItem"
                    role="menuitem"
                    tabindex="0"
                    :active="activeElement === index"
                    @click="toggleConnection(input)"
                    @keyup.enter="toggleConnection(input)"
                    @focus="activeElement = index">
                    {{ input.connected ? "Disconnect from" : "Connect to" }} {{ input.inputLabel }}
                </BListGroupItem>
            </template>
        </BListGroup>
    </Teleport>
</template>
<script setup lang="ts">
import { BListGroup, BListGroupItem } from "bootstrap-vue";
import { computed, type ComputedRef, onMounted, ref, watch } from "vue";

import { useFocusWithin } from "@/composables/useActiveElement";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useWorkflowStores } from "@/composables/workflowStores";
import { assertDefined } from "@/utils/assertions";

import {
    type InputTerminals,
    type InputTerminalsAndInvalid,
    type OutputTerminals,
    terminalFactory,
} from "./modules/terminals";

const props = defineProps<{
    terminal: OutputTerminals;
}>();

const { isCompact } = useCompactViewport();

const menu = ref();
const { focused } = useFocusWithin(menu);

const activeElement = ref(0);
const menuItem = ref<HTMLLIElement[] | HTMLLIElement>();
const emit = defineEmits<{ (e: "closeMenu", value: boolean): void }>();

onMounted(() => {
    if (menuItem.value) {
        if ("length" in menuItem.value) {
            menuItem.value[0]?.focus();
        } else {
            menuItem.value.focus();
        }
    }
});

watch(focused, (focused) => {
    if (!focused) {
        emit("closeMenu", true);
    }
});

const stores = useWorkflowStores();
const { stepStore } = stores;

interface InputObject {
    stepId: number;
    inputName: string;
    inputLabel: string;
    connected: boolean;
}

function increment() {
    if (menuItem.value && "length" in menuItem.value) {
        activeElement.value += 1;
        activeElement.value = Math.min(activeElement.value, menuItem.value!.length - 1);
        menuItem.value![activeElement.value]?.focus();
    }
}

function decrement() {
    if (menuItem.value && "length" in menuItem.value) {
        activeElement.value = Math.max(activeElement.value - 1, 0);
        menuItem.value![activeElement.value]?.focus();
    }
}

function terminalToInputObject(terminal: InputTerminalsAndInvalid, connected: boolean): InputObject {
    const step = stepStore.getStep(terminal.stepId);
    assertDefined(step);
    const inputLabel = `${terminal.name} in step ${step.id + 1}: ${step.label ?? step.name}`;
    return { stepId: step.id, inputName: terminal.name, inputLabel, connected };
}

function inputObjectToTerminal(inputObject: InputObject): InputTerminals {
    const step = stepStore.getStep(inputObject.stepId);
    assertDefined(step);
    const inputSource = step.inputs.find((input) => input.name == inputObject.inputName)!;
    return terminalFactory(inputObject.stepId, inputSource, props.terminal.datatypesMapper, stores);
}

const validInputs: ComputedRef<InputObject[]> = computed(() => {
    const inputTerminals = props.terminal.validInputTerminals();
    return inputTerminals.map((inputTerminal) => terminalToInputObject(inputTerminal, false));
});

const connectedInputs: ComputedRef<InputObject[]> = computed(() => {
    const inputTerminals = props.terminal.getConnectedTerminals();
    return inputTerminals.map((inputTerminal) => terminalToInputObject(inputTerminal, true));
});

const allElements = computed(() => {
    const allElements = [...connectedInputs.value, ...validInputs.value];
    allElements.sort((elementA, elementB) => {
        const stepIdSort = elementA.stepId - elementB.stepId;
        if (stepIdSort === 0) {
            return (elementA.inputLabel || elementA.inputName) < (elementB.inputLabel || elementB.inputName) ? -1 : 1;
        }
        return stepIdSort;
    });
    return allElements;
});

function toggleConnection(inputObject: InputObject) {
    if (inputObject.connected) {
        inputObjectToTerminal(inputObject).disconnect(props.terminal);
    } else {
        inputObjectToTerminal(inputObject).connect(props.terminal);
    }
    if (isCompact.value) {
        // the sheet covers the canvas, where the change shows
        emit("closeMenu", true);
    }
}
</script>

<style scoped lang="scss">
@import "@/style/scss/theme/blue.scss";

#input-choices-menu {
    color: black;

    &.input-choices-sheet {
        position: fixed;
        right: 0;
        bottom: 0;
        left: 0;
        z-index: 1100;
        max-height: 60vh;
        overflow-y: auto;
        border-top: 1px solid $border-color;
        border-radius: 0;
        box-shadow: 0 -0.25rem 1rem rgba(0, 0, 0, 0.2);

        :deep(.list-group-item) {
            padding: 0.9rem 1rem;
            border-radius: 0;
        }
    }
}
</style>
