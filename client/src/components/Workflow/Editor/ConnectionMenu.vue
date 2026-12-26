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
            <div v-if="isCompact" class="list-group-item input-choices-heading" role="presentation">
                <span class="input-choices-title">{{ heading }}</span>
                <GButton transparent icon-only title="Close" @click="emit('closeMenu', true)">
                    <FontAwesomeIcon :icon="faTimes" fixed-width />
                </GButton>
            </div>
            <template v-if="allElements.length === 0">
                <BListGroupItem ref="menuItem" tabindex="0" role="menuitem">
                    No compatible {{ isOutput ? "input" : "output" }} found in workflow
                </BListGroupItem>
            </template>
            <template v-else>
                <BListGroupItem
                    v-for="(choice, index) in allElements"
                    :key="`${choice.stepId}-${choice.name}`"
                    ref="menuItem"
                    role="menuitem"
                    tabindex="0"
                    :active="activeElement === index"
                    @click="toggleConnection(choice)"
                    @keyup.enter="toggleConnection(choice)"
                    @focus="activeElement = index">
                    {{ choice.label }}
                </BListGroupItem>
            </template>
        </BListGroup>
    </Teleport>
</template>
<script setup lang="ts">
import { faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { BListGroup, BListGroupItem } from "bootstrap-vue";
import { computed, onMounted, ref, watch } from "vue";

import { useFocusWithin } from "@/composables/useActiveElement";
import { useCompactViewport } from "@/composables/useCompactViewport";
import { useWorkflowStores } from "@/composables/workflowStores";
import { assertDefined } from "@/utils/assertions";

import { effectiveOutputExtensions } from "./modules/outputExtensions";
import { type InputTerminals, type OutputTerminals, terminalFactory } from "./modules/terminals";

import GButton from "@/components/BaseComponents/GButton.vue";

const props = defineProps<{
    /** An output lists the inputs it can go to. An input lists the outputs it can take. */
    terminal: OutputTerminals | InputTerminals;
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

/** A terminal the menu's terminal is connected to or can be connected to. */
interface Choice {
    stepId: number;
    name: string;
    label: string;
    connected: boolean;
    toggle: () => void;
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

function isOutputTerminal(terminal: OutputTerminals | InputTerminals): terminal is OutputTerminals {
    return terminal.terminalType === "output";
}

const isOutput = computed(() => isOutputTerminal(props.terminal));

function describeStep(stepId: number) {
    const step = stepStore.getStep(stepId);
    return step ? `step ${step.id + 1}: ${step.label || step.name}` : `step ${stepId + 1}`;
}

const heading = computed(
    () => `${isOutput.value ? "Output" : "Input"} ${props.terminal.name} of ${describeStep(props.terminal.stepId)}`,
);

function inputChoices(terminal: OutputTerminals): Choice[] {
    function inputTerminal(stepId: number, name: string): InputTerminals {
        const step = stepStore.getStep(stepId);
        assertDefined(step);
        const inputSource = step.inputs.find((input) => input.name == name)!;
        return terminalFactory(stepId, inputSource, terminal.datatypesMapper, stores);
    }
    function toChoice(stepId: number, name: string, connected: boolean): Choice {
        return {
            stepId,
            name,
            label: `${connected ? "Disconnect from" : "Connect to"} ${name} in ${describeStep(stepId)}`,
            connected,
            toggle: () => {
                if (connected) {
                    inputTerminal(stepId, name).disconnect(terminal);
                } else {
                    inputTerminal(stepId, name).connect(terminal);
                }
            },
        };
    }
    return [
        ...terminal.getConnectedTerminals().map((input) => toChoice(input.stepId, input.name, true)),
        ...terminal.validInputTerminals().map((input) => toChoice(input.stepId, input.name, false)),
    ];
}

function outputChoices(terminal: InputTerminals): Choice[] {
    const connections = terminal.connections;
    const choices: Choice[] = connections.map((connection) => ({
        stepId: connection.output.stepId,
        name: connection.output.name,
        label: `Disconnect from ${connection.output.name} of ${describeStep(connection.output.stepId)}`,
        connected: true,
        toggle: () => terminal.disconnect(connection),
    }));
    for (const step of Object.values(stepStore.steps)) {
        for (const output of step.outputs ?? []) {
            const isConnected = connections.some(
                (connection) => connection.output.stepId === step.id && connection.output.name === output.name,
            );
            if (isConnected) {
                continue;
            }
            // the same output a drag from the step would carry
            const outputTerminal = terminalFactory(
                step.id,
                { ...output, extensions: effectiveOutputExtensions(output, step.post_job_actions ?? {}) },
                terminal.datatypesMapper,
                stores,
            ) as OutputTerminals;
            if (terminal.canAccept(outputTerminal).canAccept) {
                choices.push({
                    stepId: step.id,
                    name: output.name,
                    label: `Connect to ${output.name} of ${describeStep(step.id)}`,
                    connected: false,
                    toggle: () => terminal.connect(outputTerminal),
                });
            }
        }
    }
    return choices;
}

const allElements = computed(() => {
    const terminal = props.terminal;
    const choices = isOutputTerminal(terminal) ? inputChoices(terminal) : outputChoices(terminal);
    choices.sort((a, b) => a.stepId - b.stepId || (a.name < b.name ? -1 : 1));
    return choices;
});

function toggleConnection(choice: Choice) {
    choice.toggle();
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

        .input-choices-heading {
            position: sticky;
            top: 0;
            z-index: 1;
            display: flex;
            gap: 0.5rem;
            align-items: center;
            justify-content: space-between;
            padding-block: 0.5rem;
            background-color: $brand-light;
            font-weight: 700;

            .input-choices-title {
                min-width: 0;
                overflow-wrap: anywhere;
            }
        }
    }
}
</style>
