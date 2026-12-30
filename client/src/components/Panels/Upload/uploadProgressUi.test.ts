import { faBan, faCheck, faClock, faSpinner, faTimes } from "@fortawesome/free-solid-svg-icons";
import { describe, expect, it } from "vitest";

import {
    makeLibraryItem,
    makeLocalFileItem,
    makeRemoteFilesItem,
    makeUrlItem,
    withUploadState,
} from "@/composables/upload/testHelpers/uploadFixtures";
import type { NewUploadItem, UploadStatus } from "@/composables/upload/uploadItemTypes";

import { getFileStatusMessage, getUploadItemDisplayInfo, getUploadSummaryUi } from "./uploadProgressUi";

describe("getUploadItemDisplayInfo sourceUrl", () => {
    it.each([
        ["paste-links", makeUrlItem({ url: "http://example.com/file.txt" }), "http://example.com/file.txt"],
        ["remote-files", makeRemoteFilesItem({ url: "ftp://server/file.txt" }), "ftp://server/file.txt"],
    ])("exposes the URL for %s uploads", (_mode, item, expectedUrl) => {
        expect(getUploadItemDisplayInfo(withUploadState(item)).sourceUrl).toBe(expectedUrl);
    });

    it("omits the URL for local-file uploads", () => {
        expect(getUploadItemDisplayInfo(withUploadState(makeLocalFileItem())).sourceUrl).toBeUndefined();
    });

    it("omits the API URL of data-library uploads", () => {
        const item = makeLibraryItem({ url: "/api/libraries/lib_1/datasets/ldda_1" });

        expect(getUploadItemDisplayInfo(withUploadState(item)).sourceUrl).toBeUndefined();
    });
});

describe("getFileStatusMessage", () => {
    const galaxyLinkItem: NewUploadItem = {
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
    ] as const)("says what a %s import from another Galaxy is doing", (status, message) => {
        expect(getFileStatusMessage(withUploadState(galaxyLinkItem, { status }))).toBe(message);
    });

    it.each([
        ["Submitting import request", "paste-links", makeUrlItem()],
        ["Submitting import request", "remote-files", makeRemoteFilesItem()],
        ["Copying from library", "data-library", makeLibraryItem()],
        ["Uploading file", "local-file", makeLocalFileItem()],
    ])("says '%s' while a %s item is uploading", (message, _mode, item) => {
        expect(getFileStatusMessage(withUploadState(item, { status: "uploading" }))).toBe(message);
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
        const uploads = statuses.map((status) => withUploadState(makeLocalFileItem(), { status }));

        expect(getUploadSummaryUi(uploads)).toMatchObject({ label, countsLabel, ...ui });
    });
});
