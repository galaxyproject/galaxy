import { faBan, faCheck, faTimes } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/vue-fontawesome";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it } from "vitest";

import { makeLocalFileItem } from "@/composables/upload/testHelpers/uploadFixtures";
import type { UploadStatus } from "@/composables/upload/uploadItemTypes";

import { useUploadState } from "./uploadState";

import UploadProgressIndicator from "./UploadProgressIndicator.vue";

const localVue = getLocalVue();

// useUserLocalStorage is auto-mocked globally, so the upload state is a plain
// module-level ref shared with the component.
const uploadState = useUploadState();

function addUploads(statuses: UploadStatus[]) {
    statuses.forEach((status, i) => {
        const id = uploadState.addUploadItem(makeLocalFileItem({ name: `file-${i}.txt` }));
        if (status === "completed") {
            uploadState.updateProgress(id, 100);
        }
        uploadState.setStatus(id, status);
    });
}

function mountIndicator() {
    const wrapper = mount(UploadProgressIndicator as object, { localVue });
    // The status icon comes first; the stop button only renders while uploads are active.
    const icon = wrapper.findComponent(FontAwesomeIcon);
    return {
        text: wrapper.find(".status-text").text(),
        files: wrapper.find(".file-info").text(),
        iconClasses: icon.classes(),
    };
}

describe("UploadProgressIndicator", () => {
    beforeEach(() => {
        uploadState.clearAll();
    });

    it("reports a batch with a cancelled straggler as complete and names the cancellation", () => {
        addUploads(["completed", "completed", "completed", "completed", "completed", "cancelled"]);

        const summary = mountIndicator();

        expect(summary.text).toBe("Upload Complete");
        expect(summary.files).toBe("5/6 files, 1 cancelled");
        expect(summary.iconClasses).toEqual(expect.arrayContaining([`fa-${faCheck.iconName}`, "text-success"]));
    });

    it("reports a fully cancelled batch as cancelled without a success icon", () => {
        addUploads(["cancelled", "cancelled"]);

        const summary = mountIndicator();

        expect(summary.text).toBe("Uploads Cancelled");
        expect(summary.files).toBe("0/2 files, 2 cancelled");
        expect(summary.iconClasses).toEqual(expect.arrayContaining([`fa-${faBan.iconName}`, "text-muted"]));
    });

    it("reports errors over cancellations and completions", () => {
        addUploads(["completed", "error", "cancelled"]);

        const summary = mountIndicator();

        expect(summary.text).toBe("Upload Issues");
        expect(summary.files).toBe("1/3 files, 1 error, 1 cancelled");
        expect(summary.iconClasses).toEqual(expect.arrayContaining([`fa-${faTimes.iconName}`, "text-danger"]));
    });
});
