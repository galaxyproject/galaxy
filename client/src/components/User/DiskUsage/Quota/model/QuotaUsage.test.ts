import { describe, expect, it } from "vitest";

import { toQuotaUsage, type UserQuotaUsageData } from "./QuotaUsage";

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
    it.each([
        { name: "the default source", data: RAW_DEFAULT_QUOTA_USAGE, expectedLabel: null },
        { name: "a named source", data: RAW_LIMITED_SOURCE_QUOTA_USAGE, expectedLabel: "The source" },
    ])("has the raw label $expectedLabel for $name", ({ data, expectedLabel }) => {
        const quotaUsage = toQuotaUsage(data);
        expect(quotaUsage.rawSourceLabel).toBe(expectedLabel);
    });

    it("formats unlimited quota as 'unlimited'", () => {
        const quotaUsage = toQuotaUsage(RAW_UNLIMITED_SOURCE_QUOTA_USAGE);
        expect(quotaUsage.isUnlimited).toBe(true);
        expect(quotaUsage.niceQuota).toBe("unlimited");
    });

    it.each([
        { name: "an unlimited source", data: RAW_UNLIMITED_SOURCE_QUOTA_USAGE, expected: true },
        { name: "a limited source", data: RAW_LIMITED_SOURCE_QUOTA_USAGE, expected: false },
    ])("reports unlimited status for $name", ({ data, expected }) => {
        const quotaUsage = toQuotaUsage(data);
        expect(quotaUsage.isUnlimited).toBe(expected);
    });

    // As the server, which holds jobs only when the usage exceeds the quota and treats a quota of 0 as none
    it.each([
        { case: "at its quota", quota: 1000, usage: 1000, isOverQuota: false },
        { case: "over its quota", quota: 1000, usage: 1001, isOverQuota: true },
        { case: "with no quota", quota: undefined, usage: 1001, isOverQuota: false },
        { case: "with a quota of 0", quota: 0, usage: 1001, isOverQuota: false },
    ])("is over quota is $isOverQuota for a source $case", ({ quota, usage, isOverQuota }) => {
        const quotaUsage = toQuotaUsage({ quota_source_label: "a", quota_bytes: quota, total_disk_usage: usage });
        expect(quotaUsage.isOverQuota).toBe(isOverQuota);
    });
});
