import { type components, GalaxyApi } from "@/api";
import { rethrowSimple } from "@/utils/simple-error";

export type InferenceSourceUsage = components["schemas"]["InferenceSourceUsage"];
export type InferenceUsageRecord = components["schemas"]["InferenceUsageRecord"];
export type InferenceUserUsage = components["schemas"]["InferenceUserUsage"];

export async function fetchCurrentUserInferenceUsage(): Promise<InferenceSourceUsage[]> {
    const { data, error } = await GalaxyApi().GET("/api/users/{user_id}/inference_usage", {
        params: { path: { user_id: "current" } },
    });

    if (error) {
        rethrowSimple(error);
    }

    return data;
}

export async function fetchCurrentUserDailyInferenceUsage(query?: {
    start_date?: string;
    end_date?: string;
}): Promise<InferenceUsageRecord[]> {
    const { data, error } = await GalaxyApi().GET("/api/users/{user_id}/inference_usage/daily", {
        params: { path: { user_id: "current" }, query },
    });

    if (error) {
        rethrowSimple(error);
    }

    return data;
}

export async function fetchAdminInferenceUsage(query?: {
    start_date?: string;
    end_date?: string;
    limit?: number;
    offset?: number;
}): Promise<InferenceUserUsage[]> {
    const { data, error } = await GalaxyApi().GET("/api/inference_usage", {
        params: { query },
    });

    if (error) {
        rethrowSimple(error);
    }

    return data;
}
