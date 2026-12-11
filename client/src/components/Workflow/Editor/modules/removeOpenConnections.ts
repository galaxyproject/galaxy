import { onAllInputs } from "@/components/Workflow/Editor/modules/onAllInputs";
import type { ConnectionOutputLink, Step } from "@/stores/workflowStepStore";

/** Remove dangling connections from an array of Steps */
export function removeOpenConnections(steps: Step[]) {
    const stepIdSet = new Set(steps.map((step) => step.id));

    const stepEntriesWithFilteredInputs: Step[] = steps.map((step) => {
        const input_connections: Record<string, ConnectionOutputLink[]> = {};

        onAllInputs(step, (connection, name) => {
            if (stepIdSet.has(connection.id)) {
                (input_connections[name] ??= []).push(connection);
            }
        });

        return { ...step, input_connections };
    });

    return stepEntriesWithFilteredInputs;
}
