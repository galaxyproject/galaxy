import { faBan, faCheck, faClock, faSpinner, faTimes } from "@fortawesome/free-solid-svg-icons";
import { describe, expect, it } from "vitest";

import {
    makeLibraryItem,
    makeLocalFileItem,
    makeRemoteFilesItem,
    makeUrlItem,
} from "@/composables/upload/testHelpers/uploadFixtures";
import type { NewUploadItem, UploadStatus } from "@/composables/upload/uploadItemTypes";

import { getFileStatusMessage, getUploadItemDisplayInfo, getUploadSummaryUi } from "./uploadProgressUi";

function withState<T extends NewUploadItem>(item: T) {
    return {
        ...item,
        id: "upload-1",
        status: "queued" as const,
        progress: 0,
        createdAt: 0,
        datasetIds: [] as string[],
    };
}

describe("getUploadItemDisplayInfo sourceUrl", () => {
    it.each([
        ["paste-links", withState(makeUrlItem())],
        ["remote-files", withState(makeRemoteFilesItem())],
    ])("exposes the URL for %s uploads", (_, item) => {
        expect(getUploadItemDisplayInfo(item).sourceUrl).toBe("url" in item ? item.url : undefined);
    });

    it("omits the URL for local-file uploads", () => {
        expect(getUploadItemDisplayInfo(withState(makeLocalFileItem())).sourceUrl).toBeUndefined();
    });
});

describe("getFileStatusMessage for imports from another Galaxy", () => {
    const linkItem: NewUploadItem = {
        uploadMode: "galaxy-link",
        name: "reads.bed",
        sourceHost: "usegalaxy.eu",
        size: 0,
        targetHistoryId: "hist_1",
        dbkey: "?",
        extension: "auto",
        spaceToTab: false,
        toPosixLines: false,
        autoDecompress: false,
        deferred: false,
    };

    it.each([
        ["queued", "Starting the import from usegalaxy.eu"],
        ["processing", "Importing from usegalaxy.eu"],
        ["completed", "Imported from usegalaxy.eu"],
    ] as const)("says what a %s import is doing", (status, message) => {
        expect(getFileStatusMessage({ ...withState(linkItem), status })).toBe(message);
    });
});

describe("getFileStatusMessage while uploading", () => {
    it.each([
        ["paste-links", withState(makeUrlItem())],
        ["remote-files", withState(makeRemoteFilesItem())],
    ])("does not claim a file transfer for %s imports", (_, item) => {
        expect(getFileStatusMessage({ ...item, status: "uploading" })).toBe("Submitting import request");
    });

    it("reports a copy for data-library imports", () => {
        expect(getFileStatusMessage({ ...withState(makeLibraryItem()), status: "uploading" })).toBe(
            "Copying from library",
        );
    });

    it("reports a file transfer for local-file uploads", () => {
        expect(getFileStatusMessage({ ...withState(makeLocalFileItem()), status: "uploading" })).toBe("Uploading file");
    });
});

describe("getUploadSummaryUi", () => {
    const spinner = { icon: faSpinner, textClass: "text-primary", spin: true };
    const check = { icon: faCheck, textClass: "text-success", spin: false };
    const cross = { icon: faTimes, textClass: "text-danger", spin: false };
    const clock = { icon: faClock, textClass: "text-muted", spin: false };
    const ban = { icon: faBan, textClass: "text-muted", spin: false };

    const cases: [UploadStatus[], string, string, typeof spinner][] = [
        [["uploading", "queued"], "Uploading", "0/2 files", spinner],
        [["uploading", "processing"], "Uploading & Finalizing", "0/2 files", spinner],
        [["uploading", "error"], "Uploading", "0/2 files, 1 error", spinner],
        [["processing", "completed"], "Finalizing", "1/2 files", spinner],
        [["processing", "error", "cancelled"], "Finalizing", "0/3 files, 1 error, 1 cancelled", spinner],
        [["error", "queued"], "Upload Issues", "0/2 files, 1 error", cross],
        [["completed", "error", "error", "cancelled"], "Upload Issues", "1/4 files, 2 errors, 1 cancelled", cross],
        [["queued", "queued"], "Queued", "0/2 files", clock],
        [["queued", "completed", "cancelled"], "Queued", "1/3 files, 1 cancelled", clock],
        [["completed", "completed"], "Upload Complete", "2/2 files", check],
        [["completed", "cancelled"], "Upload Complete", "1/2 files, 1 cancelled", check],
        [["cancelled", "cancelled"], "Uploads Cancelled", "0/2 files, 2 cancelled", ban],
    ];

    it.each(cases)("summarizes %j as %s", (statuses, label, countsLabel, ui) => {
        const uploads = statuses.map((status) => ({ ...withState(makeLocalFileItem()), status }));

        expect(getUploadSummaryUi(uploads)).toMatchObject({ label, countsLabel, ...ui });
    });
});
