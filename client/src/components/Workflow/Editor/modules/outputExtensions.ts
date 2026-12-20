import type { OutputTerminalSource, PostJobAction, PostJobActions } from "@/stores/workflowStepStore";

/** The datatypes of an output once the step's "change datatype" action, if it has one, is applied. */
export function effectiveOutputExtensions(output: OutputTerminalSource, postJobActions: PostJobActions): string[] {
    let changeDatatype: PostJobAction | undefined;
    if ("label" in output && postJobActions[`ChangeDatatypeAction${output.label}`]) {
        changeDatatype = postJobActions[`ChangeDatatypeAction${output.label}`];
    } else {
        changeDatatype = postJobActions[`ChangeDatatypeAction${output.name}`];
    }
    const extensions =
        changeDatatype?.action_arguments.newtype ||
        ("extensions" in output && output.extensions) ||
        ("type" in output && output.type) ||
        "unspecified";
    return Array.isArray(extensions) ? extensions : [extensions];
}
