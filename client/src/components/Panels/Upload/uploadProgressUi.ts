import type { IconDefinition } from "@fortawesome/fontawesome-svg-core";
import {
    faBan,
    faCheck,
    faClock,
    faCloud,
    faExclamationTriangle,
    faLayerGroup,
    faSpinner,
    faTimes,
} from "@fortawesome/free-solid-svg-icons";

import { STATES } from "@/components/History/Content/model/states";
import type { UploadItem } from "@/composables/upload/uploadItemTypes";

import type { UploadMethod } from "./types";
import { getUploadMethod } from "./uploadMethodRegistry";
import type { BatchStatus, BatchWithProgress } from "./uploadState";

/**
 * Shared UI contract for progress indicators (files & batches)
 */
interface ProgressUiBase {
    icon: IconDefinition;
    textClass: string;
    barClass?: string;
    spin: boolean;
}

/**
 * UI representation of a single upload file
 */
export type FileProgressUi = ProgressUiBase;

/**
 * UI representation of a batch / collection upload
 */
export interface BatchProgressUi extends ProgressUiBase {
    label: string;
}

const FILE_PROGRESS_UI: Record<UploadItem["status"], FileProgressUi> = {
    queued: {
        icon: faClock,
        textClass: "text-muted",
        spin: false,
    },
    uploading: {
        icon: faSpinner,
        textClass: "text-primary",
        spin: true,
    },
    processing: {
        icon: faSpinner,
        textClass: "text-primary",
        spin: true,
    },
    completed: {
        icon: faCheck,
        textClass: "text-success",
        barClass: "bg-success",
        spin: false,
    },
    error: {
        icon: faTimes,
        textClass: "text-danger",
        barClass: "bg-danger",
        spin: false,
    },
    cancelled: {
        icon: faBan,
        textClass: "text-muted",
        barClass: "bg-secondary",
        spin: false,
    },
} as const;

export function getFileProgressUi(file: UploadItem): FileProgressUi {
    return FILE_PROGRESS_UI[file.status];
}

// These modes send no file bytes from the browser: Galaxy fetches or copies the data itself.
const TRANSFER_MESSAGES: Partial<Record<UploadItem["uploadMode"], string>> = {
    "paste-links": "Submitting import request",
    "remote-files": "Submitting import request",
    "data-library": "Copying from library",
};

const FILE_STATUS_MESSAGES: Record<UploadItem["status"], (file: UploadItem) => string | undefined> = {
    queued: () => "Queued",
    uploading: (file) => TRANSFER_MESSAGES[file.uploadMode] ?? "Uploading file",
    processing: (file) => STATES[file.datasetState ?? "new"]?.text ?? "Upload complete. Processing dataset…",
    completed: () => "Upload complete",
    error: () => undefined,
    cancelled: () => "Cancelled",
};

// A Galaxy task imports these, so there is no file transfer or dataset state to report.
const GALAXY_LINK_STATUS_MESSAGES: Partial<Record<UploadItem["status"], (host: string) => string>> = {
    queued: (host) => `Starting the import from ${host}`,
    uploading: (host) => `Starting the import from ${host}`,
    processing: (host) => `Importing from ${host}`,
    completed: (host) => `Imported from ${host}`,
};

export function getFileStatusMessage(file: UploadItem): string | undefined {
    if (file.uploadMode === "galaxy-link") {
        const linkMessage = GALAXY_LINK_STATUS_MESSAGES[file.status];
        if (linkMessage) {
            return linkMessage(file.sourceHost);
        }
    }
    return FILE_STATUS_MESSAGES[file.status](file);
}

const BATCH_PROGRESS_UI: Record<BatchStatus, (batch: BatchWithProgress) => BatchProgressUi> = {
    uploading: (batch) => ({
        icon: faLayerGroup,
        textClass: "text-primary",
        spin: false,
        label: `${batch.progress}% uploaded`,
    }),
    "creating-collection": () => ({
        icon: faSpinner,
        textClass: "text-primary",
        barClass: "bg-primary",
        spin: true,
        label: "Creating collection...",
    }),
    processing: () => ({
        icon: faSpinner,
        textClass: "text-primary",
        barClass: "bg-primary",
        spin: true,
        label: "Processing collection...",
    }),
    completed: () => ({
        icon: faCheck,
        textClass: "text-success",
        barClass: "bg-success",
        spin: false,
        label: "Collection created",
    }),
    error: () => ({
        icon: faExclamationTriangle,
        textClass: "text-danger",
        barClass: "bg-danger",
        spin: false,
        label: "Error",
    }),
    cancelled: () => ({
        icon: faBan,
        textClass: "text-muted",
        barClass: "bg-secondary",
        spin: false,
        label: "Cancelled",
    }),
} as const;

export function getBatchProgressUi(batch: BatchWithProgress): BatchProgressUi {
    return BATCH_PROGRESS_UI[batch.status](batch);
}

type UploadSummaryStatus =
    | "uploading"
    | "uploading-finalizing"
    | "finalizing"
    | "error"
    | "queued"
    | "cancelled"
    | "completed";

/**
 * UI representation of the overall upload queue (progress panel header)
 */
export interface UploadSummaryUi extends ProgressUiBase {
    label: string;
    /** File counts, e.g. "5/6 files, 1 cancelled" */
    countsLabel: string;
}

const UPLOAD_SUMMARY_UI: Record<UploadSummaryStatus, Omit<UploadSummaryUi, "countsLabel">> = {
    uploading: { ...FILE_PROGRESS_UI.uploading, label: "Uploading" },
    "uploading-finalizing": { ...FILE_PROGRESS_UI.uploading, label: "Uploading & Finalizing" },
    finalizing: { ...FILE_PROGRESS_UI.processing, label: "Finalizing" },
    error: { ...FILE_PROGRESS_UI.error, label: "Upload Issues" },
    queued: { ...FILE_PROGRESS_UI.queued, label: "Queued" },
    cancelled: { ...FILE_PROGRESS_UI.cancelled, label: "Uploads Cancelled" },
    completed: { ...FILE_PROGRESS_UI.completed, label: "Upload Complete" },
};

function getUploadSummaryStatus(uploads: UploadItem[]): UploadSummaryStatus {
    const has = (status: UploadItem["status"]) => uploads.some((u) => u.status === status);
    if (has("uploading")) {
        return has("processing") ? "uploading-finalizing" : "uploading";
    }
    if (has("processing")) {
        return "finalizing";
    }
    if (has("error")) {
        return "error";
    }
    if (has("queued")) {
        return "queued";
    }
    // Only completed and cancelled uploads remain: the queue counts as
    // complete unless nothing completed at all.
    return has("completed") ? "completed" : "cancelled";
}

/** Error and cancellation counts, e.g. ["1 error", "2 cancelled"]. */
function getIssueCounts(uploads: UploadItem[]): string[] {
    const errors = uploads.filter((u) => u.status === "error").length;
    const cancelled = uploads.filter((u) => u.status === "cancelled").length;
    const parts: string[] = [];
    if (errors > 0) {
        parts.push(`${errors} error${errors > 1 ? "s" : ""}`);
    }
    if (cancelled > 0) {
        parts.push(`${cancelled} cancelled`);
    }
    return parts;
}

/**
 * Get the summary shown above the upload list (status text, icon and counts).
 */
export function getUploadSummaryUi(uploads: UploadItem[]): UploadSummaryUi {
    const completed = uploads.filter((u) => u.status === "completed").length;
    const countsLabel = [`${completed}/${uploads.length} files`, ...getIssueCounts(uploads)].join(", ");
    return { ...UPLOAD_SUMMARY_UI[getUploadSummaryStatus(uploads)], countsLabel };
}

export interface UploadItemDisplayBadge {
    id: string;
    label: string;
    title: string;
    icon?: IconDefinition;
    variant: "info" | "secondary" | "primary" | "warning" | "danger";
}

export interface UploadItemDisplayInfo {
    icon?: IconDefinition;
    iconTitle?: string;
    badges: UploadItemDisplayBadge[];
    sourceUrl?: string;
}

/**
 * Get display information for an upload item (method icon, deferred badge, source URL, etc.).
 */
export function getUploadItemDisplayInfo(item: UploadItem): UploadItemDisplayInfo {
    const badges: UploadItemDisplayBadge[] = [];

    // Add deferred badge if applicable
    if (item.deferred) {
        badges.push({
            id: "deferred",
            label: "Deferred",
            title: "This file will be downloaded when needed by a job",
            icon: faCloud,
            variant: "info",
        });
    }

    // Get upload method icon and name
    const uploadMethod = getUploadMethod(item.uploadMode);

    return {
        icon: uploadMethod?.icon,
        iconTitle: uploadMethod?.name,
        badges,
        sourceUrl: getUploadItemSourceUrl(item),
    };
}

function getUploadItemSourceUrl(item: UploadItem): string | undefined {
    if (item.uploadMode !== "paste-links" && item.uploadMode !== "remote-files") {
        return undefined;
    }
    return item.url || undefined;
}

export interface BatchDisplayInfo {
    uploadModeSummary: string;
    hasMultipleModes: boolean;
    allDeferred: boolean;
}

/**
 * Batch with both progress tracking and uploads (used in progress view).
 * Re-exports the canonical type from uploadState for convenience.
 */
export type BatchWithProgressAndUploads = BatchWithProgress;

/**
 * Get aggregated display information for a batch (upload mode summary, deferred status).
 */
export function getBatchDisplayInfo(batch: BatchWithProgress): BatchDisplayInfo {
    const uploads = batch.uploads;
    const uploadModes = new Set(uploads.map((u: UploadItem) => u.uploadMode));
    const deferredCount = uploads.filter((u: UploadItem) => u.deferred).length;

    // Create summary of upload modes
    let uploadModeSummary: string;
    if (uploadModes.size === 1) {
        const mode = Array.from(uploadModes)[0] as UploadMethod;
        const methodConfig = getUploadMethod(mode);
        uploadModeSummary = methodConfig?.name || mode;
    } else {
        // Multiple modes - show counts by type
        const modeCounts = new Map<string, number>();
        uploads.forEach((u: UploadItem) => {
            const count = modeCounts.get(u.uploadMode) || 0;
            modeCounts.set(u.uploadMode, count + 1);
        });

        const summaryParts: string[] = [];
        modeCounts.forEach((count, mode) => {
            const methodConfig = getUploadMethod(mode as UploadMethod);
            const name = methodConfig?.name || mode;
            summaryParts.push(`${count} ${name}`);
        });
        uploadModeSummary = summaryParts.join(", ");
    }

    return {
        uploadModeSummary,
        hasMultipleModes: uploadModes.size > 1,
        allDeferred: deferredCount === uploads.length && uploads.length > 0,
    };
}

/**
 * Get progress breakdown summary for a batch (e.g., "3/5 completed, 1 error").
 */
export function getBatchProgressSummary(batch: BatchWithProgress): string {
    const total = batch.uploads.length;
    const completed = batch.uploads.filter((u: UploadItem) => u.status === "completed").length;

    return [`${completed}/${total} completed`, ...getIssueCounts(batch.uploads)].join(", ");
}
