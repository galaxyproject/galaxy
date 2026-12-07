import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { describe, expect, it } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import type { InferenceSourceUsage, InferenceUsageRecord } from "@/api/inferenceUsage";

import InferenceUsageSection from "./InferenceUsageSection.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

function mockUsageEndpoints(today: InferenceSourceUsage[], daily: InferenceUsageRecord[]) {
    server.use(
        http.get("/api/users/{user_id}/inference_usage", ({ response }) => response(200).json(today)),
        http.get("/api/users/{user_id}/inference_usage/daily", ({ response }) => response(200).json(daily)),
    );
}

describe("InferenceUsageSection.vue", () => {
    it("renders nothing when there is no usage today, no budget, and no daily history", async () => {
        mockUsageEndpoints(
            [
                {
                    source: null,
                    requests: 0,
                    input_tokens: 0,
                    output_tokens: 0,
                    estimated: 0,
                    total_tokens: 0,
                    daily_token_budget: null,
                    remaining_tokens: null,
                    budget_percent: null,
                },
            ],
            [],
        );

        const wrapper = mount(InferenceUsageSection as object, { global: localVue });
        await flushPromises();

        expect(wrapper.find("section").exists()).toBe(false);
    });

    it("renders the budget bar when a budget is configured even with zero usage today", async () => {
        mockUsageEndpoints(
            [
                {
                    source: null,
                    requests: 0,
                    input_tokens: 0,
                    output_tokens: 0,
                    estimated: 0,
                    total_tokens: 0,
                    daily_token_budget: 20000,
                    remaining_tokens: 20000,
                    budget_percent: 0,
                },
            ],
            [],
        );

        const wrapper = mount(InferenceUsageSection as object, { global: localVue });
        await flushPromises();

        expect(wrapper.find("section").exists()).toBe(true);
        expect(wrapper.text()).toContain(`Daily token budget: ${(20000).toLocaleString()} tokens`);
        expect(wrapper.find(".quota-usage").text()).toContain(`0 tokens of ${(20000).toLocaleString()} tokens used`);
        expect(wrapper.find('[data-test-id="inference-daily-table"]').exists()).toBe(false);
    });

    it("renders per-source usage bars and the 30-day daily table", async () => {
        mockUsageEndpoints(
            [
                {
                    source: null,
                    requests: 3,
                    input_tokens: 1500,
                    output_tokens: 500,
                    estimated: 0,
                    total_tokens: 2000,
                    daily_token_budget: 10000,
                    remaining_tokens: 8000,
                    budget_percent: 20,
                },
                {
                    source: "openai",
                    requests: 3,
                    input_tokens: 1500,
                    output_tokens: 500,
                    estimated: 0,
                    total_tokens: 2000,
                    daily_token_budget: 5000,
                    remaining_tokens: 3000,
                    budget_percent: 40,
                },
            ],
            [
                {
                    day: "2026-12-07",
                    scope: "agent:router",
                    model: "gpt-4o-mini",
                    source: "openai",
                    requests: 3,
                    input_tokens: 1500,
                    output_tokens: 500,
                    estimated: 0,
                },
            ],
        );

        const wrapper = mount(InferenceUsageSection as object, { global: localVue });
        await flushPromises();

        const labels = wrapper.findAll(".storage-source-label").map((el) => el.text());
        expect(labels).toEqual(["All sources", "openai"]);

        const bars = wrapper.findAll(".quota-usage").map((el) => el.text());
        expect(bars[0]).toContain(`${(2000).toLocaleString()} tokens of ${(10000).toLocaleString()} tokens used`);
        expect(bars[1]).toContain(`${(2000).toLocaleString()} tokens of ${(5000).toLocaleString()} tokens used`);

        const table = wrapper.get('[data-test-id="inference-daily-table"]');
        const tableText = table.text();
        expect(tableText).toContain("2026-12-07");
        expect(tableText).toContain("agent:router");
        expect(tableText).toContain("gpt-4o-mini");
        expect(tableText).toContain("openai");
        expect(tableText).toContain("3");
        expect(tableText).toContain((2000).toLocaleString());
    });

    it("renders the daily table when historical usage exists even without today usage or budget", async () => {
        mockUsageEndpoints(
            [
                {
                    source: null,
                    requests: 0,
                    input_tokens: 0,
                    output_tokens: 0,
                    estimated: 0,
                    total_tokens: 0,
                    daily_token_budget: null,
                    remaining_tokens: null,
                    budget_percent: null,
                },
            ],
            [
                {
                    day: "2026-12-01",
                    scope: "plugin:jupyterlite",
                    model: "llama-4",
                    source: "litellm",
                    requests: 1,
                    input_tokens: 300,
                    output_tokens: 200,
                    estimated: 1,
                },
            ],
        );

        const wrapper = mount(InferenceUsageSection as object, { global: localVue });
        await flushPromises();

        expect(wrapper.find(".quota-summary").exists()).toBe(false);
        const tableText = wrapper.get('[data-test-id="inference-daily-table"]').text();
        expect(tableText).toContain("2026-12-01");
        expect(tableText).toContain("plugin:jupyterlite");
        expect(tableText).toContain("500");
    });

    it("displays an error alert when fetching usage fails", async () => {
        server.use(
            http.get("/api/users/{user_id}/inference_usage", ({ response }) =>
                response.untyped(HttpResponse.json({ err_msg: "Usage unavailable" }, { status: 500 })),
            ),
            http.get("/api/users/{user_id}/inference_usage/daily", ({ response }) => response(200).json([])),
        );

        const wrapper = mount(InferenceUsageSection as object, { global: localVue });
        await flushPromises();

        expect(wrapper.text()).toContain("Failed to load AI usage.");
        expect(wrapper.text()).toContain("Usage unavailable");
    });
});
