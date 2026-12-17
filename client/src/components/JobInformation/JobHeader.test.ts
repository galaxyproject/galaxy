import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import type { JobBaseModel } from "@/api/jobs";
import { type Tool, useToolStore } from "@/stores/toolStore";

import JobHeader from "./JobHeader.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

describe("JobHeader", () => {
    it("names the tool of a job that ran an older version than the tool list holds", async () => {
        const latest = { id: "toolshed/repos/owner/fastqc/fastqc/0.2", name: "FastQC" } as Tool;
        const older = { id: "toolshed/repos/owner/fastqc/fastqc/0.1", name: "FastQC" } as Tool;
        server.use(
            http.get("/api/tools/entries", ({ request, response }) => {
                const toolIds = new URL(request.url).searchParams.getAll("tool_ids");
                return response(200).json(toolIds.includes(older.id) ? [{ ...older }] : []);
            }),
        );
        const pinia = createPinia();
        setActivePinia(pinia);
        useToolStore().saveAllTools([latest]);

        const wrapper = mount(JobHeader as object, {
            props: { jobId: "job1", job: { id: "job1", tool_id: older.id, state: "ok" } as JobBaseModel },
            global: {
                ...withPlugins(localVue, pinia),
                stubs: { ...localVue.stubs, JobState: true, RerunJobButton: true },
            },
        });

        await vi.waitFor(() => expect(wrapper.find(".job-header-title").text()).toBe("FastQC"));
    });
});
