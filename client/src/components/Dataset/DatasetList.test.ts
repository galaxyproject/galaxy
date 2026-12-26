import { deferred } from "@tests/vitest/deferred";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import { loadDatasets } from "@/api/datasets";
import { updateTags } from "@/api/tags";
import { Toast } from "@/composables/toast";

import DatasetList from "./DatasetList.vue";
import StatelessTags from "@/components/TagsMultiselect/StatelessTags.vue";

vi.mock("@/api/datasets", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    loadDatasets: vi.fn(),
}));

vi.mock("@/api/tags", () => ({
    updateTags: vi.fn(),
}));

vi.mock("@/composables/toast");

const { server, http } = useServerMock();

const DATASET = {
    id: "dataset-1",
    name: "reads.fastq",
    tags: [],
    history_id: "history-1",
    history_content_type: "dataset",
    extension: "fastqsanger",
    state: "ok",
    deleted: false,
    visible: true,
    hid: 1,
    update_time: "2026-01-01T00:00:00",
};

// an HDA and an HDCA can share an encoded id
const COLLECTION = {
    ...DATASET,
    name: "paired reads",
    history_content_type: "dataset_collection",
    hid: 2,
};

async function mountList(items: object[] = [DATASET], totalMatches = items.length) {
    vi.mocked(loadDatasets).mockResolvedValue({
        data: items.map((item) => ({ ...item })),
        totalMatches,
    } as never);
    return mountDatasetList();
}

async function mountDatasetList() {
    const wrapper = mount(DatasetList as object, {
        global: {
            ...getLocalVue(),
            stubs: {
                BreadcrumbHeading: true,
                DelayedInput: true,
                ListHeader: true,
                SelectorModal: true,
                StatelessTags: true,
                SwitchToHistoryLink: true,
                UtcDate: true,
            },
        },
    });
    await flushPromises();
    return wrapper;
}

describe("DatasetList", () => {
    beforeEach(() => {
        vi.mocked(updateTags).mockReset();
        vi.mocked(loadDatasets).mockReset();
        vi.mocked(Toast.error).mockClear();
    });

    it("reports a failed tag save and reloads the list", async () => {
        vi.mocked(updateTags).mockRejectedValue(new Error("save failed"));
        const wrapper = await mountList();
        expect(loadDatasets).toHaveBeenCalledTimes(1);

        wrapper.findComponent(StatelessTags).vm.$emit("update:modelValue", ["first"]);
        await flushPromises();

        expect(updateTags).toHaveBeenCalledTimes(1);
        expect(Toast.error).toHaveBeenCalledWith("Failed to save tags: save failed");
        expect(loadDatasets).toHaveBeenCalledTimes(2);
    });

    it("saves the tag edits of a dataset one after another", async () => {
        const saves = [deferred<void>(), deferred<void>()];
        vi.mocked(updateTags).mockImplementation(() => saves[vi.mocked(updateTags).mock.calls.length - 1]!.promise);
        const wrapper = await mountList();

        const tags = wrapper.findComponent(StatelessTags);
        tags.vm.$emit("update:modelValue", ["first"]);
        tags.vm.$emit("update:modelValue", ["first", "second"]);
        await flushPromises();
        expect(updateTags).toHaveBeenCalledTimes(1);
        expect(updateTags).toHaveBeenLastCalledWith("dataset-1", "HistoryDatasetAssociation", ["first"]);
        expect(tags.props("modelValue")).toEqual(["first", "second"]);

        saves[0]!.resolve();
        await flushPromises();
        expect(updateTags).toHaveBeenCalledTimes(2);
        expect(updateTags).toHaveBeenLastCalledWith("dataset-1", "HistoryDatasetAssociation", ["first", "second"]);
        saves[1]!.resolve();
        await flushPromises();
        expect(tags.props("modelValue")).toEqual(["first", "second"]);
    });

    it("keeps the tags and saves of a dataset and a collection with the same id apart", async () => {
        const saves = [deferred<void>(), deferred<void>()];
        vi.mocked(updateTags).mockImplementation(() => saves[vi.mocked(updateTags).mock.calls.length - 1]!.promise);
        const wrapper = await mountList([DATASET, COLLECTION]);

        const [datasetTags, collectionTags] = wrapper.findAllComponents(StatelessTags);
        collectionTags!.vm.$emit("update:modelValue", ["pair"]);
        datasetTags!.vm.$emit("update:modelValue", ["single"]);
        await flushPromises();
        expect(updateTags).toHaveBeenCalledTimes(2);
        expect(updateTags).toHaveBeenCalledWith("dataset-1", "HistoryDatasetCollectionAssociation", ["pair"]);
        expect(updateTags).toHaveBeenCalledWith("dataset-1", "HistoryDatasetAssociation", ["single"]);
        expect(collectionTags!.props("modelValue")).toEqual(["pair"]);
        expect(datasetTags!.props("modelValue")).toEqual(["single"]);

        saves[0]!.resolve();
        saves[1]!.resolve();
        await flushPromises();
        expect(collectionTags!.props("modelValue")).toEqual(["pair"]);
        expect(datasetTags!.props("modelValue")).toEqual(["single"]);
    });

    it("lists only datasets that are neither deleted nor purged", async () => {
        const actual = await vi.importActual<{ loadDatasets: typeof loadDatasets }>("@/api/datasets");
        vi.mocked(loadDatasets).mockImplementation(actual.loadDatasets);
        const datasets = [
            { ...DATASET, id: "live", name: "live.fastq", deleted: false, purged: false },
            { ...DATASET, id: "deleted", name: "deleted.fastq", deleted: true, purged: false },
            { ...DATASET, id: "purged", name: "purged.fastq", deleted: true, purged: true },
        ];
        server.use(
            http.get("/api/datasets", ({ request, response }) => {
                // Answer like the real endpoint: apply the boolean `deleted` / `purged` filters from q/qv.
                const params = new URL(request.url).searchParams;
                const filters = params.getAll("q");
                const values = params.getAll("qv");
                const matching = datasets.filter((dataset) =>
                    filters.every(
                        (filter, index) =>
                            (filter !== "deleted" && filter !== "purged") || String(dataset[filter]) === values[index],
                    ),
                );
                return response(200).json(matching as never);
            }),
        );

        const wrapper = await mountDatasetList();

        const listed = wrapper
            .findAll("#g-table-dataset-table td[id^='g-table-cell-name-'] > span")
            .map((name) => name.text());
        expect(listed).toEqual(["live.fastq"]);
    });

    it("loads the clicked page of datasets", async () => {
        const wrapper = await mountList([DATASET], 60);
        expect(loadDatasets).toHaveBeenCalledTimes(1);

        await wrapper.find("nav[aria-label='Pagination'] button[data-page='2']").trigger("click");
        await flushPromises();

        expect(loadDatasets).toHaveBeenCalledTimes(2);
        expect(loadDatasets).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 24, offset: 24 }));
    });
});
