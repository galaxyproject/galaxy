import { createTestingPinia } from "@pinia/testing";
import { getFakeRegisteredUser } from "@tests/test-data";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { HttpResponse } from "msw";
import { describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";
import type { JobBaseModel } from "@/api/jobs";
import { useUserStore } from "@/stores/userStore";

import JobDetails from "./JobDetails.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

const JobInformationStub = {
    name: "JobInformation",
    template: "<div><slot name='extra-code-rows' /></div>",
};

async function mountJobDetails(isAdmin: boolean) {
    server.use(
        http.get("/api/jobs/{job_id}", ({ response }) =>
            response.untyped(HttpResponse.json({ id: "job1", tool_id: "cat1", state: "ok" })),
        ),
    );
    const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
    useUserStore(pinia).currentUser = getFakeRegisteredUser({ is_admin: isAdmin });
    const wrapper = mount(JobDetails as object, {
        props: { jobId: "job1" },
        global: {
            ...localVue,
            plugins: [pinia],
            stubs: { JobInformation: true, JobParameters: true, JobMetrics: true, JobDestinationParams: true },
        },
    });
    await flushPromises();
    return wrapper;
}

describe("JobDetails", () => {
    it("shows the traceback of a job passed in from the admin job list", () => {
        const adminListJob = { id: "job1", state: "error", traceback: "Traceback (most recent call last): ..." };
        const wrapper = mount(JobDetails as object, {
            props: { job: adminListJob as unknown as JobBaseModel },
            global: {
                ...localVue,
                stubs: { JobInformation: JobInformationStub, JobParameters: true, JobMetrics: true, HelpText: true },
            },
        });

        expect(wrapper.text()).toContain("Traceback (most recent call last): ...");
    });

    it("mounts no parameters or metrics when the job fails to load", async () => {
        server.use(
            http.get("/api/jobs/{job_id}", ({ response }) =>
                response.untyped(HttpResponse.json({ err_msg: "Invalid id" }, { status: 400 })),
            ),
        );
        const wrapper = mount(JobDetails as object, {
            props: { jobId: "bad-id" },
            global: {
                ...localVue,
                plugins: [createTestingPinia({ createSpy: vi.fn, stubActions: false })],
                stubs: { JobParameters: true, JobMetrics: true },
            },
        });
        await flushPromises();

        expect(wrapper.findComponent({ name: "JobInformation" }).text()).toContain("Invalid id");
        ["JobParameters", "JobMetrics"].forEach((name) => expect(wrapper.findComponent({ name }).exists()).toBe(false));
    });

    it("shows the load error in the header instead of a spinner", async () => {
        server.use(
            http.get("/api/jobs/{job_id}", ({ response }) =>
                response.untyped(HttpResponse.json({ err_msg: "Invalid id" }, { status: 400 })),
            ),
        );
        const wrapper = mount(JobDetails as object, {
            props: { jobId: "bad-id", showHeader: true },
            global: {
                ...localVue,
                plugins: [createTestingPinia({ createSpy: vi.fn, stubActions: false })],
                stubs: { JobInformation: true, JobParameters: true, JobMetrics: true },
            },
        });
        const header = wrapper.findComponent({ name: "JobHeader" });
        expect(header.findComponent({ name: "LoadingSpan" }).exists()).toBe(true);
        await flushPromises();

        expect(header.text()).toContain("Invalid id");
        expect(header.findComponent({ name: "LoadingSpan" }).exists()).toBe(false);
    });

    it("loads the job with one request when the header is shown", async () => {
        const requestedUrls: string[] = [];
        server.use(
            http.get("/api/jobs/{job_id}", ({ request, response }) => {
                requestedUrls.push(request.url);
                return response.untyped(HttpResponse.json({ id: "job1", tool_id: "cat1", state: "ok" }));
            }),
        );
        mount(JobDetails as object, {
            props: { jobId: "job1", showHeader: true },
            global: {
                ...localVue,
                plugins: [createTestingPinia({ createSpy: vi.fn, stubActions: false })],
                stubs: { JobInformation: true, JobParameters: true, JobMetrics: true, RerunJobButton: true },
            },
        });
        await flushPromises();

        expect(requestedUrls).toHaveLength(1);
        expect(requestedUrls[0]).toContain("full=true");
    });

    it("keeps the loaded job mounted when a later poll fails", async () => {
        vi.useFakeTimers();
        let calls = 0;
        server.use(
            http.get("/api/jobs/{job_id}", ({ response }) => {
                calls++;
                if (calls === 1) {
                    return response.untyped(HttpResponse.json({ id: "job1", state: "running" }));
                }
                return response.untyped(HttpResponse.json({ err_msg: "Bad gateway" }, { status: 502 }));
            }),
        );
        const wrapper = mount(JobDetails as object, {
            props: { jobId: "job1" },
            global: {
                ...localVue,
                plugins: [createTestingPinia({ createSpy: vi.fn, stubActions: false })],
                stubs: { JobInformation: true, JobParameters: true, JobMetrics: true },
            },
        });
        await flushPromises();
        const parameters = wrapper.findComponent({ name: "JobParameters" });
        expect(parameters.exists()).toBe(true);

        await vi.advanceTimersByTimeAsync(1000);
        await flushPromises();

        expect(calls).toBeGreaterThan(1);
        expect(wrapper.text()).not.toContain("Bad gateway");
        // Same instance: the failed poll didn't remount the children
        expect(wrapper.findComponent({ name: "JobParameters" }).vm).toBe(parameters.vm);
        wrapper.unmount();
        vi.useRealTimers();
    });

    it("shows destination parameters to admins", async () => {
        const wrapper = await mountJobDetails(true);
        expect(wrapper.findComponent({ name: "JobDestinationParams" }).exists()).toBe(true);
    });

    it("hides destination parameters from non-admins", async () => {
        const wrapper = await mountJobDetails(false);
        expect(wrapper.findComponent({ name: "JobDestinationParams" }).exists()).toBe(false);
    });
});
