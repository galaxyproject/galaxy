import { getLocalVue } from "@tests/vitest/helpers";
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import type { MyHistory } from "@/api/histories";

import HistoryDatasetPicker from "./HistoryDatasetPicker.vue";

const { server, http } = useServerMock();

const HISTORY: MyHistory = {
    id: "h1",
    name: "Recent History",
    model_class: "History",
    annotation: null,
    archived: false,
    count: 3,
    deleted: false,
    published: false,
    purged: false,
    tags: [],
    update_time: "2026-01-02T00:00:00",
    url: "/api/histories/h1",
    username: "test-user",
};

function interceptHistories() {
    const queries: Record<string, string>[] = [];
    server.use(
        http.get("/api/histories", ({ request, response }) => {
            queries.push(Object.fromEntries(new URL(request.url).searchParams.entries()));
            return response(200).json([HISTORY], { headers: { total_matches: "1" } });
        }),
    );
    return queries;
}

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

async function mountPicker() {
    const wrapper = mount(HistoryDatasetPicker as object, { global: getLocalVue() });
    await flushPromises();
    return wrapper;
}

describe("HistoryDatasetPicker", () => {
    beforeEach(() => {
        setActivePinia(createPinia());
    });

    it("lists only the user's own histories, most recently updated first", async () => {
        const queries = interceptHistories();

        const wrapper = await mountPicker();

        expect(queries[0]).toMatchObject({
            search: "",
            sort_by: "update_time",
            sort_desc: "true",
            show_own: "true",
            show_published: "false",
            show_shared: "false",
            show_archived: "false",
        });
        expect(wrapper.text()).toContain("Recent History");
    });

    it("lists only the live datasets of the opened history, without collections", async () => {
        interceptHistories();
        server.use(
            http.get("/api/datasets", ({ request, response }) => {
                return response(200).json(filterLikeServer(new URL(request.url).searchParams) as any);
            }),
        );

        const wrapper = await mountPicker();
        await wrapper.find(".selection-dialog-folder").trigger("click");
        await flushPromises();

        const listed = wrapper
            .findAll(".selection-dialog-table tbody tr span[title^='label-']")
            .map((label) => label.text());
        expect(listed).toEqual(["live.fastq"]);
    });
});
