import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { reactive } from "vue";

import type { DCESummary, HDASummary, HDCASummary, HistorySummary, RegisteredUser } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import { useUserStore } from "@/stores/userStore";

import CollectionPanel from "./CollectionPanel.vue";
import ListingLayout from "@/components/History/Layout/ListingLayout.vue";

const localVue = getLocalVue();

const { server, http } = useServerMock();

const NUM_ELEMENTS = 3;

let pinia: ReturnType<typeof createTestingPinia>;
let elementsState = "running";
let annotation: string | null = null;
const fetchElementsSpy = vi.fn();
const updateSpy = vi.fn();

const history: HistorySummary = {
    id: "history-id",
    name: "History",
    model_class: "History",
    annotation: null,
    count: 0,
    deleted: false,
    purged: false,
    archived: false,
    published: false,
    tags: [],
    update_time: "2026-10-22T10:00:00.000Z",
    url: "",
};

function mockCollection(): HDCASummary {
    // Reactive like the history items the panel receives from the store.
    return reactive({
        id: "hdca-id",
        element_count: NUM_ELEMENTS,
        elements_datatypes: ["txt"],
        elements_deleted: 0,
        elements_purged: 0,
        elements_states: { running: NUM_ELEMENTS },
        collection_type: "list",
        populated_state: "ok",
        populated_state_message: "",
        collection_id: "dc-id",
        name: "collection",
        deleted: false,
        contents_url: "",
        hid: 1,
        history_content_type: "dataset_collection",
        history_id: history.id,
        model_class: "HistoryDatasetCollectionAssociation",
        tags: [],
        visible: true,
        create_time: "2026-10-22T10:00:00.000Z",
        update_time: "2026-10-22T10:00:00.000Z",
        type_id: "dataset_collection",
        url: "",
        type: "collection",
        store_times_summary: null,
    });
}

function mockElement(i: number): DCESummary {
    return {
        id: `dce-${i}`,
        element_index: i,
        element_identifier: `element ${i}`,
        element_type: "hda",
        model_class: "DatasetCollectionElement",
        object: {
            id: `hda-${i}`,
            model_class: "HistoryDatasetAssociation",
            state: elementsState,
            hda_ldda: "hda",
            history_id: history.id,
            tags: [],
            accessible: true,
            purged: false,
        },
    } as DCESummary;
}

function mountPanel(collection: HDCASummary) {
    return shallowMount(CollectionPanel as object, {
        localVue,
        propsData: { history, selectedCollections: [collection] },
    });
}

// Renders the details editor, for the owner of the history.
function mountEditablePanel(collection: HDCASummary) {
    useUserStore().currentUser = { id: "user-id", email: "user@example.org" } as RegisteredUser;
    return shallowMount(CollectionPanel as object, {
        localVue,
        pinia,
        propsData: { history, selectedCollections: [collection] },
        stubs: {
            CollectionDetails: false,
            DetailsLayout: false,
            GButton: false,
            GFormInput: false,
            BFormTextarea: false,
        },
    });
}

async function waitForFetch() {
    // Element fetches are throttled by the store's queue.
    await vi.advanceTimersByTimeAsync(1500);
    await flushPromises();
}

function renderedStates(wrapper: ReturnType<typeof mountPanel>) {
    const items: DCESummary[] = wrapper.findComponent(ListingLayout).props("items");
    return items.map((item) => (item.object as HDASummary).state);
}

describe("CollectionPanel", () => {
    beforeEach(() => {
        vi.useFakeTimers();
        pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        setActivePinia(pinia);
        elementsState = "running";
        annotation = null;
        fetchElementsSpy.mockClear();
        updateSpy.mockClear();
        server.use(
            http.get("/api/dataset_collections/{hdca_id}", ({ response }) =>
                response(200).json({ ...mockCollection(), elements: [], annotation }),
            ),
            http.put("/api/histories/{history_id}/contents/{type}s/{id}", async ({ request, response }) => {
                const body = await request.json();
                updateSpy(body);
                // Like the server, the response holds the annotation only when the request changed it.
                const changed = "annotation" in body ? { annotation: body.annotation ?? null } : {};
                return response(200).json({ ...mockCollection(), elements: [], ...changed });
            }),
            http.get("/api/dataset_collections/{hdca_id}/contents/{parent_id}", ({ response }) => {
                fetchElementsSpy();
                return response(200).json(Array.from({ length: NUM_ELEMENTS }, (_, i) => mockElement(i)));
            }),
        );
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it("refreshes cached elements when the collection is opened again", async () => {
        const collection = mockCollection();
        const firstVisit = mountPanel(collection);
        await waitForFetch();
        expect(renderedStates(firstVisit)).toEqual(["running", "running", "running"]);
        firstVisit.unmount();

        elementsState = "ok";
        const secondVisit = mountPanel(collection);
        await waitForFetch();

        expect(fetchElementsSpy).toHaveBeenCalledTimes(2);
        expect(renderedStates(secondVisit)).toEqual(["ok", "ok", "ok"]);
    });

    it("refreshes elements when the collection is updated while it is open", async () => {
        const collection = mockCollection();
        const wrapper = mountPanel(collection);
        await waitForFetch();
        expect(renderedStates(wrapper)).toEqual(["running", "running", "running"]);

        // The history watcher merges the updated collection into the same object, replacing its nested objects.
        collection.elements_states = { running: NUM_ELEMENTS };
        await waitForFetch();
        expect(fetchElementsSpy).toHaveBeenCalledTimes(1);

        elementsState = "ok";
        collection.elements_states = { ok: NUM_ELEMENTS };
        await waitForFetch();

        expect(fetchElementsSpy).toHaveBeenCalledTimes(2);
        expect(renderedStates(wrapper)).toEqual(["ok", "ok", "ok"]);
    });

    it("shows the annotation of the opened collection", async () => {
        annotation = "Reads after trimming";
        const wrapper = mountEditablePanel(mockCollection());
        await waitForFetch();

        expect(wrapper.get("[data-description='annotation value']").text()).toBe("Reads after trimming");
    });

    it("offers the annotation for editing only once it has loaded", async () => {
        annotation = "Reads after trimming";
        const wrapper = mountEditablePanel(mockCollection());
        await wrapper.get("[data-description='editor toggle']").trigger("click");
        // Saving from an editor opened now would replace an annotation the user has not seen.
        expect(wrapper.find("[data-description='annotation input']").exists()).toBe(false);

        await waitForFetch();
        const input = wrapper.get("[data-description='annotation input']").element as HTMLTextAreaElement;
        expect(input.value).toBe("Reads after trimming");
    });

    it("does not offer the annotation for editing when it could not be loaded", async () => {
        server.use(
            http.get("/api/dataset_collections/{hdca_id}", ({ response }) =>
                response("5XX").json({ err_msg: "unavailable", err_code: 500 }, { status: 500 }),
            ),
        );
        const wrapper = mountEditablePanel(mockCollection());
        await waitForFetch();
        await wrapper.get("[data-description='editor toggle']").trigger("click");

        expect(wrapper.find("[data-description='annotation input']").exists()).toBe(false);
    });

    it("saves an edited annotation and shows it", async () => {
        const wrapper = mountEditablePanel(mockCollection());
        await waitForFetch();
        expect(wrapper.find("[data-description='annotation value']").exists()).toBe(false);

        await wrapper.get("[data-description='editor toggle']").trigger("click");
        await wrapper.get("[data-description='annotation input']").setValue("Reads after trimming");
        await wrapper.get("[data-description='editor save button']").trigger("click");
        await waitForFetch();

        expect(updateSpy).toHaveBeenCalledWith({ annotation: "Reads after trimming" });
        expect(wrapper.get("[data-description='annotation value']").text()).toBe("Reads after trimming");
    });

    it("keeps the annotation when only the name is saved", async () => {
        annotation = "Reads after trimming";
        const wrapper = mountEditablePanel(mockCollection());
        await waitForFetch();

        await wrapper.get("[data-description='editor toggle']").trigger("click");
        await wrapper.get("[data-description='name input']").setValue("trimmed reads");
        await wrapper.get("[data-description='editor save button']").trigger("click");
        await waitForFetch();

        expect(updateSpy).toHaveBeenCalledWith({ name: "trimmed reads" });
        expect(wrapper.get("[data-description='annotation value']").text()).toBe("Reads after trimming");
    });
});
