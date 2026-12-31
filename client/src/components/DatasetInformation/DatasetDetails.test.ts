import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import DatasetDetails from "./DatasetDetails.vue";

vi.mock("@/composables/config");

// Stubbed by module: as <script setup> imports they can't be stubbed by name, and the real ones fetch more.
function stubComponent(name: string, render?: (props: Record<string, any>) => string) {
    return {
        default: {
            name,
            props: ["dataset", "datasetId", "jobId", "datasetName", "dependencies"],
            render(this: { $props: Record<string, any> }, h: (tag: string, data: object, text?: string) => unknown) {
                return h("div", { class: name }, render?.(this.$props));
            },
        },
    };
}
vi.mock("@/components/DatasetInformation/DatasetInformation.vue", () =>
    stubComponent("DatasetInformation", (props) => `size ${props.dataset.file_size}`),
);
vi.mock("@/components/Dataset/DatasetStorage/DatasetStorage.vue", () => stubComponent("DatasetStorage"));
vi.mock("@/components/InheritanceChain//InheritanceChain.vue", () => stubComponent("InheritanceChain"));
vi.mock("@/components/JobDependencies/JobDependencies.vue", () => stubComponent("JobDependencies"));
vi.mock("@/components/JobDestinationParams/JobDestinationParams.vue", () => stubComponent("JobDestinationParams"));
vi.mock("@/components/JobInformation/JobInformation.vue", () => stubComponent("JobInformation"));
vi.mock("@/components/JobMetrics/JobMetrics.vue", () => stubComponent("JobMetrics"));
vi.mock("@/components/JobParameters/JobParameters.vue", () => stubComponent("JobParameters"));

const DATASET_ID = "dataset_id";
const JOB_ID = "job_id";
// One removed element per peek: on happy-dom DOMPurify stops at the first element it removes.
// sanitizePeek.test.ts covers images.
const PEEK =
    '<table cellspacing="0" cellpadding="3"><tr><td onclick="alert(1)" style="position: fixed">col1</td></tr></table>' +
    "<script>alert(1)</script>";

const localVue = getLocalVue();
const { server, http } = useServerMock();

const dataset = {
    id: DATASET_ID,
    name: "Test Dataset",
    state: "ok",
    file_ext: "txt",
    file_size: 100,
    peek: "<pre>first peek</pre>",
    creating_job: JOB_ID,
    update_time: "2026-01-01T00:00:00",
};

function serveDataset(served: object) {
    server.use(
        http.untyped.get("/api/datasets/:dataset_id", () => {
            return HttpResponse.json(served);
        }),
        http.untyped.get("/api/jobs/:job_id", () => {
            return HttpResponse.json({ id: JOB_ID, state: "ok" });
        }),
    );
}

async function mountDatasetDetails() {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);
    const wrapper = mount(DatasetDetails as object, {
        propsData: { datasetId: DATASET_ID },
        localVue,
        pinia,
    });
    await flushPromises();
    return wrapper;
}

describe("DatasetDetails", () => {
    it("shows the dataset, its job and its peek", async () => {
        serveDataset(dataset);
        const wrapper = await mountDatasetDetails();
        expect(wrapper.find(".DatasetInformation").text()).toBe("size 100");
        expect(wrapper.find(".JobInformation").exists()).toBe(true);
        expect(wrapper.find(".dataset-peek").text()).toBe("first peek");
        expect(wrapper.text()).not.toContain("Job Not Found");
    });

    it("explains a dataset without a creating job", async () => {
        serveDataset({ ...dataset, creating_job: null });
        const wrapper = await mountDatasetDetails();
        expect(wrapper.find(".DatasetInformation").text()).toBe("size 100");
        expect(wrapper.find(".JobInformation").exists()).toBe(false);
        expect(wrapper.text()).toContain("Job Not Found");
    });

    it("renders the dataset peek as a table without event handlers, scripts or styles", async () => {
        serveDataset({ ...dataset, peek: PEEK });
        const wrapper = await mountDatasetDetails();

        const peek = wrapper.find(".dataset-peek");
        expect(peek.find("table").attributes("cellpadding")).toBe("3");
        expect(peek.find("td").text()).toBe("col1");
        expect(peek.find("td").attributes("onclick")).toBeUndefined();
        expect(peek.find("script").exists()).toBe(false);
        expect(peek.find("td").attributes("style")).toBeUndefined();
    });
});
