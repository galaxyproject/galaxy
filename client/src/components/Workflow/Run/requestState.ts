import type { FormParameterTypes } from "@/components/Form/parameterTypes";

/**
 * Convert a landing request's value for a workflow parameter to one a run request accepts. Landing requests may hold
 * a number for a text input or "yes" for a boolean, and the form submits an untouched value as it was given.
 */
export function toParameterValue(type: FormParameterTypes, value: unknown): unknown {
    if (value === null || value === undefined || value === "") {
        return value;
    }
    if (type === "boolean") {
        return ["true", "yes", "on", "1"].includes(String(value).toLowerCase());
    }
    if (["text", "select", "color", "directory_uri"].includes(type)) {
        return Array.isArray(value) ? value.map(String) : String(value);
    }
    return value;
}
