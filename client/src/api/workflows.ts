import type { components } from "@/api/schema";
import { rethrowSimple } from "@/utils/simple-error";

import { GalaxyApi } from "./client";

export type Creator = components["schemas"]["Person"] | components["schemas"]["CreatorOrganization"];
export type BasedOnWork = components["schemas"]["BasedOnWork"];
export type RefactorRequestAction = components["schemas"]["RefactorRequest"]["actions"][number];
export type RefactorResponse = components["schemas"]["RefactorResponse"];
export type RefactorResponseActionExecution = RefactorResponse["action_executions"][number];
export type StoredWorkflowDetailed = components["schemas"]["StoredWorkflowDetailed"];
export type SubworkflowVersions = components["schemas"]["SubworkflowVersionsResponse"];
export type WorkflowStepTyped = StoredWorkflowDetailed["steps"][number];
export type WorkflowInputStepType = components["schemas"][
    | "InputDataStep"
    | "InputDataCollectionStep"
    | "InputParameterStep"]["type"];

//TODO: replace with generated schema model when available
export type WorkflowSummary = {
    model_class: string;
    id: string;
    latest_workflow_id: string;
    name: string;
    create_time: string;
    update_time: string;
    published: boolean;
    importable: boolean;
    deleted: boolean;
    hidden: boolean;
    tags: string[];
    latest_workflow_uuid: string;
    creator_deleted: boolean;
    annotations: string[];
    url: string;
    owner: string;
    source_type?: string;
    source_metadata: {
        url?: string;
        trs_server?: string;
        trs_tool_id?: string;
        trs_version_id?: string;
    };
    number_of_steps?: number;
    show_in_tool_panel: boolean;
};

// TODO: Use schema type once `/api/workflows/{workflow_id}/versions` is typed.
export interface WorkflowVersion {
    steps: number;
    update_time: string;
    version: number;
}

export type AnyWorkflow = WorkflowSummary | StoredWorkflowDetailed;

export type WorkflowSortBy = "create_time" | "update_time" | "name";

interface LoadWorkflowsOptions {
    sortBy: WorkflowSortBy;
    sortDesc: boolean;
    limit: number;
    offset: number;
    filterText: string;
    showPublished: boolean;
    /** Include workflows shared with the requesting user (required by the `is:shared_with_me` filter). */
    showShared?: boolean;
    /** List hidden workflows instead of visible ones (cannot be combined with `showShared`). */
    showHidden?: boolean;
    skipStepCounts: boolean;
}

export async function loadWorkflows({
    sortBy = "update_time",
    sortDesc = true,
    limit = 20,
    offset = 0,
    filterText = "",
    showPublished = false,
    showShared,
    showHidden,
    skipStepCounts = true,
}: LoadWorkflowsOptions): Promise<{ data: WorkflowSummary[]; totalMatches: number }> {
    const {
        response,
        data: workflows,
        error,
    } = await GalaxyApi().GET("/api/workflows", {
        params: {
            query: {
                sort_by: sortBy,
                sort_desc: sortDesc,
                limit,
                offset,
                search: filterText,
                show_published: showPublished,
                show_shared: showShared,
                show_hidden: showHidden,
                skip_step_counts: skipStepCounts,
            },
        },
    });

    if (error) {
        rethrowSimple(error);
    }

    const totalMatches = parseInt(response.headers.get("Total_matches") || "0", 10) || 0;
    const data = workflows as unknown as WorkflowSummary[];

    return { data, totalMatches };
}

export async function getWorkflowInfo(workflowId: string, version?: number, instance?: boolean) {
    const { data, error } = await GalaxyApi().GET("/api/workflows/{workflow_id}", {
        params: {
            path: {
                workflow_id: workflowId,
            },
            query: {
                version: version,
                instance: instance,
            },
        },
    });

    if (error) {
        rethrowSimple(error);
    }

    return data;
}

/** The versions a sub-workflow step using the workflow version `workflowId` can switch to. */
export async function getSubworkflowVersions(workflowId: string): Promise<SubworkflowVersions> {
    const { data, error } = await GalaxyApi().GET("/api/workflows/{workflow_id}/subworkflow_versions", {
        params: { path: { workflow_id: workflowId }, query: { instance: true } },
    });
    if (error) {
        rethrowSimple(error);
    }
    return data;
}

export async function refactor(
    id: string,
    actions: RefactorRequestAction[],
    style: string,
    dryRun = false,
    version?: number,
) {
    const { data, error } = await GalaxyApi().PUT("/api/workflows/{workflow_id}/refactor", {
        params: {
            path: { workflow_id: id },
        },
        body: {
            actions: actions,
            style: style,
            dry_run: dryRun,
            version: version,
        },
    });
    if (error) {
        rethrowSimple(error);
    }

    return data as RefactorResponse;
}

export async function undeleteWorkflow(id: string): Promise<WorkflowSummary> {
    const { data, error } = await GalaxyApi().POST("/api/workflows/{workflow_id}/undelete", {
        params: {
            path: {
                workflow_id: id,
            },
        },
    });

    if (error) {
        rethrowSimple(error);
    }

    return data as WorkflowSummary;
}

/** Removes the current user's own share of a workflow shared with them. */
export async function unshareWorkflowWithMe(id: string): Promise<void> {
    const { error } = await GalaxyApi().PUT("/api/workflows/{workflow_id}/unshare_with_me", {
        params: {
            path: {
                workflow_id: id,
            },
        },
    });

    if (error) {
        rethrowSimple(error);
    }
}

export function hasCreator(entry?: AnyWorkflow): entry is StoredWorkflowDetailed {
    return entry !== undefined && "creator" in entry && !!entry.creator;
}

export function hasVersion(entry: AnyWorkflow): entry is StoredWorkflowDetailed {
    return "version" in entry;
}
