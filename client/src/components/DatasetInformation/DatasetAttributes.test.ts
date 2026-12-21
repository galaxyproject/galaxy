import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import type { HistoryContentItemBase } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { useDatasetStore } from "@/stores/datasetStore";

import DatasetAttributes from "./DatasetAttributes.vue";

const DATASET_ID = "dataset_id";

const localVue = getLocalVue();
const { server, http } = useServerMock();

async function mountDatasetAttributes({
    attribute_inputs = [{ name: "attribute_text", type: "text" }] as object[],
    conversion_disable = false,
    in_use = false,
    job_output_ids = [] as string[],
    metadata_disable = false,
    uploading = false,
} = {}) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);

    server.use(
        http.untyped.put("/dataset/set_edit", () => {
            return HttpResponse.json({ message: "success", status: "success" });
        }),
        http.untyped.get("/dataset/get_edit", ({ request }) => {
            const url = new URL(request.url);
            if (url.searchParams.get("dataset_id") === DATASET_ID) {
                return HttpResponse.json({
                    attribute_inputs,
                    conversion_inputs: [{ name: "conversion_text", type: "text" }],
                    conversion_disable,
                    in_use,
                    job_output_ids,
                    metadata_disable,
                    uploading,
                    datatype_inputs: [{ name: "datatype_text", type: "text" }],
                    permission_inputs: [{ name: "permission_text", type: "text" }],
                });
            }
            return HttpResponse.json({}, { status: 404 });
        }),
    );

    const wrapper = mount(DatasetAttributes as object, {
        props: {
            datasetId: DATASET_ID,
        },
        global: localVue,
        pinia,
    });

    await flushPromises();

    return wrapper;
}

async function buildWrapperWithError(error: string) {
    server.use(
        http.untyped.get("/dataset/get_edit", () => {
            return HttpResponse.json({}, { status: 400 });
        }),
    );
    const wrapper = mount(DatasetAttributes as object, {
        props: {
            datasetId: DATASET_ID,
            messageText: error,
            messageVariant: "danger",
        },
        global: localVue,
        stubs: {
            FontAwesomeIcon: false,
            FormElement: false,
        },
    });
    await flushPromises();
    return wrapper;
}

/** Update datasets in the store, as the history does when their state changes. */
function setDatasetStates(states: Record<string, string>) {
    useDatasetStore().saveDatasets(
        Object.entries(states).map(
            ([id, state]) => ({ id, history_content_type: "dataset", state }) as unknown as HistoryContentItemBase,
        ),
    );
}

/** Serve the form as get_edit returns it once the jobs using the dataset have finished. */
function serveFormOfFinishedJobs(attribute_inputs: object[]) {
    server.use(
        http.untyped.get("/dataset/get_edit", () =>
            HttpResponse.json({
                attribute_inputs,
                datatype_inputs: [{ name: "datatype_text", type: "text" }],
                permission_inputs: [{ name: "permission_text", type: "text" }],
                in_use: false,
            }),
        ),
    );
}

describe("DatasetAttributes", () => {
    it("check rendering", async () => {
        const wrapper = await mountDatasetAttributes();

        // 6 form buttons (GTabs nav uses <a> tags, not buttons)
        expect(wrapper.findAll("button").length).toBe(6);
        expect(wrapper.findAll("#attribute_text").length).toBe(1);
        expect(wrapper.findAll("#conversion_text").length).toBe(1);
        expect(wrapper.findAll("#datatype_text").length).toBe(1);
        expect(wrapper.findAll("#permission_text").length).toBe(1);
        expect(wrapper.findAll(".tab-pane").length).toBe(3);
        expect(wrapper.findAll(".ui-portlet-section").length).toBe(2);

        const saveButton = wrapper.find("#dataset-attributes-default-save");

        await saveButton.trigger("click");

        await flushPromises();

        expect(wrapper.find(".dataset-attributes-alert").text()).toBe("success");
    });

    it("shows why saving failed", async () => {
        const wrapper = await mountDatasetAttributes();
        server.use(
            http.untyped.put("/dataset/set_edit", () => {
                return HttpResponse.json({ err_msg: "This dataset is encrypted." }, { status: 400 });
            }),
        );

        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await flushPromises();

        expect(wrapper.find(".dataset-attributes-alert").text()).toBe("This dataset is encrypted.");
    });

    it("shows why saving failed", async () => {
        const wrapper = await mountDatasetAttributes();
        server.use(
            http.untyped.put("/dataset/set_edit", () => {
                return HttpResponse.json({ err_msg: "This dataset is encrypted." }, { status: 400 });
            }),
        );

        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await flushPromises();

        expect(wrapper.find(".dataset-attributes-alert").text()).toBe("This dataset is encrypted.");
    });

    it("check rendering without conversion option", async () => {
        const wrapper = await mountDatasetAttributes({ conversion_disable: true });

        // 5 form buttons (GTabs nav uses <a> tags, not buttons)
        expect(wrapper.findAll("button").length).toBe(5);
        expect(wrapper.findAll("#attribute_text").length).toBe(1);
        expect(wrapper.findAll("#conversion_text").length).toBe(0);
        expect(wrapper.findAll("#datatype_text").length).toBe(1);
        expect(wrapper.findAll("#permission_text").length).toBe(1);
        expect(wrapper.findAll(".tab-pane").length).toBe(3);
        expect(wrapper.findAll(".ui-portlet-section").length).toBe(1);
    });

    it("disables and explains the options a running job blocks, but keeps saving the attributes", async () => {
        const wrapper = await mountDatasetAttributes({ in_use: true, metadata_disable: true });

        const buttons = wrapper.findAll("button").map((button) => [button.text(), button.attributes("aria-disabled")]);

        expect(buttons).toEqual([
            ["Save", undefined],
            ["Auto-detect", "true"],
            ["Save", "true"],
            ["Auto-detect", "true"],
            ["Create Dataset", "true"],
            ["Save", undefined],
        ]);
        expect(wrapper.findAll(".dataset-attributes-in-use").length).toBe(2);
        expect(wrapper.findAll(".tab-pane").length).toBe(3);
    });

    it("shows the info read-only while the dataset's own job may still set it", async () => {
        const wrapper = await mountDatasetAttributes({
            attribute_inputs: [
                { name: "name", type: "text", value: "my dataset" },
                { name: "info", type: "text", area: true, value: "job info", readonly: true },
            ],
            in_use: true,
            metadata_disable: true,
        });

        expect(wrapper.find("#name").attributes("readonly")).toBeUndefined();
        expect(wrapper.find("#info").attributes("readonly")).toBeDefined();
        expect(wrapper.find(".dataset-attributes-in-use").text()).toBe(
            "This dataset's job has not finished yet. You can change its name and annotation now; its info and metadata can be edited once the job finishes.",
        );
    });

    it("doesn't save a read-only info, so the info the job sets meanwhile is kept", async () => {
        const wrapper = await mountDatasetAttributes({
            attribute_inputs: [
                { name: "name", type: "text", value: "my dataset" },
                { name: "info", type: "text", area: true, value: "", readonly: true },
            ],
            in_use: true,
            metadata_disable: true,
        });
        let savedPayload: Record<string, unknown> | undefined;
        server.use(
            http.untyped.put("/dataset/set_edit", async ({ request }) => {
                savedPayload = (await request.json()) as Record<string, unknown>;
                return HttpResponse.json({ message: "Attributes updated.", status: "success" });
            }),
        );

        await wrapper.find("#name").setValue("renamed");
        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await flushPromises();

        expect(savedPayload).toEqual({ dataset_id: DATASET_ID, operation: "attributes", name: "renamed" });
    });

    it("disables saving the attributes while the dataset is being uploaded, but keeps the permissions", async () => {
        const wrapper = await mountDatasetAttributes({ in_use: true, metadata_disable: true, uploading: true });

        const buttons = wrapper.findAll("button").map((button) => [button.text(), button.attributes("aria-disabled")]);

        expect(buttons).toEqual([
            ["Save", "true"],
            ["Auto-detect", "true"],
            ["Save", "true"],
            ["Auto-detect", "true"],
            ["Create Dataset", "true"],
            ["Save", undefined],
        ]);
        expect(wrapper.find(".dataset-attributes-in-use").text()).toBe(
            "This dataset is still being uploaded. Its attributes and datatype can be edited once the upload finishes.",
        );
    });

    it.each([
        { job: "the job creating the dataset", job_output_ids: [], watchedDatasetId: DATASET_ID },
        { job: "a job reading the dataset", job_output_ids: ["job_output_id"], watchedDatasetId: "job_output_id" },
    ])(
        "offers the options that waited once $job finishes, keeping unsaved attribute changes",
        async ({ job_output_ids, watchedDatasetId }) => {
            const wrapper = await mountDatasetAttributes({
                attribute_inputs: [
                    { name: "attribute_text", type: "text", value: "name at load" },
                    { name: "info_text", type: "text", value: "info at load" },
                ],
                in_use: true,
                job_output_ids,
                metadata_disable: true,
            });
            setDatasetStates({ [watchedDatasetId]: "running" });
            await wrapper.find("#attribute_text").setValue("renamed while running");
            serveFormOfFinishedJobs([
                { name: "attribute_text", type: "text", value: "name from the server" },
                { name: "info_text", type: "text", value: "info at load with job output" },
                { name: "metadata_text", type: "text" },
            ]);

            setDatasetStates({ [watchedDatasetId]: "ok" });
            await flushPromises();

            expect(wrapper.find(".dataset-attributes-in-use").exists()).toBe(false);
            expect(wrapper.find("#metadata_text").exists()).toBe(true);
            expect((wrapper.find("#attribute_text").element as HTMLInputElement).value).toBe("renamed while running");
            // Values the user didn't change show what the job finished with.
            expect((wrapper.find("#info_text").element as HTMLInputElement).value).toBe("info at load with job output");
            expect(wrapper.find("#dataset-attributes-default-save").attributes("aria-disabled")).toBeUndefined();
        },
    );

    it("offers the options that waited once the jobs reading the dataset finish, ignoring paused ones", async () => {
        const wrapper = await mountDatasetAttributes({
            in_use: true,
            job_output_ids: ["running_job_output_id", "paused_job_output_id"],
            metadata_disable: true,
        });
        setDatasetStates({ running_job_output_id: "running", paused_job_output_id: "paused" });
        await flushPromises();
        serveFormOfFinishedJobs([{ name: "attribute_text", type: "text" }]);

        setDatasetStates({ running_job_output_id: "ok" });
        await flushPromises();

        expect(wrapper.find(".dataset-attributes-in-use").exists()).toBe(false);
    });

    it("doesn't render edit controls with error", async () => {
        const wrapper = await buildWrapperWithError("error");
        expect(wrapper.findAll("button").length).toBe(0);
        expect(wrapper.findAll("#attribute_text").length).toBe(0);
        expect(wrapper.findAll("#conversion_text").length).toBe(0);
        expect(wrapper.findAll("#datatype_text").length).toBe(0);
        expect(wrapper.findAll("#permission_text").length).toBe(0);
        expect(wrapper.findAll(".tab-pane").length).toBe(0);
        expect(wrapper.findAll(".ui-portlet-section").length).toBe(0);
    });
});
