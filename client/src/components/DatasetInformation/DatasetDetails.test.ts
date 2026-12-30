import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/jest/helpers";
import { shallowMount } from "@vue/test-utils";
import flushPromises from "flush-promises";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import DatasetDetails from "./DatasetDetails.vue";

jest.mock("@/composables/config", () => ({
    useConfig: jest.fn(() => ({
        config: {},
        isConfigLoaded: true,
    })),
}));

const DATASET_ID = "dataset_id";
const JOB_ID = "job_id";
const PEEK =
    '<table cellspacing="0" cellpadding="3"><tr><td onclick="alert(1)" style="position: fixed">col1</td></tr></table>' +
    '<img src="https://example.org/image.png"><script>alert(1)</script>';

const { server, http } = useServerMock();

describe("DatasetDetails", () => {
    it("renders the dataset peek as a table without event handlers, scripts, styles or images", async () => {
        server.use(
            http.untyped.get("/api/datasets/:dataset_id", () => {
                return HttpResponse.json({ id: DATASET_ID, state: "ok", creating_job: JOB_ID, peek: PEEK });
            }),
            http.untyped.get("/api/jobs/:job_id", () => {
                return HttpResponse.json({ id: JOB_ID, state: "ok" });
            }),
        );

        const wrapper = shallowMount(DatasetDetails as object, {
            propsData: { datasetId: DATASET_ID },
            localVue: getLocalVue(),
            pinia: createTestingPinia(),
        });
        await flushPromises();

        const peek = wrapper.find(".dataset-peek");
        expect(peek.find("table").attributes("cellpadding")).toBe("3");
        expect(peek.find("td").text()).toBe("col1");
        expect(peek.find("td").attributes("onclick")).toBeUndefined();
        expect(peek.find("script").exists()).toBe(false);
        expect(peek.find("td").attributes("style")).toBeUndefined();
        expect(peek.find("img").exists()).toBe(false);
    });
});
