import { createLocalVue, mount } from "@vue/test-utils";
import axios from "axios";
import MockAdapter from "axios-mock-adapter";
import { BAlert, BTable } from "bootstrap-vue";
import flushPromises from "flush-promises";

import DatasetCollectionDialog from "./DatasetCollectionDialog.vue";
import SelectionDialog from "./SelectionDialog.vue";

jest.mock("app");

const mockOptions = {
    callback: () => {},
    modalStatic: true,
    history: "f2db41e1fa331b3e",
};

describe("DatasetCollectionDialog.vue", () => {
    let wrapper;
    let localVue;
    let axiosMock;

    beforeEach(() => {
        axiosMock = new MockAdapter(axios);
        localVue = createLocalVue();
    });

    afterEach(() => {
        axiosMock.restore();
    });

    it("loads correctly in loading state, shows options when optionsShow becomes true", async () => {
        // Initially in loading state.
        const collectionsResponse = [{ id: "f2db41e1fa331b3e", name: "Awesome Collection", hid: 1 }];
        axiosMock
            .onGet(`/api/histories/${mockOptions.history}/contents?type=dataset_collection&deleted=false`)
            .reply(200, collectionsResponse);

        wrapper = mount(DatasetCollectionDialog, {
            propsData: mockOptions,
            localVue: localVue,
        });

        expect(wrapper.findComponent(SelectionDialog).exists()).toBe(true);
        expect(wrapper.findComponent(BTable).exists()).toBe(false);

        await flushPromises();

        expect(wrapper.findComponent(BAlert).exists()).toBe(false);
        expect(wrapper.findComponent(BTable).exists()).toBe(true);
    });

    it("lists only collections that are not deleted", async () => {
        const collections = [
            { id: "live", name: "Live Collection", hid: 2, deleted: false },
            { id: "deleted", name: "Deleted Collection", hid: 1, deleted: true },
        ];
        // Answers like the legacy contents index: without `deleted`, it returns deleted items too.
        axiosMock.onGet(new RegExp(`/api/histories/${mockOptions.history}/contents\\?`)).reply((config) => {
            const deleted = new URL(config.url, "http://localhost").searchParams.get("deleted");
            return [200, collections.filter((item) => deleted === null || String(item.deleted) === deleted)];
        });

        wrapper = mount(DatasetCollectionDialog, {
            propsData: mockOptions,
            localVue: localVue,
        });
        await flushPromises();

        const labels = wrapper.findAll("tbody tr span[title^='label-']").wrappers.map((label) => label.text());
        expect(labels).toEqual(["Live Collection"]);
    });

    it("error message set on dataset collection fetch problems", async () => {
        expect(wrapper.findComponent(BAlert).exists()).toBe(false);
        axiosMock
            .onGet(`/api/histories/${mockOptions.history}/contents?type=dataset_collection&deleted=false`)
            .reply(403, { err_msg: "Bad error" });
        wrapper = mount(DatasetCollectionDialog, {
            propsData: mockOptions,
            localVue: localVue,
        });
        await flushPromises();
        expect(wrapper.findComponent(BAlert).text()).toBe("Bad error");
    });
});
