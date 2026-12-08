import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import { type QuotaUsage, toQuotaUsage, toTokenUsage } from "./model";

import QuotaUsageBar from "./QuotaUsageBar.vue";

const localVue = getLocalVue();
const { server, http } = useServerMock();

const NON_DEFAULT_QUOTA_USAGE: QuotaUsage = toQuotaUsage({
    quota_source_label: "The label",
    quota_bytes: 68468436,
    total_disk_usage: 4546654,
    quota_percent: 20,
});

const UNLIMITED_USAGE: QuotaUsage = toQuotaUsage({
    quota_source_label: "Unlimited",
    quota_bytes: undefined,
    total_disk_usage: 4546654,
    quota_percent: undefined,
});

function mountQuotaUsageBarWith(quotaUsage: QuotaUsage) {
    const wrapper = mount(QuotaUsageBar as object, { props: { quotaUsage }, localVue });
    return wrapper;
}

describe("QuotaUsageBar.vue", () => {
    beforeEach(() => {
        // The bar looks up the names of the storages using its source
        server.use(http.get("/api/object_stores", ({ response }) => response(200).json([])));
    });

    it("names each progress bar by its storage source and retains its quota value", () => {
        const wrapper = mountQuotaUsageBarWith(NON_DEFAULT_QUOTA_USAGE);
        const progress = wrapper.get('[role="progressbar"]');

        expect(progress.attributes("aria-label")).toBe("The label disk quota used");
        expect(progress.attributes("aria-valuenow")).toBe("20");
        expect(progress.attributes("aria-valuemax")).toBe("100");
    });

    it("names the usage bar for an unlimited storage source", () => {
        const wrapper = mountQuotaUsageBarWith(UNLIMITED_USAGE);
        expect(wrapper.get('[role="progressbar"]').attributes("aria-label")).toBe("Unlimited disk quota used");
    });

    it("should display the quota source label when the quota source is not the default one", async () => {
        const wrapper = mountQuotaUsageBarWith(NON_DEFAULT_QUOTA_USAGE);
        const storageSourceLabel = wrapper.find(".storage-source-label");
        // TODO: explicit any because the type of the vm is not correctly inferred, remove when fixed
        expect((wrapper.vm as any).isDefaultQuota).toBe(false);
        expect(storageSourceLabel.exists()).toBe(true);
        expect(storageSourceLabel.text()).toBe(NON_DEFAULT_QUOTA_USAGE.rawSourceLabel);
    });

    it("names a source labelled like the default one", async () => {
        const wrapper = mountQuotaUsageBarWith(toQuotaUsage({ quota_source_label: "Default", total_disk_usage: 0 }));
        expect(wrapper.find(".storage-source-label").text()).toBe("Default");
    });

    it("should show the usage percent when there is a quota limit", async () => {
        const wrapper = mountQuotaUsageBarWith(NON_DEFAULT_QUOTA_USAGE);
        const percentText = wrapper.find(".quota-percent-text");
        // TODO: explicit any because the type of the vm is not correctly inferred, remove when fixed
        expect((wrapper.vm as any).quotaHasLimit).toBe(true);
        expect(percentText.exists()).toBe(true);
        expect(percentText.text()).toContain(NON_DEFAULT_QUOTA_USAGE.quotaPercent?.toString());
    });

    it("should not show percentage when there is no quota limit", async () => {
        const wrapper = mountQuotaUsageBarWith(UNLIMITED_USAGE);
        const percentText = wrapper.find(".quota-percent-text");
        // TODO: explicit any because the type of the vm is not correctly inferred, remove when fixed
        expect((wrapper.vm as any).quotaHasLimit).toBe(false);
        expect(percentText.exists()).toBe(false);
    });
});

describe("QuotaUsageBar.vue token mode", () => {
    it("displays formatted token counts, localized budget labels, nested headings, and custom source name without object_stores lookup", () => {
        const tokenUsage = toTokenUsage({
            source: null,
            requests: 2,
            input_tokens: 2000,
            output_tokens: 500,
            estimated: 0,
            total_tokens: 2500,
            daily_token_budget: 10000,
            remaining_tokens: 7500,
            budget_percent: 25,
        });
        const wrapper = mount(QuotaUsageBar as object, {
            props: {
                quotaUsage: tokenUsage,
                showDefaultSourceName: true,
                headingLevel: 3,
                percentUsedText: "% of daily budget used",
                progressBarLabel: "daily budget used",
                resolveSourceName: (source: string | null) => source ?? "All sources",
            },
            localVue,
        });

        expect(wrapper.get("h3.quota-storage-source .storage-source-label").text()).toBe("All sources");
        expect(wrapper.get("h4.quota-usage").text()).toContain(`${(2500).toLocaleString()} tokens`);
        expect(wrapper.get("h4.quota-usage").text()).toContain(`${(10000).toLocaleString()} tokens`);
        expect(wrapper.find(".quota-percent-text").text()).toBe("25% of daily budget used");
        expect(wrapper.get('[role="progressbar"]').attributes("aria-label")).toBe("All sources daily budget used");
    });
});
