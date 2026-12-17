import { beforeEach, describe, expect, it } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import { getDataset, getDatasetCollection } from "./services";

const { server, http } = useServerMock();

const DATASETS = [
    { id: "live", name: "live", history_content_type: "dataset", deleted: false, purged: false },
    { id: "deleted", name: "deleted", history_content_type: "dataset", deleted: true, purged: false },
    { id: "purged", name: "purged", history_content_type: "dataset", deleted: true, purged: true },
];

const COLLECTIONS = [
    { id: "live_list", name: "live list", history_content_type: "dataset_collection", deleted: false, purged: false },
    {
        id: "deleted_list",
        name: "deleted list",
        history_content_type: "dataset_collection",
        deleted: true,
        purged: false,
    },
];

/** Answers like the real endpoints: apply the content type and `deleted` / `purged` filters from q/qv. */
function filterLikeServer(params: URLSearchParams) {
    const filters = params.getAll("q");
    const values = params.getAll("qv");
    return [...DATASETS, ...COLLECTIONS].filter((item) =>
        filters.every((filter, index) => {
            if (filter === "history_content_type-eq") {
                return item.history_content_type === values[index];
            }
            if (filter === "deleted" || filter === "purged") {
                return String(item[filter]) === values[index];
            }
            return true;
        }),
    );
}

describe("SelectionField services", () => {
    beforeEach(() => {
        server.use(
            http.get("/api/datasets", ({ request, response }) => {
                return response(200).json(filterLikeServer(new URL(request.url).searchParams) as any);
            }),
            http.get("/api/histories/{history_id}/contents", ({ request, response }) => {
                return response(200).json(filterLikeServer(new URL(request.url).searchParams) as any);
            }),
        );
    });

    it("offers only datasets that are neither deleted nor purged, and no collections", async () => {
        const datasets = await getDataset("", "history_id");
        expect(datasets).toEqual([DATASETS[0]]);
    });

    it("offers only collections that are not deleted", async () => {
        const collections = await getDatasetCollection("", "history_id");
        expect(collections).toEqual([COLLECTIONS[0]]);
    });
});
