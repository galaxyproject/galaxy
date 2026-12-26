import { getLocalVue } from "@tests/vitest/helpers";
import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { components } from "@/api";
import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import AdminExtensionSettings from "./AdminExtensionSettings.vue";

type AdminSettingsForm = components["schemas"]["AdminSettingsForm"];

const localVue = getLocalVue(true);
const SETTINGS_URL = "/api/admin/extensions/{extension_id}/items/{item_id}/settings";

function makeForm(
    override: string | null,
    configured: { runner_id: string; value: string }[] | null = [{ runner_id: "gcp_batch", value: "l4" }],
): AdminSettingsForm {
    return {
        id: "gcp_batch",
        title: "Google Cloud Batch",
        settings: [
            {
                key: "gpu_type",
                label: "GPU type",
                help: "The type of GPU given to jobs.",
                default: "l4",
                options: [
                    { value: "t4", label: "NVIDIA T4" },
                    { value: "l4", label: "NVIDIA L4" },
                ],
                configured_values: configured,
                override,
            },
        ],
    };
}

const { server, http } = useServerMock();

async function mountSettings() {
    const wrapper = mount(AdminExtensionSettings as object, {
        global: localVue,
        props: { extensionId: "anvil", itemId: "batch" },
    });
    await flushPromises();
    return wrapper;
}

function selectedValue(wrapper: Awaited<ReturnType<typeof mountSettings>>) {
    return (wrapper.find("select").element as HTMLSelectElement).value;
}

describe("AdminExtensionSettings", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it("selects the configured-value choice when there is no override", async () => {
        server.use(http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null))));

        const wrapper = await mountSettings();

        expect(wrapper.text()).toContain("Google Cloud Batch");
        expect(selectedValue(wrapper)).toBe("");
        expect(wrapper.find("[data-description='configured gpu_type']").text()).toBe("Configured value: NVIDIA L4");
    });

    it("selects the saved override", async () => {
        server.use(http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm("t4"))));

        const wrapper = await mountSettings();

        expect(selectedValue(wrapper)).toBe("t4");
    });

    it("lists each runner when their configured values differ", async () => {
        const configured = [
            { runner_id: "batch_a", value: "t4" },
            { runner_id: "batch_b", value: "l4" },
        ];
        server.use(http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null, configured))));

        const wrapper = await mountSettings();

        expect(wrapper.find("[data-description='configured gpu_type']").text()).toBe(
            "Configured values: NVIDIA T4 (batch_a), NVIDIA L4 (batch_b)",
        );
    });

    it("says so when no job runner uses the setting", async () => {
        server.use(http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null, []))));

        const wrapper = await mountSettings();

        expect(wrapper.find("[data-description='configured gpu_type']").text()).toContain("No job runner");
    });

    it("shows the default when the settings are not read by a job runner", async () => {
        server.use(http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null, null))));

        const wrapper = await mountSettings();

        expect(wrapper.find("[data-description='configured gpu_type']").text()).toBe("Default value: NVIDIA L4");
    });

    it("saves the chosen value as an override", async () => {
        let body: unknown;
        server.use(
            http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null))),
            http.put(SETTINGS_URL, async ({ request, response }) => {
                body = await request.json();
                return response(200).json(makeForm("t4"));
            }),
        );
        const wrapper = await mountSettings();

        await wrapper.find("select").setValue("t4");
        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(body).toEqual({ values: { gpu_type: "t4" } });
        expect(wrapper.text()).toContain("Settings saved.");
        expect(selectedValue(wrapper)).toBe("t4");
    });

    it("sends null to remove an override when the configured-value choice is saved", async () => {
        let body: unknown;
        server.use(
            http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm("t4"))),
            http.put(SETTINGS_URL, async ({ request, response }) => {
                body = await request.json();
                return response(200).json(makeForm(null));
            }),
        );
        const wrapper = await mountSettings();

        await wrapper.find("select").setValue("");
        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(body).toEqual({ values: { gpu_type: null } });
        expect(selectedValue(wrapper)).toBe("");
    });

    it("displays the server message when saving fails", async () => {
        server.use(
            http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null))),
            http.put(SETTINGS_URL, ({ response }) =>
                response("4XX").json(
                    { err_msg: "'v100' is not a valid value for 'gpu_type'.", err_code: 400 },
                    { status: 400 },
                ),
            ),
        );
        const wrapper = await mountSettings();

        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(wrapper.text()).toContain("'v100' is not a valid value for 'gpu_type'.");
        expect(wrapper.text()).not.toContain("Settings saved.");
    });

    it("displays the server message when the settings cannot be loaded", async () => {
        server.use(
            http.get(SETTINGS_URL, ({ response }) =>
                response("4XX").json({ err_msg: "No settings item 'batch'.", err_code: 404 }, { status: 404 }),
            ),
        );

        const wrapper = await mountSettings();

        expect(wrapper.text()).toContain("No settings item 'batch'.");
        expect(wrapper.find("form").exists()).toBe(false);
    });

    it("displays an error instead of the loading message when the request to load fails", async () => {
        server.use(http.get(SETTINGS_URL, () => HttpResponse.error()));

        const wrapper = await mountSettings();

        expect(wrapper.find(".alert-danger, [role='alert']").exists()).toBe(true);
        expect(wrapper.text()).not.toContain("Loading settings");
    });

    it("can save again after the request to save fails", async () => {
        let attempts = 0;
        server.use(
            http.get(SETTINGS_URL, ({ response }) => response(200).json(makeForm(null))),
            http.put(SETTINGS_URL, ({ response }) => {
                attempts += 1;
                return attempts === 1 ? HttpResponse.error() : response(200).json(makeForm("t4"));
            }),
        );
        const wrapper = await mountSettings();
        await wrapper.find("select").setValue("t4");

        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(wrapper.text()).not.toContain("Settings saved.");
        expect(wrapper.find("button[type='submit']").attributes("disabled")).toBeUndefined();

        await wrapper.find("form").trigger("submit");
        await flushPromises();

        expect(wrapper.text()).toContain("Settings saved.");
        expect(selectedValue(wrapper)).toBe("t4");
    });
});
