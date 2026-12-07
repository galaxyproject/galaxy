import { createTestingPinia } from "@pinia/testing";
import { enableAutoUnmount, mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { defineComponent } from "vue";

import { useServerMock } from "@/api/client/__mocks__";

import { useFetchJobMonitor } from "./fetch";

const { server, http } = useServerMock();

enableAutoUnmount(afterEach);

/** Serves one fetch per call: fetch N starts a job `job-N` that ends in `jobStates[N - 1]`. */
function serveFetchJobs(...jobStates: string[]) {
    let fetchCount = 0;
    server.use(
        http.post("/api/tools/fetch", ({ response }) => {
            fetchCount++;
            return response.untyped(
                Response.json({ jobs: [{ id: `job-${fetchCount}` }], outputs: [], output_collections: [] }),
            );
        }),
        http.get("/api/jobs/{job_id}", ({ params, response }) => {
            const jobNumber = Number(params.job_id.replace("job-", ""));
            return response.untyped(Response.json({ id: params.job_id, state: jobStates[jobNumber - 1], stderr: "" }));
        }),
    );
}

function mountFetchJobMonitor() {
    let monitor!: ReturnType<typeof useFetchJobMonitor>;
    mount(
        defineComponent({
            setup() {
                monitor = useFetchJobMonitor();
                return () => null;
            },
        }),
    );
    return monitor;
}

const PAYLOAD = { history_id: "history-1", targets: [] };

describe("useFetchJobMonitor", () => {
    beforeEach(() => {
        setActivePinia(createTestingPinia({ createSpy: vi.fn, stubActions: false }));
    });

    it("reports a failed fetch after an earlier one completed", async () => {
        serveFetchJobs("ok", "error");
        const { fetchAndWatch, fetchComplete, fetchError } = mountFetchJobMonitor();

        await fetchAndWatch(PAYLOAD);
        await flushPromises();
        expect(fetchComplete.value).toBe(true);
        await fetchAndWatch(PAYLOAD);
        await flushPromises();

        expect(fetchComplete.value).toBe(false);
        expect(fetchError.value).toBe(
            "Unknown error encountered while running your data import job, this could be a server issue or a problem with the upload definition.",
        );
    });
});
