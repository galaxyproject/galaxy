import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { shallowMount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";

import DatasetDetails from "./DatasetDetails.vue";

// One removed element per peek: on happy-dom DOMPurify stops at the first element it removes.
// sanitizePeek.test.ts covers images.
const PEEK =
    '<table cellspacing="0" cellpadding="3"><tr><td onclick="alert(1)" style="position: fixed">chr1</td><td>100</td></tr></table>' +
    "<script>alert(1)</script>";

describe("History DatasetDetails", () => {
    it("renders the dataset peek as a table without event handlers, scripts or styles", () => {
        const pinia = createTestingPinia({
            createSpy: vi.fn,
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
        expect(peek.findAll("td").at(0).attributes("style")).toBeUndefined();
    });
});
