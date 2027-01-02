import { schemaToInterface } from "schema-to-ts";
import { parse } from "yaml";

import { GalaxyApi } from "@/api";
import { errorMessageAsString } from "@/utils/simple-error";

import type { UserToolProblem } from "./toolSourceProblems";

export interface ToolSourceCheck {
    problems: UserToolProblem[];
    /** `err_msg` of a validate or runtime_model request the server answered with an error. */
    requestError?: string;
    /** TypeScript for the tool's `inputs`; absent when the runtime model was not fetched. */
    schemaInterface?: string;
}

async function fetchRuntimeSchema(toolSource: any, signal?: AbortSignal) {
    return GalaxyApi().POST("/api/unprivileged_tools/runtime_model", {
        body: {
            active: true,
            hidden: false,
            representation: toolSource,
            src: "representation",
        },
        signal,
    });
}

/** POSTs the body save sends; returns GalaxyApi's `{ data, error }`. */
export async function validateToolSource(representation: unknown, signal?: AbortSignal) {
    return GalaxyApi().POST("/api/unprivileged_tools/validate", {
        body: { src: "representation", representation, active: true, hidden: false },
        signal,
    });
}

function isMapping(value: unknown): value is Record<string, unknown> {
    return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Asks the server what is wrong with the tool `source` parses to, and for the types of its inputs once it
 * passes the schema. A request that gets no answer leaves the caller with no server problems, not a failure.
 */
export async function checkToolSource(source: string, signal?: AbortSignal): Promise<ToolSourceCheck> {
    let representation: unknown;
    try {
        // The call save makes, so the form checked is the form save would send.
        representation = parse(source);
    } catch {
        return { problems: [] };
    }
    // An empty or half-started buffer is not a tool yet, and the server would only say so on line 1.
    if (!isMapping(representation)) {
        return { problems: [] };
    }

    let validated;
    try {
        validated = await validateToolSource(representation, signal);
    } catch {
        return { problems: [] };
    }
    if (validated.error) {
        return { problems: [], requestError: errorMessageAsString(validated.error) };
    }
    const { problems, stage } = validated.data;
    // runtime_model takes the typed tool and refuses anything that fails the schema.
    if (stage !== "rest") {
        return { problems };
    }

    let runtime;
    try {
        runtime = await fetchRuntimeSchema(representation, signal);
    } catch {
        return { problems };
    }
    if (runtime.error) {
        return { problems, requestError: errorMessageAsString(runtime.error) };
    }
    return { problems, schemaInterface: await schemaToInterface(runtime.data as any) };
}
