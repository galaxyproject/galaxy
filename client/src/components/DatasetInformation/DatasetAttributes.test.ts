import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { HDADetailed } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { refreshHistoryItem } from "@/components/History/model/refreshItem";
import { useDatasetStore } from "@/stores/datasetStore";

import DatasetAttributes from "./DatasetAttributes.vue";

const DATASET_ID = "dataset_id";

const localVue = getLocalVue();
const { server, http } = useServerMock();

vi.mock("@/components/History/model/refreshItem", () => ({ refreshHistoryItem: vi.fn() }));

async function mountDatasetAttributes(conversion_disable = false) {
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    setActivePinia(pinia);
    useDatasetStore().storedDatasets[DATASET_ID] = { id: DATASET_ID, visible: true, peek: "" } as HDADetailed;

    server.use(
        http.untyped.put("/dataset/set_edit", () => {
            return HttpResponse.json({ message: "success", status: "success" });
        }),
        http.untyped.get("/dataset/get_edit", ({ request }) => {
            const url = new URL(request.url);
            if (url.searchParams.get("dataset_id") === DATASET_ID) {
                return HttpResponse.json({
                    attribute_inputs: [{ name: "attribute_text", type: "text" }],
                    conversion_inputs: [{ name: "conversion_text", type: "text" }],
                    conversion_disable: conversion_disable,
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

describe("DatasetAttributes", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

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

    it("saves the visibility with the other fields, and not with other operations", async () => {
        const wrapper = await mountDatasetAttributes();
        const payloads: Record<string, unknown>[] = [];
        server.use(
            http.untyped.put("/dataset/set_edit", async ({ request }) => {
                payloads.push((await request.json()) as Record<string, unknown>);
                return HttpResponse.json({ message: "success", status: "success" });
            }),
        );

        await wrapper.find("#form-element-visible input").setValue(false);
        expect(payloads).toEqual([]);

        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await flushPromises();
        await wrapper.find("#dataset-attributes-autodetect-metadata").trigger("click");
        await flushPromises();

        await wrapper.find("#dataset-attributes-default-save").trigger("click");
        await flushPromises();

        expect(payloads[0]).toMatchObject({ operation: "attributes", visible: false });
        expect(refreshHistoryItem).toHaveBeenNthCalledWith(1, expect.anything(), { visible: false });
        expect(payloads[1]).toMatchObject({ operation: "autodetect" });
        expect(payloads[1]).not.toHaveProperty("visible");
        // Once saved, the choice is not sent again: the item may have been unhidden elsewhere since
        expect(payloads[2]).toMatchObject({ operation: "attributes" });
        expect(payloads[2]).not.toHaveProperty("visible");
    });

    it("check rendering without conversion option", async () => {
        const wrapper = await mountDatasetAttributes(true);

        // 5 form buttons (GTabs nav uses <a> tags, not buttons)
        expect(wrapper.findAll("button").length).toBe(5);
        expect(wrapper.findAll("#attribute_text").length).toBe(1);
        expect(wrapper.findAll("#conversion_text").length).toBe(0);
        expect(wrapper.findAll("#datatype_text").length).toBe(1);
        expect(wrapper.findAll("#permission_text").length).toBe(1);
        expect(wrapper.findAll(".tab-pane").length).toBe(3);
        expect(wrapper.findAll(".ui-portlet-section").length).toBe(1);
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
