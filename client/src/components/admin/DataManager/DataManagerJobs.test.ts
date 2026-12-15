import { createTestRouter, getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import axios from "axios";
import flushPromises from "flush-promises";
import { describe, expect, it, vi } from "vitest";

import DataManagerJobs from "./DataManagerJobs.vue";

vi.mock("axios");

const ROUTES = [
    { path: "/datamanager", name: "DataManager", component: { template: "<div />" } },
    { path: "/datamanager/job/:id", name: "DataManagerJob", component: { template: "<div />" } },
];

const RESPONSE = {
    dataManager: { name: "Fetch genome", description: "Download a reference", toolUrl: "/tool_runner?id=dm1" },
    jobs: [
        { encId: "a1", updateTime: "2026-01-01T00:00:00", state: "ok", user: "ada", commandLine: "fetch hg38" },
        { encId: "b2", updateTime: "2026-01-02T00:00:00", state: "error", user: "bob", commandLine: "fetch mm10" },
    ],
    viewOnly: false,
    message: "",
    status: "",
};

async function mountDataManagerJobs() {
    vi.mocked(axios.get).mockResolvedValue({ data: RESPONSE });
    const wrapper = mount(DataManagerJobs as object, {
        props: { id: "dm1" },
        global: withPlugins(getLocalVue(), createTestRouter(ROUTES)),
    });
    await vi.waitFor(() => expect(axios.get).toHaveBeenCalled());
    await flushPromises();
    return wrapper;
}

function searchValue(wrapper: Awaited<ReturnType<typeof mountDataManagerJobs>>) {
    return (wrapper.find("input").element as HTMLInputElement).value;
}

describe("DataManagerJobs", () => {
    it("filters the jobs table by the typed search text", async () => {
        const wrapper = await mountDataManagerJobs();
        const search = wrapper.find("input");
        expect(search.classes()).toContain("g-form-input");
        expect(search.attributes("placeholder")).toBe("Type to Search");
        expect(wrapper.find("table").text()).toContain("ada");
        expect(wrapper.find("table").text()).toContain("bob");

        await search.setValue("bob");

        expect(wrapper.find("table").text()).not.toContain("ada");
        expect(wrapper.find("table").text()).toContain("bob");
    });

    it("clears the search on Escape", async () => {
        const wrapper = await mountDataManagerJobs();
        await wrapper.find("input").setValue("bob");
        expect(searchValue(wrapper)).toBe("bob");

        await wrapper.find("input").trigger("keyup.esc");

        expect(searchValue(wrapper)).toBe("");
        expect(wrapper.find("table").text()).toContain("ada");
    });
});
