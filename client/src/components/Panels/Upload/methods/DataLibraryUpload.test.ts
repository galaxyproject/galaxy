import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount, type Wrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import type { HDASummary } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { FileLibraryFolderItem, LibraryFolderContentsIndexResult, LibrarySummary } from "@/api/libraries";

import type { UploadMethodComponent } from "../types";

import DataLibraryUpload from "./DataLibraryUpload.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

const TIME = "2026-01-01T00:00:00";

const LIBRARY: LibrarySummary = {
    id: "library_1",
    name: "Shared Data",
    root_folder_id: "Ffolder_1",
    description: null,
    synopsis: null,
    model_class: "Library",
    create_time: TIME,
    create_time_pretty: TIME,
    deleted: false,
    public: true,
    can_user_add: false,
    can_user_manage: false,
    can_user_modify: false,
};

// The library dataset id and its LDDA id differ, as they do on most real servers.
const DATASET: FileLibraryFolderItem = {
    type: "file",
    id: "library_dataset_2",
    ldda_id: "ldda_7",
    name: "reads.fastq",
    file_ext: "fastqsanger",
    raw_size: 10,
    file_size: "10 bytes",
    create_time: TIME,
    update_time: TIME,
    date_uploaded: TIME,
    is_unrestricted: true,
    is_private: false,
    can_manage: false,
    deleted: false,
    state: "ok",
    tags: [],
};

const FOLDER_CONTENTS: LibraryFolderContentsIndexResult = {
    folder_contents: [DATASET],
    metadata: {
        total_rows: 1,
        can_add_library_item: false,
        can_modify_folder: false,
        folder_name: LIBRARY.name,
        folder_description: "",
        full_path: [[LIBRARY.root_folder_id, LIBRARY.name]],
        parent_library_id: LIBRARY.id,
    },
};

function serveLibraryAndRecordCopies() {
    const copyRequests: unknown[] = [];
    server.use(
        http.get("/api/libraries", ({ response }) => response(200).json([LIBRARY])),
        http.get("/api/folders/{folder_id}/contents", ({ response }) => response(200).json(FOLDER_CONTENTS)),
        http.post("/api/histories/{history_id}/contents/{type}s", async ({ request, response }) => {
            copyRequests.push(await request.json());
            return response(200).json({ id: "hda_1", name: DATASET.name, hid: 1 } as HDASummary);
        }),
    );
    return copyRequests;
}

async function clickText(wrapper: Wrapper<Vue>, selector: string, text: string) {
    const matches = wrapper.findAll(selector).filter((element) => element.text() === text);
    expect(matches.length).toBe(1);
    await matches.at(0).trigger("click");
    await flushPromises();
}

describe("DataLibraryUpload", () => {
    it("imports the selected library dataset by its library dataset id", async () => {
        const copyRequests = serveLibraryAndRecordCopies();
        const wrapper = mount(DataLibraryUpload as object, {
            propsData: { method: { id: "data-library" }, targetHistoryId: "history_1" },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        await flushPromises();

        await clickText(wrapper, "tbody td strong", LIBRARY.name);
        await clickText(wrapper, "tbody td span", DATASET.name);
        await clickText(wrapper, "button", "Add Selected Datasets (1)");
        // the parent's Start button calls the method's exposed startUpload
        (wrapper.vm as unknown as UploadMethodComponent).startUpload();
        await flushPromises();

        expect(copyRequests).toEqual([expect.objectContaining({ source: "library", content: DATASET.id })]);
    });
});
