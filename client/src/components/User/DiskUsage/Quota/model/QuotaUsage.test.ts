import { describe, expect, test } from "vitest";

import { formatTokens, toQuotaUsage, toTokenUsage, type UserQuotaUsageData } from "./QuotaUsage";

const RAW_DEFAULT_QUOTA_USAGE: UserQuotaUsageData = {
    quota_source_label: undefined,
    quota_bytes: 68468436,
    total_disk_usage: 4546654,
    quota_percent: 20,
};

const RAW_LIMITED_SOURCE_QUOTA_USAGE: UserQuotaUsageData = {
    quota_source_label: "The source",
    quota_bytes: 68468436,
    total_disk_usage: 4546654,
    quota_percent: 20,
};

const RAW_UNLIMITED_SOURCE_QUOTA_USAGE: UserQuotaUsageData = {
    quota_source_label: "The unlimited source",
    quota_bytes: undefined,
    total_disk_usage: 4546654,
    quota_percent: undefined,
};

describe("QuotaUsage", () => {
    const defaultQuotaUsage = toQuotaUsage(RAW_DEFAULT_QUOTA_USAGE);
    const limitedQuotaUsage = toQuotaUsage(RAW_LIMITED_SOURCE_QUOTA_USAGE);
    const unlimitedQuotaUsage = toQuotaUsage(RAW_UNLIMITED_SOURCE_QUOTA_USAGE);

    test("raw source label should be null for the default source", () => {
        expect(defaultQuotaUsage.rawSourceLabel).toBeNull();
        expect(limitedQuotaUsage.rawSourceLabel).toBe(RAW_LIMITED_SOURCE_QUOTA_USAGE.quota_source_label);
    });

    test("nice quota should be 'unlimited' when the source is unlimited", () => {
        expect(unlimitedQuotaUsage.isUnlimited).toBe(true);
        expect(unlimitedQuotaUsage.niceQuota).toBe("unlimited");
    });

    test("is unlimited should indicate the correct status", () => {
        expect(unlimitedQuotaUsage.isUnlimited).toBe(true);
        expect(limitedQuotaUsage.isUnlimited).toBe(false);
    });

    // As the server, which holds jobs only when the usage exceeds the quota and treats a quota of 0 as none
    test.each([
        { case: "at its quota", quota: 1000, usage: 1000, isOverQuota: false },
        { case: "over its quota", quota: 1000, usage: 1001, isOverQuota: true },
        { case: "with no quota", quota: undefined, usage: 1001, isOverQuota: false },
        { case: "with a quota of 0", quota: 0, usage: 1001, isOverQuota: false },
    ])("is over quota is $isOverQuota for a source $case", ({ quota, usage, isOverQuota }) => {
        const quotaUsage = toQuotaUsage({ quota_source_label: "a", quota_bytes: quota, total_disk_usage: usage });
        expect(quotaUsage.isOverQuota).toBe(isOverQuota);
    });

    test("formats bytes by default", () => {
        const usage = toQuotaUsage({ quota_source_label: null, quota_bytes: 0, total_disk_usage: 1000000 });
        expect(usage.niceTotalDiskUsage).toBe("1 MB");
        expect(usage.niceQuota).toBe("unlimited");

        const zeroUsage = toQuotaUsage({ quota_source_label: null, quota_bytes: 1000000, total_disk_usage: 0 });
        expect(zeroUsage.niceTotalDiskUsage).toBe("0 b");
        expect(zeroUsage.niceQuota).toBe("1 MB");
    });

    test("formatTokens formats singular, zero, and plural token counts", () => {
        expect(formatTokens(0)).toBe("0 tokens");
        expect(formatTokens(1)).toBe("1 token");
        expect(formatTokens(12500)).toBe(`${(12500).toLocaleString()} tokens`);
    });

    test("toTokenUsage maps InferenceSourceUsage and treats a 0 budget as blocked rather than unlimited", () => {
        const limited = toTokenUsage({
            source: "openai",
            requests: 4,
            input_tokens: 10000,
            output_tokens: 2500,
            estimated: 0,
            total_tokens: 12500,
            daily_token_budget: 50000,
            remaining_tokens: 37500,
            budget_percent: 25,
        });
        expect(limited.rawSourceLabel).toBe("openai");
        expect(limited.niceTotalDiskUsage).toBe(`${(12500).toLocaleString()} tokens`);
        expect(limited.niceQuota).toBe(`${(50000).toLocaleString()} tokens`);
        expect(limited.quotaPercent).toBe(25);
        expect(limited.isUnlimited).toBe(false);

        const unlimited = toTokenUsage({
            source: "openai",
            requests: 1,
            input_tokens: 1,
            output_tokens: 0,
            estimated: 0,
            total_tokens: 1,
            daily_token_budget: null,
            remaining_tokens: null,
            budget_percent: null,
        });
        expect(unlimited.niceTotalDiskUsage).toBe("1 token");
        expect(unlimited.niceQuota).toBe("unlimited");
        expect(unlimited.isUnlimited).toBe(true);

        const blocked = toTokenUsage({
            source: null,
            requests: 0,
            input_tokens: 0,
            output_tokens: 0,
            estimated: 0,
            total_tokens: 0,
            daily_token_budget: 0,
            remaining_tokens: 0,
            budget_percent: 100,
        });
        expect(blocked.rawSourceLabel).toBeNull();
        expect(blocked.niceTotalDiskUsage).toBe("0 tokens");
        expect(blocked.niceQuota).toBe("0 tokens");
        expect(blocked.quotaPercent).toBe(100);
        expect(blocked.isUnlimited).toBe(false);
        expect(blocked.isOverQuota).toBe(false);
    });

    test("toTokenUsage names a model row by its model and source", () => {
        const modelUsage = toTokenUsage({
            source: "freiburg",
            model: "mistral/large",
            requests: 1,
            input_tokens: 90,
            output_tokens: 10,
            estimated: 0,
            total_tokens: 100,
            daily_token_budget: 1000,
            remaining_tokens: 900,
            budget_percent: 10,
        });
        expect(modelUsage.rawSourceLabel).toBe("mistral/large on freiburg");
        expect(modelUsage.niceQuota).toBe(`${(1000).toLocaleString()} tokens`);
    });
});
