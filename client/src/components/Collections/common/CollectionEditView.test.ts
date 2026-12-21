import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";
import { ref } from "vue";

import type { HistoryContentItemBase } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { useCollectionAttributesStore } from "@/stores/collectionAttributesStore";
import { useDatasetCollectionStore } from "@/stores/datasetCollectionStore";

import CollectionEditView from "./CollectionEditView.vue";

// The providers load genomes, datatypes and converters, which these tests don't use.
vi.mock("@/components/providers", () => ({
    DbKeyProvider: { template: "<div />" },
    DatatypesProvider: { template: "<div />" },
    SuitableConvertersProvider: { template: "<div />" },
}));

vi.mock("@/composables/config", () => ({
    useConfig: () => ({ config: ref({ enable_celery_tasks: true }), isConfigLoaded: ref(true) }),
}));

const COLLECTION_ID = "hdca_id";

const localVue = getLocalVue();
const { server, http } = useServerMock();

/** The collection as the history lists it, with the number of its datasets in each state. */
function collectionSummary(datasetStates: Record<string, number>) {
    return {
        id: COLLECTION_ID,
        name: "my collection",
        history_content_type: "dataset_collection",
        populated_state: "ok",
        elements_states: datasetStates,
    };
}

/** Serve the collection details, which the view fetches each time the history updates the collection. */
function serveCollection(datasetStates: Record<string, number>) {
    server.use(
        http.get("/api/dataset_collections/{hdca_id}", ({ response }) =>
            response(200).json({ ...collectionSummary(datasetStates), elements: [] } as never),
        ),
    );
}

/** Update the collection in the store, as the history does when its datasets change. */
function updateCollectionFromHistory(datasetStates: Record<string, number>) {
    serveCollection(datasetStates);
    useDatasetCollectionStore().saveCollections([collectionSummary(datasetStates) as HistoryContentItemBase]);
}

async function mountCollectionEditView(datasetStates: Record<string, number>) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);
    server.use(
        http.get("/api/dataset_collections/{hdca_id}/attributes", ({ response }) =>
            response(200).json({ dbkey: "hg38", extension: "txt" } as never),
        ),
    );
    updateCollectionFromHistory(datasetStates);
    const wrapper = mount(CollectionEditView as object, {
        props: { collectionId: COLLECTION_ID },
        global: localVue,
        pinia,
    });
    await flushPromises();
    return wrapper;
}

describe("CollectionEditView", () => {
    it.each<{ datasets: string; datasetStates: Record<string, number>; waitingTabs: number }>([
        { datasets: "running", datasetStates: { running: 2 }, waitingTabs: 2 },
        { datasets: "paused", datasetStates: { paused: 2 }, waitingTabs: 2 },
        { datasets: "failed and running", datasetStates: { error: 1, running: 1 }, waitingTabs: 2 },
        { datasets: "finished", datasetStates: { ok: 1, error: 1 }, waitingTabs: 0 },
    ])(
        "lets the database/build and datatypes of a collection with $datasets datasets wait for their jobs",
        async ({ datasetStates, waitingTabs }) => {
            const wrapper = await mountCollectionEditView(datasetStates);

            expect(wrapper.findAll(".collection-edit-jobs-unfinished")).toHaveLength(waitingTabs);
            expect(wrapper.find("#dataset-attributes-default-save").attributes("aria-disabled")).toBeUndefined();
        },
    );

    it("keeps the name being edited when the history updates the collection", async () => {
        const wrapper = await mountCollectionEditView({ running: 2 });
        await wrapper.find("#name").setValue("renamed while running");

        updateCollectionFromHistory({ ok: 2 });
        await flushPromises();

        expect((wrapper.find("#name").element as HTMLInputElement).value).toBe("renamed while running");
        expect(wrapper.findAll(".collection-edit-jobs-unfinished")).toHaveLength(0);
    });

    it("loads the database/build and datatype of the datasets again once their jobs finish", async () => {
        await mountCollectionEditView({ running: 2 });
        server.use(
            http.get("/api/dataset_collections/{hdca_id}/attributes", ({ response }) =>
                response(200).json({ dbkey: "mm10", extension: "bed" } as never),
            ),
        );

        updateCollectionFromHistory({ ok: 2 });
        await flushPromises();

        expect(useCollectionAttributesStore().storedAttributes[COLLECTION_ID]).toMatchObject({
            dbkey: "mm10",
            extension: "bed",
        });
    });
});
