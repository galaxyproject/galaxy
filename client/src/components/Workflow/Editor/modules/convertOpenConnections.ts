import type { WorkflowInputStepType } from "@/api/workflows";
import { isWorkflowInput } from "@/components/Workflow/constants";
import type { WorkflowInput } from "@/components/Workflow/Editor/modules/inputs";
import { onAllInputs } from "@/components/Workflow/Editor/modules/onAllInputs";
import { getModule } from "@/components/Workflow/Editor/modules/services";
import type { WorkflowSearchStore } from "@/stores/workflowSearchStore";
import {
    type CollectionOutput,
    type ConnectionOutputLink,
    createNewStep,
    type ParameterOutput,
    type Step,
} from "@/stores/workflowStepStore";
import { assertDefined, ensureDefined } from "@/utils/assertions";
import { cloneRaw } from "@/utils/toRawDeep";
import { match } from "@/utils/utils";

/** Find input connections which are unconnected */
function getOpenInputConnections(selectedKeys: number[], allSteps: Record<number, Step>) {
    const selection = selectedKeys.map((key) => ensureDefined(allSteps[key]));
    const selectedKeysSet = new Set(selectedKeys);
    const openInputConnections: ConnectionOutputLink[] = [];

    selection.forEach((step) => {
        onAllInputs(step, (connection) => {
            if (!selectedKeysSet.has(connection.id)) {
                openInputConnections.push(connection);
            }
        });
    });

    return openInputConnections;
}

/** Find output connections which are unconnected */
function getOpenOutputConnections(selectedKeys: number[], allSteps: Record<number, Step>) {
    const selectedKeysSet = new Set(selectedKeys);
    const notSelected = Object.values(allSteps).filter((step) => !selectedKeysSet.has(step.id));
    const openOutputConnections: { connection: ConnectionOutputLink; name: string; nodeId: number }[] = [];

    notSelected.forEach((step) => {
        onAllInputs(step, (connection, name) => {
            if (selectedKeysSet.has(connection.id)) {
                openOutputConnections.push({ connection, name, nodeId: step.id });
            }
        });
    });

    return openOutputConnections;
}

// the parameter types a workflow parameter input can have, as the editor's input menu defines them
type ParameterSubType = NonNullable<NonNullable<WorkflowInput["stateOverwrites"]>["parameter_type"]>;

/** The first `getName(count)`, counting up from `start`, that is not already used */
function uniqueLabel(getName: (count: number) => string, usedLabels: Set<string>, start = 1) {
    let count = start;

    while (usedLabels.has(getName(count))) {
        count += 1;
    }

    return getName(count);
}

function prettifyInputName(
    type: WorkflowInputStepType,
    subType: ParameterSubType | undefined,
    allStepLabels: Set<string>,
) {
    const getName = (count: number) => {
        if (type === "data_input") {
            return `Input Dataset ${count}`;
        } else if (type === "data_collection_input") {
            return `Input Dataset Collection ${count}`;
        } else if (type === "parameter_input") {
            assertDefined(subType);

            return match(subType, {
                boolean: () => `Boolean Input ${count}`,
                color: () => `Color Input ${count}`,
                directory_uri: () => `Directory Input ${count}`,
                float: () => `Float Input ${count}`,
                integer: () => `Integer Input ${count}`,
                text: () => `Text Input ${count}`,
            });
        } else {
            return `Input ${count}`;
        }
    };

    return uniqueLabel(getName, allStepLabels);
}

// small hardcoded position correction estimate to improve look of input nodes
const OUTPUT_TO_NODE_POSITION_CORRECTION = { top: -73, left: -3 };

/** converts an output connection link at the beginning of a workflow subset into an input step */
async function inputConnectionToStep(
    link: ConnectionOutputLink,
    allSteps: Record<number, Step>,
    searchStore: WorkflowSearchStore,
    allStepLabels: Set<string>,
    stepId: number,
): Promise<Step> {
    const outputStep = ensureDefined(allSteps[link.id]);
    const outputConnection = ensureDefined(outputStep.outputs.find((o) => o.name === link.output_name));
    const parameterType = (outputConnection as ParameterOutput).type;
    const parameterSubType = parameterType && parameterType !== "data" ? parameterType : undefined;

    // only places the new step, so an output that is not rendered falls back to its step's position
    const outputBounds = searchStore.getBoundsForItemCached(link.id, "output", link.output_name);
    const position = outputBounds
        ? {
              left: outputBounds.x + OUTPUT_TO_NODE_POSITION_CORRECTION.left,
              top: outputBounds.y + OUTPUT_TO_NODE_POSITION_CORRECTION.top,
          }
        : (outputStep.position ?? { left: 0, top: 0 });

    // a workflow input feeding the selection is copied, keeping its label, formats, restrictions and defaults
    if (isWorkflowInput(outputStep.type)) {
        const sourceLabel = outputStep.label;
        const label = sourceLabel
            ? uniqueLabel((count) => (count === 1 ? sourceLabel : `${sourceLabel} ${count}`), allStepLabels)
            : prettifyInputName(outputStep.type as WorkflowInputStepType, parameterSubType, allStepLabels);
        allStepLabels.add(label);

        const copiedInput: Step = {
            ...cloneRaw(outputStep),
            id: stepId,
            label,
            position,
            input_connections: {},
            workflow_outputs: [],
        };
        delete copiedInput.uuid;

        return copiedInput;
    }

    let type: WorkflowInputStepType = "data_input";
    let subType: ParameterSubType | undefined = undefined;

    if ((outputConnection as CollectionOutput).collection) {
        type = "data_collection_input";
    } else if (parameterSubType) {
        type = "parameter_input";
        subType = parameterSubType;
    }

    const label = prettifyInputName(type, subType, allStepLabels);
    allStepLabels.add(label);

    const baseStep = createNewStep(type, type, type, position);
    // carry over what the source output produces, so the generated input accepts the same thing
    const state: Record<string, unknown> = { optional: outputConnection.optional };
    if (type === "data_collection_input") {
        const collectionType = (outputConnection as CollectionOutput).collection_type;
        if (collectionType) {
            state.collection_type = collectionType;
        }
    } else if (type === "parameter_input") {
        state.parameter_type = subType;
        if ((outputConnection as ParameterOutput).multiple) {
            state.multiple = true;
        }
    }

    const response = await getModule(
        { name: type, type, content_id: type, tool_state: state },
        stepId,
        (_state: boolean) => {},
    );

    const updatedStep = {
        ...baseStep,
        label,
        id: stepId,
        tool_state: response.tool_state,
        inputs: response.inputs,
        outputs: response.outputs,
        config_form: response.config_form,
    };

    return updatedStep;
}

function prettifyOutputName(index: number, allOutputLabels: Set<string>) {
    return uniqueLabel((count) => `Subworkflow output ${count}`, allOutputLabels, index + 1);
}

/** converts a set of open ended connections at the end of a workflow subset to workflow outputs */
function outputConnectionsToWorkflowOutputs(
    steps: Step[],
    openConnections: { connection: ConnectionOutputLink; name: string; nodeId: number }[],
) {
    const newSteps = structuredClone(steps);
    const newConnections: OutputReconnectionMap = [];

    // outputs whose label this conversion created, as opposed to labels the user already gave them
    const generatedOutputs = new Set<string>();
    const outputKey = (stepId: number, outputName: string) => `${stepId}:${outputName}`;

    const allOutputLabels = new Set(
        steps.flatMap((step) => {
            if (step.workflow_outputs) {
                return step.workflow_outputs.flatMap((output) => (output.label ? [output.label] : []));
            } else {
                return [];
            }
        }),
    );

    openConnections.forEach(({ connection, name, nodeId }, index) => {
        const step = ensureDefined(newSteps.find((step) => step.id === connection.id));

        // subworkflow outputs are addressed by label, so every reconnected output needs one
        const existingOutput = step.workflow_outputs?.find((output) => output.output_name === connection.output_name);
        let newOutputName = existingOutput?.label;

        if (!newOutputName) {
            newOutputName = prettifyOutputName(index, allOutputLabels);
            allOutputLabels.add(newOutputName);
            generatedOutputs.add(outputKey(step.id, connection.output_name));

            if (existingOutput) {
                existingOutput.label = newOutputName;
            } else {
                step.workflow_outputs = step.workflow_outputs ?? [];
                step.workflow_outputs.push({
                    output_name: connection.output_name,
                    label: newOutputName,
                });
            }
        }

        const newConnection = {
            stepId: step.id,
            internalOutputName: connection.output_name,
            name,
            nodeId,
            generated: generatedOutputs.has(outputKey(step.id, connection.output_name)),
        };

        newConnections.push(newConnection);
    });

    return { steps: newSteps, connections: newConnections };
}

/** Labels are not stored here: they are read from the partial workflow, so renames only touch its steps */
export type InputReconnectionMap = {
    /** The outside output this input replaces */
    connection: ConnectionOutputLink;
    /** ID of the generated input step */
    stepId: number;
}[];

export type OutputReconnectionMap = {
    /** The moved step and its output, which the sub-workflow exposes under the output's label */
    stepId: number;
    internalOutputName: string;
    /** The outside step and its input that read the output */
    nodeId: number;
    name: string;
    /** Whether this conversion created the output's label */
    generated: boolean;
}[];

/** The label of a moved step's workflow output, which is the name of the sub-workflow output */
export function subworkflowOutputLabel(steps: Record<string, Step>, stepId: number, outputName: string) {
    const output = steps[stepId]?.workflow_outputs?.find((workflowOutput) => workflowOutput.output_name === outputName);
    return ensureDefined(output?.label);
}

export async function convertOpenConnections(
    selectedKeys: number[],
    allSteps: Record<number, Step>,
    searchStore: WorkflowSearchStore,
    { convertOutputs = true }: { convertOutputs?: boolean } = {},
) {
    // work on copies; the connections below are rewritten and must not touch the editor's steps
    const selection = selectedKeys.map((key) => cloneRaw(ensureDefined(allSteps[key])));
    const stepsWithCopiedSelection: Record<number, Step> = {
        ...allSteps,
        ...Object.fromEntries(selection.map((step) => [step.id, step])),
    };

    // convert input connections to input steps

    const openInputConnections = getOpenInputConnections(selectedKeys, stepsWithCopiedSelection);

    const allLabelsInSelection = new Set(
        selection.flatMap((step) => {
            if (step.label) {
                return [step.label];
            } else {
                return [];
            }
        }),
    );

    // one input step per distinct outside output
    const outputKey = (connection: ConnectionOutputLink) => `${connection.id}:${connection.output_name}`;
    const uniqueOpenConnections = [
        ...new Map(openInputConnections.map((connection) => [outputKey(connection), { ...connection }])).values(),
    ];

    // fresh ids, since one outside step can now produce several input steps
    const firstInputStepId = Math.max(-1, ...Object.values(allSteps).map((step) => step.id)) + 1;

    const inputBaseSteps = await Promise.all(
        uniqueOpenConnections.map((connection, index) =>
            inputConnectionToStep(connection, allSteps, searchStore, allLabelsInSelection, firstInputStepId + index),
        ),
    );

    const inputStepByOutput = new Map(
        uniqueOpenConnections.map((connection, index) => [outputKey(connection), ensureDefined(inputBaseSteps[index])]),
    );

    // point the copied steps' open connections at their input steps
    openInputConnections.forEach((connection) => {
        const inputStep = ensureDefined(inputStepByOutput.get(outputKey(connection)));
        connection.id = inputStep.id;
        connection.output_name = ensureDefined(inputStep.outputs[0]?.name);
    });

    const inputReconnectionMap: InputReconnectionMap = uniqueOpenConnections.map((connection, index) => ({
        connection,
        stepId: ensureDefined(inputBaseSteps[index]).id,
    }));

    // convert output connections to outputs

    const openOutputConnections = convertOutputs ? getOpenOutputConnections(selectedKeys, allSteps) : [];
    const { steps: modifiedSelection, connections: outputReconnectionMap } = outputConnectionsToWorkflowOutputs(
        selection,
        openOutputConnections,
    );

    return { stepArray: [...modifiedSelection, ...inputBaseSteps], inputReconnectionMap, outputReconnectionMap };
}
