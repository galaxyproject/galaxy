import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { afterEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type { InferenceUserUsage } from "@/api/inferenceUsage";

import InferenceUsage from "./InferenceUsage.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

function makeRow(index: number): InferenceUserUsage {
    return {
        user_id: `user-${index}`,
        user_email: `user${index}@example.org`,
        model: "gpt-4o-mini",
        source: "openai",
        requests: index + 1,
        input_tokens: 1000 + index,
        output_tokens: 500,
        estimated: index % 2,
    };
}

describe("admin/InferenceUsage.vue", () => {
    afterEach(() => {
        vi.useRealTimers();
    });

    it("loads default 30-day UTC usage on mount and displays all columns", async () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-12-07T12:00:00Z"));

        const requests: Array<Record<string, string | null>> = [];
        server.use(
            http.get("/api/inference_usage", ({ request, response }) => {
                const url = new URL(request.url);
                requests.push({
                    start_date: url.searchParams.get("start_date"),
                    end_date: url.searchParams.get("end_date"),
                    limit: url.searchParams.get("limit"),
                    offset: url.searchParams.get("offset"),
                });
                return response(200).json([makeRow(0)]);
            }),
        );

        const wrapper = mount(InferenceUsage as object, {
            props: { pageSize: 2 },
            global: localVue,
        });
        await flushPromises();

        expect(requests).toEqual([
            {
                start_date: "2026-11-08",
                end_date: "2026-12-07",
                limit: "3",
                offset: "0",
            },
        ]);

        const text = wrapper.get('[data-test-id="admin-inference-usage-table"]').text();
        expect(text).toContain("user0@example.org");
        expect(text).toContain("gpt-4o-mini");
        expect(text).toContain("openai");
        expect(text).toContain((1000).toLocaleString());
        expect(text).toContain("500");
        expect(text).toContain((1500).toLocaleString());
        expect(wrapper.get('[data-test-id="paging-range"]').text()).toBe("Showing 1 to 1");
    });

    it("applies updated date range and resets offset to 0", async () => {
        const requests: Array<Record<string, string | null>> = [];
        server.use(
            http.get("/api/inference_usage", ({ request, response }) => {
                const url = new URL(request.url);
                const offset = Number(url.searchParams.get("offset") ?? "0");
                requests.push({
                    start_date: url.searchParams.get("start_date"),
                    end_date: url.searchParams.get("end_date"),
                    limit: url.searchParams.get("limit"),
                    offset: String(offset),
                });
                if (offset === 0) {
                    return response(200).json([makeRow(0), makeRow(1), makeRow(2)]);
                }
                return response(200).json([makeRow(2)]);
            }),
        );

        const wrapper = mount(InferenceUsage as object, {
            props: { pageSize: 2 },
            global: localVue,
        });
        await flushPromises();

        await wrapper.get('[data-test-id="next-page"]').trigger("click");
        await flushPromises();
        expect(requests[1]?.offset).toBe("2");

        await wrapper.get("#inference-start-date").setValue("2026-12-01");
        await wrapper.get("#inference-end-date").setValue("2026-12-05");
        await wrapper.get("form").trigger("submit");
        await flushPromises();

        expect(requests[2]).toEqual({
            start_date: "2026-12-01",
            end_date: "2026-12-05",
            limit: "3",
            offset: "0",
        });
    });

    it("pages forward and backward using limit/offset and disables boundary buttons", async () => {
        server.use(
            http.get("/api/inference_usage", ({ request, response }) => {
                const url = new URL(request.url);
                const offset = Number(url.searchParams.get("offset") ?? "0");
                if (offset === 0) {
                    return response(200).json([makeRow(0), makeRow(1), makeRow(2)]);
                }
                return response(200).json([makeRow(2)]);
            }),
        );

        const wrapper = mount(InferenceUsage as object, {
            props: { pageSize: 2 },
            global: localVue,
        });
        await flushPromises();

        const prevButton = wrapper.get('[data-test-id="previous-page"]');
        const nextButton = wrapper.get('[data-test-id="next-page"]');

        expect(prevButton.classes()).toContain("g-disabled");
        expect(nextButton.classes()).not.toContain("g-disabled");
        expect(wrapper.get('[data-test-id="paging-range"]').text()).toBe("Showing 1 to 2");

        await nextButton.trigger("click");
        await flushPromises();

        expect(prevButton.classes()).not.toContain("g-disabled");
        expect(nextButton.classes()).toContain("g-disabled");
        expect(wrapper.get('[data-test-id="paging-range"]').text()).toBe("Showing 3 to 3");
        expect(wrapper.get('[data-test-id="admin-inference-usage-table"]').text()).toContain("user2@example.org");

        await prevButton.trigger("click");
        await flushPromises();

        expect(prevButton.classes()).toContain("g-disabled");
        expect(nextButton.classes()).not.toContain("g-disabled");
        expect(wrapper.get('[data-test-id="paging-range"]').text()).toBe("Showing 1 to 2");
    });

    it("shows empty state alert when no rows return", async () => {
        server.use(http.get("/api/inference_usage", ({ response }) => response(200).json([])));

        const wrapper = mount(InferenceUsage as object, { global: localVue });
        await flushPromises();

        expect(wrapper.text()).toContain("No AI usage recorded for this date range.");
        expect(wrapper.find('[data-test-id="paging-range"]').exists()).toBe(false);
    });

    it("keeps paging within the applied date range until Apply is submitted", async () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date("2026-12-07T12:00:00Z"));

        const requests: Array<Record<string, string | null>> = [];
        server.use(
            http.get("/api/inference_usage", ({ request, response }) => {
                const url = new URL(request.url);
                const offset = Number(url.searchParams.get("offset") ?? "0");
                requests.push({
                    start_date: url.searchParams.get("start_date"),
                    end_date: url.searchParams.get("end_date"),
                    offset: String(offset),
                });
                if (offset === 0) {
                    return response(200).json([makeRow(0), makeRow(1), makeRow(2)]);
                }
                return response(200).json([makeRow(2)]);
            }),
        );

        const wrapper = mount(InferenceUsage as object, {
            props: { pageSize: 2 },
            global: localVue,
        });
        await flushPromises();

        await wrapper.get("#inference-start-date").setValue("2026-12-01");
        await wrapper.get("#inference-end-date").setValue("2026-12-05");

        await wrapper.get('[data-test-id="next-page"]').trigger("click");
        await flushPromises();

        expect(requests[1]).toEqual({
            start_date: "2026-11-08",
            end_date: "2026-12-07",
            offset: "2",
        });

        await wrapper.get('[data-test-id="previous-page"]').trigger("click");
        await flushPromises();

        expect(requests[2]).toEqual({
            start_date: "2026-11-08",
            end_date: "2026-12-07",
            offset: "0",
        });
    });

    it("shows an error alert without empty state text when the API returns an error", async () => {
        server.use(
            http.get("/api/inference_usage", ({ response }) =>
                response.untyped(
                    HttpResponse.json({ err_msg: "Usage is kept for 90 days; ask for fewer days." }, { status: 400 }),
                ),
            ),
        );

        const wrapper = mount(InferenceUsage as object, { global: localVue });
        await flushPromises();

        expect(wrapper.text()).toContain("Usage is kept for 90 days; ask for fewer days.");
        expect(wrapper.text()).not.toContain("No AI usage recorded for this date range.");
    });
});
