import { createTestingPinia } from "@pinia/testing";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import WorkflowProtectedInputsAlert from "./WorkflowProtectedInputsAlert.vue";

const NOT_PROTECTED = { protected: false };
const NOT_READY = { protected: true, scheme: "crypt4gh", ready: false, expires_at: null };
const READY_THURSDAY = { protected: true, scheme: "crypt4gh", ready: true, expires_at: "2026-10-08T12:00:00" };
const READY_FRIDAY = { protected: true, scheme: "crypt4gh", ready: true, expires_at: "2026-10-09T12:00:00" };

const STATUSES: Record<string, object> = {
    plain: NOT_PROTECTED,
    not_ready: NOT_READY,
    not_ready_2: NOT_READY,
    thursday: READY_THURSDAY,
    friday: READY_FRIDAY,
};

const { server, http } = useServerMock();

function selected(...datasets: [string, string][]) {
    return { batch: false, product: false, values: datasets.map(([id, src]) => ({ id, src, map_over_type: null })) };
}

async function mountAlert(inputs: Record<string, unknown>, crypt4ghEnabled = true) {
    const requested: string[] = [];
    server.use(
        http.get("/api/datasets/{dataset_id}/protection", ({ params, response }) => {
            requested.push(params.dataset_id);
            return response(200).json(STATUSES[params.dataset_id] as never);
        }),
    );
    const pinia = createTestingPinia({
        createSpy: vi.fn,
        initialState: { configurationStore: { config: { crypt4gh_enabled: crypt4ghEnabled }, isLoaded: true } },
    });
    const wrapper = mount(WorkflowProtectedInputsAlert, {
        props: { inputs },
        global: { plugins: [pinia], stubs: { GAlert: { template: "<div><slot /></div>" } } },
    });
    await flushPromises();
    return { wrapper, requested };
}

function startBeforeText(wrapper: Awaited<ReturnType<typeof mountAlert>>["wrapper"]) {
    const alert = wrapper.find(".workflow-protected-inputs-start-before");
    return alert.exists() ? alert.find("b").text() : null;
}

describe("WorkflowProtectedInputsAlert", () => {
    it("shows the earliest time a step can start with the selected encrypted datasets", async () => {
        const { wrapper } = await mountAlert({ 0: selected(["friday", "hda"]), 1: selected(["thursday", "hda"]) });

        expect(startBeforeText(wrapper)).toBe(new Date("2026-10-08T12:00:00Z").toLocaleString());
        expect(wrapper.find(".workflow-protected-inputs-not-authorized").exists()).toBe(false);
    });

    it("counts the selected encrypted datasets that are not authorized", async () => {
        const { wrapper } = await mountAlert({
            0: selected(["not_ready", "hda"], ["not_ready_2", "hda"]),
            1: selected(["friday", "hda"]),
        });

        expect(wrapper.find(".workflow-protected-inputs-not-authorized").text()).toBe(
            "2 of the selected encrypted datasets are not authorized for your jobs. " +
                "Authorize them with the key icon in your history before running the workflow.",
        );
        expect(startBeforeText(wrapper)).toBe(new Date("2026-10-09T12:00:00Z").toLocaleString());
    });

    it("shows nothing for datasets that are not encrypted", async () => {
        const { wrapper } = await mountAlert({ 0: selected(["plain", "hda"]) });

        expect(wrapper.text()).toBe("");
    });

    it("leaves collections and unset inputs out", async () => {
        const { wrapper, requested } = await mountAlert({ 0: selected(["collection", "hdca"]), 1: null, 2: "text" });

        expect(requested).toEqual([]);
        expect(wrapper.text()).toBe("");
    });

    it("checks each selected dataset once", async () => {
        const { wrapper, requested } = await mountAlert({ 0: selected(["thursday", "hda"]) });

        await wrapper.setProps({ inputs: { 0: selected(["thursday", "hda"]), 1: selected(["friday", "hda"]) } });
        await flushPromises();

        expect(requested).toEqual(["thursday", "friday"]);
    });

    it("makes no requests when Crypt4GH is not enabled", async () => {
        const { wrapper, requested } = await mountAlert({ 0: selected(["thursday", "hda"]) }, false);

        expect(requested).toEqual([]);
        expect(wrapper.text()).toBe("");
    });
});
