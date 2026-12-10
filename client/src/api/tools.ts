import { type components, GalaxyApi } from "@/api";
import { ERROR_STATES, type ShowFullJobResponse } from "@/api/jobs";
import type { ServiceCredentialsContext } from "@/api/userCredentials";
import type { FormInputNode } from "@/components/Form/composables/useFormState";
import type { Tool, ToolPanelItem, ToolSection, ToolSectionLabel } from "@/stores/toolStore";
import { errorMessageAsString, rethrowSimple } from "@/utils/simple-error";

export type HdcaUploadTarget = components["schemas"]["HdcaDataItemsTarget"];
export type HdasUploadTarget = components["schemas"]["DataElementsTarget"];
export type FetchDataPayload = components["schemas"]["FetchDataPayload"];
export type FileDataElement = components["schemas"]["FileDataElement"];
export type PastedDataElement = components["schemas"]["PastedDataElement"];
export type UrlDataElement = components["schemas"]["UrlDataElement"];
export type CompositeDataElement = components["schemas"]["CompositeDataElement"];
export type FetchDatasetHash = components["schemas"]["FetchDatasetHash"];
export type NestedElement = components["schemas"]["NestedElement"];
export type NestedElementItems = NestedElement["elements"];
export type NestedElementItem = NestedElementItems[number];
export type FetchTargets = FetchDataPayload["targets"];
export type AnyFetchTarget = FetchTargets[number];
export type ToolRequestDetailedModel = components["schemas"]["ToolRequestDetailedModel"];
export type ToolDataInput = components["schemas"]["ToolDataInput"];
export type ToolOutputsPreviewRequest = components["schemas"]["ToolOutputsPreviewRequest"];
export type ToolOutputsPreview = components["schemas"]["ToolOutputsPreview"];
export type ToolOutputPreview = components["schemas"]["ToolOutputPreview"];
export type ToolOutputActions = components["schemas"]["ToolOutputActions"];

export type ApiDataElement = FileDataElement | PastedDataElement | UrlDataElement;

export interface ToolIdentifier {
    toolId: string;
    toolVersion: string;
}

/**
 * The tool-form "build" model returned by `updateToolFormData` /
 * `getToolFormData` in `client/src/components/Tool/services.js`
 * (POST or GET `/api/tools/{id}/build`, or `/api/jobs/{jobId}/build_for_rerun`).
 *
 * TODO: Replace with generated schema once the backend models are typed and we can use them directly.
 */
export interface ToolFormConfig extends Tool {
    /** Present for dynamic (user-defined) tools. */
    uuid?: string;
    inputs: FormInputNode[];
    /** Per-parameter backend validation errors, keyed by dotted name; nulled out client-side once the user edits. */
    errors: Record<string, unknown> | null;
    /** Dumped-to-JSON tool state (encoded ids, `src` dicts), keyed by dotted name. */
    state_inputs: Record<string, unknown>;
    /** Non-fatal state warnings from `check_and_update_param_values`, or null. */
    warnings: Record<string, unknown> | null;
    /** Tool-version mismatch / rerun message; empty string when there is none. */
    message: string;
    /** Static tool-level configuration errors (bad XML etc.), or null. */
    tool_errors: Record<string, unknown> | null;
    /** Required service credentials for this tool; `[]` when none. */
    credentials: ServiceCredentialsContext[];
    /** Encoded id of the source job when built for rerun, else null. */
    job_id: string | null;
    /** Whether the source job's outputs can be remapped, else null. */
    job_remap: boolean | "job_produced_collection_elements" | null;
    /** Credentials context captured at the time the source job was created. */
    job_credentials_context: Record<string, unknown> | null;
    /** Output changes asked for the source job, by output name, when built for rerun of a tool that shows them. */
    job_output_actions?: Record<string, ToolOutputActions> | null;
    /** Names of all outputs of the tool, also of ones its filters can leave out. */
    output_names?: string[];
    /** Encoded id of the history the form is bound to, else null. */
    history_id: string | null;
    /** Submission target URL. */
    action: string;
    /** Form submission method, e.g. `post`. */
    method: string;
    enctype: string;
    /** How the tool renders its interface, e.g. `tabular`. */
    display?: string;
    has_parameters?: boolean;
}

export function getToolKey(toolId: string, toolVersion: string): string {
    return `${toolId}@${toolVersion}`;
}

export function urlDataElement(identifier: string, uri: string): UrlDataElement {
    const element: UrlDataElement = {
        src: "url",
        url: uri,
        name: identifier,
        // these shouldn't be required but the way our model -> ts stuff works it is...
        auto_decompress: false,
        dbkey: "?",
        ext: "auto",
        to_posix_lines: false,
        deferred: false,
        space_to_tab: false,
    };
    return element;
}

export function nestedElement(identifier: string, elements: NestedElement["elements"]) {
    const nestedElement: NestedElement = {
        name: identifier,
        elements: elements,
        auto_decompress: false,
        dbkey: "?",
        ext: "auto",
        to_posix_lines: false,
        deferred: false,
        space_to_tab: false,
    };
    return nestedElement;
}

/**
 * Get the data inputs of the tools the user can see, by tool id, optionally of one `tool_type` only.
 * Tools without data inputs are left out.
 */
export async function fetchToolDataInputs(toolType?: string): Promise<Record<string, ToolDataInput[]>> {
    const { data, error } = await GalaxyApi().GET("/api/tools/data_inputs", {
        params: { query: { tool_type: toolType } },
    });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

/** Describe the outputs a tool request would create, without running the tool. */
export async function previewToolOutputs(
    request: ToolOutputsPreviewRequest,
    signal?: AbortSignal,
): Promise<ToolOutputsPreview> {
    const { data, error } = await GalaxyApi().POST("/api/tools/outputs_preview", { body: request, signal });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

export async function fetchDatasetsToResponse(payload: FetchDataPayload) {
    const { data } = await GalaxyApi().POST("/api/tools/fetch", {
        body: payload,
    });
    return data as FetchDataResponse;
}

export async function fetchDatasetsToJobId(payload: FetchDataPayload) {
    return fetchResponseToJobId(await fetchDatasetsToResponse(payload));
}

/**
 * Fetches datasets into Galaxy via the /api/tools/fetch endpoint.
 * Uses callback-based result handling for upload trackers.
 *
 * @param payload - The fetch data payload defining datasets to import
 * @param callbacks - Optional callbacks for success/error/progress events
 * @param signal - Optional AbortSignal to cancel the request
 */
export async function fetchDatasets(
    payload: FetchDataPayload,
    callbacks: FetchDatasetsCallbacks = {},
    signal?: AbortSignal,
): Promise<void> {
    try {
        const { data, error } = await GalaxyApi().POST("/api/tools/fetch", {
            body: payload,
            signal,
        });

        if (error) {
            throw new Error(error.err_msg || "Upload request failed");
        }

        callbacks.success?.(data as FetchDataResponse);
    } catch (error) {
        if (signal?.aborted) {
            return;
        }
        const errorMessage = errorMessageAsString(error);
        callbacks.error?.(errorMessage);
    }
}

// TODO: The response is not modeled yet in the FastAPI route for /api/tools/fetch
// so we define a minimal interface here for our needs.
// Once the route is properly modeled, we can replace this minimal placeholder interface.
export interface FetchDataResponse {
    jobs: { id: string }[];
    outputs?: unknown;
    /** Created dataset collection instances (e.g. from direct HDCA creation). Not nested under `outputs`. */
    output_collections?: unknown;
}

/**
 * Callback functions for dataset fetch/upload lifecycle events.
 */
export interface FetchDatasetsCallbacks {
    /** Called when the request completes successfully */
    success?: (response: FetchDataResponse) => void;
    /** Called when an error occurs */
    error?: (error: string | Error) => void;
    /** Called with warning messages */
    warning?: (message: string) => void;
    /** Called with progress percentage (0-100) for uploads */
    progress?: (percentage: number) => void;
}

export function fetchResponseToJobId(response: FetchDataResponse) {
    return response.jobs[0]!.id;
}

export function fetchJobErrorMessage(jobDetails: ShowFullJobResponse): string | undefined {
    const stderr = jobDetails.stderr;
    let errorMessage: string | undefined = undefined;
    if (stderr) {
        errorMessage = "An error was encountered while running your upload job. ";
        if (stderr.indexOf("binary file contains inappropriate content") > -1) {
            errorMessage +=
                "The problem may be that the batch uploader will not automatically decompress your files the way the normal uploader does, please specify a correct extension or upload decompressed data.";
        }
        errorMessage += "Upload job completed with standard error: " + stderr;
    } else if (ERROR_STATES.indexOf(jobDetails.state) !== -1) {
        errorMessage =
            "Unknown error encountered while running your data import job, this could be a server issue or a problem with the upload definition.";
    }
    return errorMessage;
}

// TODO: Once the backend models are typed, make sure these type guards are correct.
export function isTool(section: ToolPanelItem): section is Tool {
    return !isToolSection(section) && !isToolSectionLabel(section);
}
export function isToolSection(section: ToolPanelItem): section is ToolSection {
    return (section as ToolSection).tools !== undefined || (section as ToolSection).elems !== undefined;
}
export function isToolSectionLabel(section: ToolPanelItem): section is ToolSectionLabel {
    return (
        (section as ToolSectionLabel).text !== undefined &&
        (section as ToolSectionLabel).model_class === "ToolSectionLabel"
    );
}
