import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { makeUrlItem } from "@/composables/upload/testHelpers/uploadFixtures";

import type { BatchWithProgressAndUploads } from "./uploadProgressUi";

import BatchUploadGroup from "./BatchUploadGroup.vue";

const localVue = getLocalVue();
const router = injectTestRouter(localVue);
const { server, http } = useServerMock();

server.use(http.get("/api/configuration", ({ response }) => response(200).json({})));

function mountExpandedBatch() {
    const upload = {
        ...makeUrlItem({ name: "reads.fastq" }),
        id: "upload-1",
        status: "uploading",
        progress: 10,
        createdAt: 0,
    };
    const batch = { id: "batch-1", name: "Reads", type: "list", status: "uploading", progress: 10, uploads: [upload] };
    return mount(BatchUploadGroup as object, {
        propsData: { batch: batch as unknown as BatchWithProgressAndUploads, expanded: true },
        localVue,
        pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        router,
        stubs: { CopyToClipboard: true, FontAwesomeIcon: true, SwitchToHistoryLink: true, UtcDate: true },
    });
}

describe("BatchUploadGroup", () => {
    it("toggles from its title, but not from the files it lists", async () => {
        const wrapper = mountExpandedBatch();

        await wrapper.get(".batch-uploads .file-name").trigger("click");
        expect(wrapper.emitted("toggle")).toBeUndefined();

        await wrapper.get(".batch-name").trigger("click");
        expect(wrapper.emitted("toggle")).toHaveLength(1);
    });
});
