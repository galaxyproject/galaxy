import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { createWrapper, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import HistoryDatasetPicker from "./HistoryDatasetPicker.vue";

const localVue = getLocalVue();

const { server, http } = useServerMock();

/** History contents as `/api/datasets` returns them: it lists collections too. */
const CONTENTS = [
    { id: "live", name: "live.fastq", history_content_type: "dataset", deleted: false, purged: false },
    { id: "deleted", name: "deleted.fastq", history_content_type: "dataset", deleted: true, purged: false },
    { id: "purged", name: "purged.fastq", history_content_type: "dataset", deleted: true, purged: true },
    { id: "list", name: "list", history_content_type: "dataset_collection", deleted: false, purged: false },
];

/** Answers like the real endpoint: apply the content type and `deleted` / `purged` filters from q/qv. */
function filterLikeServer(params: URLSearchParams) {
    const filters = params.getAll("q");
    const values = params.getAll("qv");
    return CONTENTS.filter((dataset) =>
        filters.every((filter, index) => {
            if (filter === "history_content_type-eq") {
                return dataset.history_content_type === values[index];
            }
            if (filter === "deleted" || filter === "purged") {
                return String(dataset[filter]) === values[index];
            }
            return true;
        }),
    );
}

describe("HistoryDatasetPicker", () => {
    let wrapper: ReturnType<typeof mount> | undefined;

    function mountPicker() {
        wrapper = mount(HistoryDatasetPicker as object, {
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn }),
            attachTo: document.body,
        });
    }

    afterEach(() => {
        // The dialog's modal is rendered into the document body; remove it before the next test.
        wrapper?.destroy();
    });

    it("lists the most recently updated histories first by default", async () => {
        const historyRequests: URLSearchParams[] = [];
        server.use(
            http.get("/api/histories", ({ request, response }) => {
                historyRequests.push(new URL(request.url).searchParams);
                return response(200).json([]);
            }),
        );

        mountPicker();
        await flushPromises();

        expect(historyRequests.length).toBeGreaterThan(0);
        const params = historyRequests[historyRequests.length - 1]!;
        expect(params.get("sort_by")).toBe("update_time");
        expect(params.get("sort_desc")).toBe("true");
    });

    it("lists only the live datasets of the opened history, without collections", async () => {
        server.use(
            http.get("/api/histories", ({ response }) => {
                return response(200).json([{ id: "history_id", name: "History" }] as any);
            }),
            http.get("/api/datasets", ({ request, response }) => {
                return response(200).json(filterLikeServer(new URL(request.url).searchParams) as any);
            }),
        );

        mountPicker();
        await flushPromises();

        const page = createWrapper(document.body);
        await page.find(".selection-dialog-table tbody tr a").trigger("click");
        await flushPromises();

        const listed = page
            .findAll(".selection-dialog-table tbody tr span[title^='label-']")
            .wrappers.map((label) => label.text());
        expect(listed).toEqual(["live.fastq"]);
    });
});
