import { createTestingPinia } from "@pinia/testing";
import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import DatasetList from "./DatasetList.vue";

const localVue = getLocalVue();
const router = injectTestRouter(localVue);

const { server, http } = useServerMock();

const DATASETS = [
    { id: "live", name: "live.fastq", deleted: false, purged: false },
    { id: "deleted", name: "deleted.fastq", deleted: true, purged: false },
    { id: "purged", name: "purged.fastq", deleted: true, purged: true },
].map((dataset) => ({
    ...dataset,
    history_id: "history_id",
    hid: 1,
    visible: true,
    state: "ok",
    extension: "fastqsanger",
    tags: [],
    update_time: "2025-01-01T00:00:00",
    history_content_type: "dataset",
}));

/** Answers like the real endpoint: apply the boolean `deleted` / `purged` filters from q/qv. */
function filterLikeServer(params: URLSearchParams) {
    const filters = params.getAll("q");
    const values = params.getAll("qv");
    return DATASETS.filter((dataset) =>
        filters.every((filter, index) => {
            if (filter === "deleted" || filter === "purged") {
                return String(dataset[filter]) === values[index];
            }
            return true;
        }),
    );
}

describe("DatasetList", () => {
    it("lists only datasets that are neither deleted nor purged", async () => {
        server.use(
            http.get("/api/datasets", ({ request, response }) => {
                return response(200).json(filterLikeServer(new URL(request.url).searchParams) as any);
            }),
            http.get("/api/histories/{history_id}", ({ response }) => {
                return response(200).json({ id: "history_id", name: "History" } as any);
            }),
        );

        const wrapper = mount(DatasetList as object, {
            localVue,
            router,
            pinia: createTestingPinia({ createSpy: vi.fn }),
        });
        await flushPromises();

        const listed = wrapper
            .findAll("#g-table-dataset-table td[id^='g-table-cell-name-'] > span")
            .wrappers.map((name) => name.text());
        expect(listed).toEqual(["live.fastq"]);
    });
});
