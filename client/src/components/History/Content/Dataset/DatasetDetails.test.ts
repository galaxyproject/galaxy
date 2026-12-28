import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/jest/helpers";
import { shallowMount } from "@vue/test-utils";

import DatasetDetails from "./DatasetDetails.vue";

const PEEK =
    '<table cellspacing="0" cellpadding="3"><tr><td onclick="alert(1)">chr1</td><td>100</td></tr></table>' +
    "<script>alert(1)</script>";

describe("History DatasetDetails", () => {
    it("renders the dataset peek as a table without event handlers or scripts", () => {
        const pinia = createTestingPinia({
            initialState: { datasetStore: { storedDatasets: { abc: { id: "abc", state: "ok", peek: PEEK } } } },
        });

        const wrapper = shallowMount(DatasetDetails as object, {
            localVue: getLocalVue(),
            pinia,
            propsData: { id: "abc", itemUrls: {} },
        });

        const peek = wrapper.find("pre.dataset-peek");
        expect(peek.find("table").attributes("cellpadding")).toBe("3");
        expect(peek.findAll("td").at(0).text()).toBe("chr1");
        expect(peek.findAll("td").at(0).attributes("onclick")).toBeUndefined();
        expect(peek.find("script").exists()).toBe(false);
    });
});
