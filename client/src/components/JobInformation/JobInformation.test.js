import "@tests/vitest/mockHelpPopovers";

import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { http as mswHttp } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";

import jobResponse from "./testData/jobInformationResponse.json";

import JobInformation from "./JobInformation.vue";

vi.mock("app");

vi.mock("vue-router/composables", () => ({
    useRoute: vi.fn(() => ({})),
}));

const JOB_ID = jobResponse.id;

const localVue = getLocalVue();

const { server, http } = useServerMock();

describe("JobInformation/JobInformation.vue", () => {
    let wrapper;
    let jobInfoTable;

    beforeEach(() => {
        server.use(
            http.get("/api/configuration/decode/{encoded_id}", ({ response }) => {
                return response(200).json({ decoded_id: 123 });
            }),
            http.get("/api/jobs/{job_id}", ({ response }) => {
                return response(200).json(jobResponse);
            }),
            http.get("/api/invocations", ({ response }) => {
                return response(200).json([]);
            }),
            http.get("/api/jobs/{job_id}/console_output", ({ response }) => {
                return response(200).json({
                    stdout: "stdout",
                    stderr: "stderr",
                });
            }),
        );
    });

    const verifyValues = (rendered_entries, infoTable, backendResponse) => {
        rendered_entries.forEach((entry) => {
            const renderedText = infoTable.find(`#${entry.id}`).text();
            const backendText = entry.wrapped_in_brackets
                ? `(${backendResponse[entry.backend_key]})`
                : backendResponse[entry.backend_key];
            // use includes because we append the decoded id
            expect(renderedText.includes(backendText.toString())).toBeTruthy();
        });
    };

    beforeEach(async () => {
        const propsData = {
            jobId: JOB_ID,
        };
        wrapper = mount(JobInformation, {
            props: propsData,
            global: {
                ...localVue,
                plugins: [...(localVue.plugins ?? []), createTestingPinia({ createSpy: vi.fn, stubActions: false })],
            },
        });
        await flushPromises();
        jobInfoTable = wrapper.find("#job-information");
    });

    it("job information table should be rendered", async () => {
        // table should exist
        expect(jobInfoTable).toBeTruthy();
        const rows = jobInfoTable.findAll("tr");
        // should contain 7 rows
        expect(rows.length).toBe(7);
        const codeRows = wrapper.findAll(".code-row");
        // should contain 3 code rows
        expect(codeRows.length).toBe(3);
    });

    it("stdout and stderr should be rendered", async () => {
        ["stdout", "stderr"].forEach((std) => {
            const label = wrapper.find("#" + std);
            const value = label.find(".code");
            expect(value.text()).toBe(std);
        });
    });

    it("numbers each job message and lists its fields", async () => {
        const messages = jobInfoTable.findAll("#job-messages .job-message");
        expect(messages.length).toBe(jobResponse.job_messages.length);
        messages.forEach((message, index) => {
            expect(message.text()).toMatch(new RegExp(`^Job Message ${index + 1}:`));
            const expected = jobResponse.job_messages[index];
            expect(message.findAll("li").map((field) => field.text())).toEqual([
                `type: ${expected.type}`,
                `desc: ${expected.desc}`,
                `error_level: ${expected.error_level}`,
            ]);
        });
    });

    it("explains stream read failures and displays structured diagnostics", async () => {
        const desc = "Job failed because the tool stdout file could not be read: No such file or directory";
        server.use(
            http.get("/api/jobs/{job_id}", ({ response }) => {
                return response(200).json({
                    ...jobResponse,
                    state: "error",
                    job_messages: [{ type: "stdio_read_error", stream: "stdout", errno: 2, error_level: 3, desc }],
                });
            }),
        );
        wrapper.unmount();
        wrapper = mount(JobInformation, {
            propsData: { jobId: JOB_ID },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        await flushPromises();

        const message = wrapper.find("#job-messages .job-message").text();
        expect(message).toContain(desc);
        expect(message).toContain("type: stdio_read_error");
        expect(message).toContain("stream: stdout");
        expect(message).toContain("errno: 2");
    });

    it("job_information API content", async () => {
        const rendered_entries = [
            { id: "galaxy-tool-id", backend_key: "tool_id" },
            { id: "galaxy-tool-version", backend_key: "tool_version" },
            { id: "encoded-copied-from-job-id", backend_key: "copied_from_job_id" },
        ];
        verifyValues(rendered_entries, jobInfoTable, jobResponse);
        expect(wrapper.find('td[data-description="galaxy-job-state"]').exists()).toBe(true);
        expect(wrapper.find("#encoded-job-id").text()).toContain(JOB_ID);
        expect(wrapper.find("#encoded-job-id button").attributes("title")).toBe("Copy Job API ID");
        expect(wrapper.find("#encoded-copied-from-job-id button").attributes("title")).toBe("Copy Source Job API ID");
    });
});

describe("JobInformation/JobInformation.vue invocation lookup", () => {
    it("renders the job and reports an invocation lookup that fails to reach the server", async () => {
        server.use(
            http.get("/api/configuration/decode/{encoded_id}", ({ response }) => {
                return response(200).json({ decoded_id: 123 });
            }),
            http.get("/api/jobs/{job_id}", ({ response }) => {
                return response(200).json(jobResponse);
            }),
            mswHttp.get("/api/invocations", () => HttpResponse.error()),
            http.get("/api/jobs/{job_id}/console_output", ({ response }) => {
                return response(200).json({ stdout: "stdout", stderr: "stderr" });
            }),
        );
        const wrapper = mount(JobInformation, {
            propsData: { jobId: JOB_ID },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        await flushPromises();

        expect(wrapper.find("#job-information").exists()).toBe(true);
        expect(wrapper.find("#invocation-lookup-error").text()).toContain(
            "Could not determine the workflow invocation",
        );
    });

    it("ignores a lookup that resolves after the job changed", async () => {
        let releaseFirstLookup = () => {};
        server.use(
            http.get("/api/configuration/decode/{encoded_id}", ({ response }) => {
                return response(200).json({ decoded_id: 123 });
            }),
            http.get("/api/jobs/{job_id}", ({ response, params }) => {
                return response(200).json({ ...jobResponse, id: params.job_id });
            }),
            mswHttp.get("/api/invocations", async ({ request }) => {
                if (new URL(request.url).searchParams.get("job_id") === "first_job") {
                    await new Promise((resolve) => (releaseFirstLookup = resolve));
                    return HttpResponse.json([{ id: "first_job_invocation" }]);
                }
                return HttpResponse.json([]);
            }),
            http.get("/api/jobs/{job_id}/console_output", ({ response }) => {
                return response(200).json({ stdout: "stdout", stderr: "stderr" });
            }),
        );
        const wrapper = mount(JobInformation, {
            propsData: { jobId: "first_job" },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        await flushPromises();

        await wrapper.setProps({ jobId: "second_job" });
        await flushPromises();
        releaseFirstLookup();
        await flushPromises();

        expect(wrapper.text()).not.toContain("first_job_invocation");
        expect(wrapper.find("#invocation-lookup-error").exists()).toBe(false);
    });
});

describe("JobInformation/JobInformation.vue invocation lookup when returning to a job", () => {
    it("ignores the original lookup's late failure after switching away and back", async () => {
        let firstJobLookups = 0;
        let failFirstLookup = () => {};
        server.use(
            http.get("/api/configuration/decode/{encoded_id}", ({ response }) => {
                return response(200).json({ decoded_id: 123 });
            }),
            http.get("/api/jobs/{job_id}", ({ response, params }) => {
                return response(200).json({ ...jobResponse, id: params.job_id });
            }),
            mswHttp.get("/api/invocations", async ({ request }) => {
                if (new URL(request.url).searchParams.get("job_id") !== "first_job") {
                    return HttpResponse.json([]);
                }
                firstJobLookups++;
                if (firstJobLookups === 1) {
                    await new Promise((resolve) => (failFirstLookup = resolve));
                    return HttpResponse.error();
                }
                return HttpResponse.json([{ id: "first_job_invocation" }]);
            }),
            http.get("/api/jobs/{job_id}/console_output", ({ response }) => {
                return response(200).json({ stdout: "stdout", stderr: "stderr" });
            }),
        );
        const wrapper = mount(JobInformation, {
            propsData: { jobId: "first_job" },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        await flushPromises();
        await wrapper.setProps({ jobId: "second_job" });
        await flushPromises();
        await wrapper.setProps({ jobId: "first_job" });
        await flushPromises();
        expect(wrapper.text()).toContain("first_job_invocation");

        failFirstLookup();
        await flushPromises();

        expect(wrapper.text()).toContain("first_job_invocation");
        expect(wrapper.find("#invocation-lookup-error").exists()).toBe(false);
    });
});

describe("JobInformation/JobInformation.vue rerun indicator", () => {
    it("fetches the job's tool to decide whether to offer a rerun", async () => {
        server.use(
            http.get("/api/configuration/decode/{encoded_id}", ({ response }) => {
                return response(200).json({ decoded_id: 123 });
            }),
            http.get("/api/jobs/{job_id}", ({ response }) => {
                return response(200).json(jobResponse);
            }),
            http.get("/api/invocations", ({ response }) => {
                return response(200).json([]);
            }),
            http.get("/api/jobs/{job_id}/console_output", ({ response }) => {
                return response(200).json({ stdout: "stdout", stderr: "stderr" });
            }),
            mswHttp.get("/api/tools/:tool_id", () =>
                HttpResponse.json({ id: jobResponse.tool_id, is_workflow_compatible: true }),
            ),
        );
        const wrapper = mount(JobInformation, {
            propsData: { jobId: JOB_ID, includeRerunIndicator: true },
            localVue,
            pinia: createTestingPinia({ createSpy: vi.fn, stubActions: false }),
        });
        // The tool store fetches via axios, whose response needs more than a microtask flush
        await flushPromises();
        await new Promise((resolve) => setTimeout(resolve, 100));
        await flushPromises();

        expect(wrapper.find("[title='Rerun this job']").exists()).toBe(true);
    });
});
