import type { components, GalaxyApiPaths } from "@/api/schema";
import type { ToolFormConfig } from "@/api/tools";
import type { FormData } from "@/components/Form/composables/useFormState";
import { ApiError, rethrowSimple, rethrowSimpleWithStatus } from "@/utils/simple-error";

import { GalaxyApi } from "./client";
import { RETRY_ON_429_HEADER } from "./client/rateLimiter";

export type JobDestinationParams = components["schemas"]["JobDestinationParams"];
export type ShowFullJobResponse = components["schemas"]["ShowFullJobResponse"];
export type JobBaseModel = components["schemas"]["JobBaseModel"];
export type JobState = components["schemas"]["JobState"];
export type JobConsoleOutput = components["schemas"]["JobConsoleOutput"];
export type JobDetails = components["schemas"]["ShowFullJobResponse"] | components["schemas"]["EncodedJobDetails"];
export type JobInputSummary = components["schemas"]["JobInputSummary"];
export type JobDisplayParametersSummary = components["schemas"]["JobDisplayParametersSummary"];
export type JobMetric = components["schemas"]["JobMetric"];
export type JobRequest = components["schemas"]["JobRequest"];
export type JobsQueryParams = GalaxyApiPaths["/api/jobs"]["get"]["parameters"]["query"];
type JobIndexSortByEnum = components["schemas"]["JobIndexSortByEnum"];

export type JobMessage =
    | components["schemas"]["ExitCodeJobMessage"]
    | components["schemas"]["RegexJobMessage"]
    | components["schemas"]["MaxDiscoveredFilesJobMessage"]
    | components["schemas"]["OutputCollectionSecurityJobMessage"]
    | components["schemas"]["OutputDiscoveryJobMessage"]
    | components["schemas"]["StdioReadErrorJobMessage"]
    | components["schemas"]["UnknownDatatypeJobMessage"]
    | components["schemas"]["RuntimeEnvironmentWarningJobMessage"];

export type JobFetchExtraParams = Omit<NonNullable<JobsQueryParams>, "limit" | "offset" | "order_by">;

export const NON_TERMINAL_STATES = [
    "new",
    "queued",
    "running",
    "finishing",
    "waiting",
    "paused",
    "resubmitted",
    "upload",
    "deleting",
];
export const ERROR_STATES = ["error", "deleted", "failed"];
export const TERMINAL_STATES = ["ok", "skipped", "stop"].concat(ERROR_STATES);

/** Every job state, keyed in display order; `satisfies` fails typecheck when the schema adds one. */
const JOB_STATE_ORDER = {
    new: true,
    resubmitted: true,
    upload: true,
    waiting: true,
    queued: true,
    running: true,
    finishing: true,
    paused: true,
    stop: true,
    stopped: true,
    ok: true,
    skipped: true,
    error: true,
    failed: true,
    deleting: true,
    deleted: true,
} satisfies Record<JobState, true>;

/** All the states a job can be in, ordered from "just created" to "done", for display in filters. */
export const JOB_STATES = Object.keys(JOB_STATE_ORDER) as JobState[];

export interface JobResponse {
    produces_entry_points?: boolean;
    jobs: Array<JobBaseModel | ShowFullJobResponse>;
    outputs: {
        hid: number;
        name: string;
        history_content_type: "dataset";
        id: string;
    }[]; // TODO: This is temporary, adjust when API response is typed
    output_collections: {
        hid: number;
        name: string;
        history_content_type: "dataset_collection";
        id: string;
    }[]; // TODO: This is temporary, adjust when API response is typed
    // implicit_collections // TODO: Add when API response is typed
    errors?: any;
}
export interface ResponseVal {
    jobDef: JobRequest;
    jobResponse: JobResponse;
}

export interface SubmitToolJobParams {
    jobDef: JobRequest;
    formConfig: ToolFormConfig;
    formData: FormData;
}

/**
 * Delete/Stop a job.
 * @param jobId The ID of the job to delete.
 * @param message An optional message to be set on the job and output dataset(s) to explain the reason for stopping.
 * @returns A promise that resolves to a boolean indicating whether the job was successfully deleted or job was already in a terminal state.
 */
export async function deleteJob(jobId: string, message?: string): Promise<boolean> {
    const { data, error, response } = await GalaxyApi().DELETE("/api/jobs/{job_id}", {
        params: { path: { job_id: jobId } },
        body: message ? { message } : undefined,
        // Stopping a job is safe to repeat, so let the rate limiter retry it.
        headers: { [RETRY_ON_429_HEADER]: "1" },
    });

    if (error) {
        rethrowSimpleWithStatus(error, response);
    }

    return data;
}

/**
 * Fetch the outputs of a job.
 * @param jobId The ID of the job whose outputs are to be fetched.
 * @returns A promise that resolves to the dataset or dataset collection outputs of the job.
 */
export async function fetchJobOutputs(jobId: string) {
    const { data, error } = await GalaxyApi().GET("/api/jobs/{job_id}/outputs", {
        params: { path: { job_id: jobId } },
    });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

/**
 * Submit a job request (for Celery enabled tool requests).
 * @param jobRequest Job request object containing the details of the job to be submitted.
 * @returns A promise that resolves to the `task_result` and `tool_request_id` of the submitted job.
 */
export async function submitJobRequest(jobRequest: JobRequest) {
    const { data, error } = await GalaxyApi().POST("/api/jobs", {
        body: jobRequest,
    });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

/** Stops at most this many jobs at once, so bulk stops stay under proxy rate limits. */
const STOP_JOBS_CONCURRENCY = 4;

export interface StopJobsResult {
    stopped: string[];
    failed: { jobId: string; error: Error }[];
}

/**
 * Stop several jobs with bounded concurrency. The GalaxyApi rate limiter retries
 * rate-limited stops; once one gives up, queued jobs fail with its error unsent.
 * Never rejects: failures are collected per job.
 * @param onProgress Called with the number of jobs handled so far.
 */
export async function stopJobs(
    jobIds: string[],
    message?: string,
    onProgress?: (done: number) => void,
): Promise<StopJobsResult> {
    const result: StopJobsResult = { stopped: [], failed: [] };
    const queue = [...jobIds];
    let rateLimitError: Error | undefined;

    async function worker() {
        let jobId;
        while ((jobId = queue.shift()) !== undefined) {
            try {
                if (rateLimitError) {
                    throw rateLimitError;
                }
                await deleteJob(jobId, message);
                result.stopped.push(jobId);
            } catch (error) {
                const failure = error instanceof Error ? error : new Error(String(error));
                if (failure instanceof ApiError && failure.status === 429) {
                    rateLimitError = failure;
                }
                result.failed.push({ jobId, error: failure });
            }
            onProgress?.(result.stopped.length + result.failed.length);
        }
    }

    await Promise.all(Array.from({ length: Math.min(STOP_JOBS_CONCURRENCY, jobIds.length) }, worker));
    return result;
}

/**
 * Fetch a page of jobs.
 *
 * @param offset Return jobs starting from this position
 * @param limit Maximum number of jobs to return
 * @param extraProps Additional query params, e.g. `user_id` or the filters built by `jobsFilterParams`
 * @param orderBy How to sort/paginate the results. Defaults to `update_time`
 * @returns A tuple of the list of jobs, the total number of matching jobs, and the server's clock
 * time (ms, from the `Date` header; `undefined` if absent) for building time cursors
 */
export async function fetchJobs(
    offset = 0,
    limit = 20,
    extraProps?: JobFetchExtraParams,
    orderBy: JobIndexSortByEnum = "update_time",
) {
    const params: JobsQueryParams = {
        limit,
        offset,
        order_by: orderBy,
        include_total_count: true,
        ...extraProps,
    };

    const { data, error, response } = await GalaxyApi().GET("/api/jobs", { params: { query: params } });

    if (error) {
        rethrowSimple(error);
    }

    const totalMatches = parseInt(response.headers.get("total_matches") ?? "0");
    const serverTime = Date.parse(response.headers.get("date") ?? "");
    return [data, totalMatches, Number.isNaN(serverTime) ? undefined : serverTime] as const;
}
