import { useMagicKeys, whenever } from "@vueuse/core";

import type { WorkflowStores } from "@/composables/workflowStores";

import { activateTool, tools } from "./toolRegistry";

const NON_TEXT_INPUT_TYPES = ["button", "checkbox", "color", "radio", "range", "reset", "submit"];

function isEditable(element: Element | null) {
    return (
        element instanceof HTMLTextAreaElement ||
        element instanceof HTMLSelectElement ||
        (element instanceof HTMLInputElement && !NON_TEXT_INPUT_TYPES.includes(element.type)) ||
        (element instanceof HTMLElement && element.isContentEditable)
    );
}

export function useToolShortcuts(stores: WorkflowStores) {
    const keys = useMagicKeys();
    tools.forEach((tool) => {
        whenever(keys[`ctrl_${tool.shortcut}`]!, () => {
            if (!isEditable(document.activeElement)) {
                activateTool(tool, stores);
            }
        });
    });
}
