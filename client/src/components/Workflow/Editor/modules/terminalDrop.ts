import type { OutputTerminalSource } from "@/stores/workflowStepStore";

/**
 * Dispatched on the element under the pointer when the drag of an output terminal ends without a
 * native drop, which is every drag by touch or pen. Its detail is what a native drag carries as
 * its data.
 */
export const TERMINAL_DROP_EVENT = "terminaldrop";

export interface TerminalDropData {
    stepId: number;
    output: OutputTerminalSource;
}
