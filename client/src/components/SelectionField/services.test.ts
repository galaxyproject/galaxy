import { useServerMock } from "@/api/client/__mocks__";

import { getDataset, getDatasetCollection } from "./services";

const { server, http } = useServerMock();

const CONTENTS = [
    { id: "live", name: "live", deleted: false, purged: false },
    { id: "deleted", name: "deleted", deleted: true, purged: false },
    { id: "purged", name: "purged", deleted: true, purged: true },
];

/** Answers like the real endpoints: apply the boolean `deleted` / `purged` filters from q/qv. */
function filterLikeServer(params: URLSearchParams) {
    const filters = params.getAll("q");
    const values = params.getAll("qv");
    return CONTENTS.filter((item) =>
        filters.every((filter, index) => {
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

    it("offers only datasets that are neither deleted nor purged", async () => {
        const datasets = await getDataset("", "history_id");
        expect(datasets).toEqual([CONTENTS[0]]);
    });

    it("offers only collections that are not deleted", async () => {
        const collections = await getDatasetCollection("", "history_id");
        expect(collections).toEqual([CONTENTS[0]]);
    });
});
