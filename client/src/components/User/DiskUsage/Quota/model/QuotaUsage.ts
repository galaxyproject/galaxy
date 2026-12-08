import type { InferenceSourceUsage } from "@/api/inferenceUsage";
import type { components } from "@/api/schema";
import { bytesToString } from "@/utils/utils";

export type UserQuotaUsageData = components["schemas"]["UserQuotaUsage"];

/**
 * Contains information about quota usage for a particular ObjectStore.
 */
export interface QuotaUsage {
    rawSourceLabel: string | null;

    /**
     * The maximum allowed disk usage in bytes.
     */
    quotaInBytes: number | undefined | null;

    /**
     * The total amount of bytes used in this ObjectStore.
     */
    totalDiskUsageInBytes: number;

    /**
     * The percentage of used quota.
     */
    quotaPercent: number | undefined | null;

    /**
     * The maximum allowed disk usage as human readable size.
     */
    niceQuota: string;

    /**
     * The total amount of disk used in this ObjectStore as human readable size.
     */
    niceTotalDiskUsage: string;

    /**
     * Whether this ObjectStore has unlimited quota
     */
    isUnlimited: boolean;

    /**
     * Whether the usage exceeds the quota: jobs writing to this ObjectStore are held only then.
     */
    isOverQuota: boolean;
}

type QuotaFormatter = (amount: number) => string;

const formatBytes: QuotaFormatter = (amount: number) => bytesToString(amount, true, undefined);

export function formatTokens(amount: number): string {
    return `${amount.toLocaleString()} ${amount === 1 ? "token" : "tokens"}`;
}

/**
 * Converts a raw UserQuotaUsageData response to a QuotaUsage object.
 * @param data The raw UserQuotaUsageData response.
 * @returns The QuotaUsage object.
 */
export function toQuotaUsage(data: UserQuotaUsageData): QuotaUsage {
    return new QuotaUsageModel(data, formatBytes);
}

/**
 * Converts an InferenceSourceUsage entry to a QuotaUsage object counted in tokens.
 * Unlike disk quotas, a daily_token_budget of 0 means AI is blocked rather than unlimited.
 */
export function toTokenUsage(entry: InferenceSourceUsage): QuotaUsage {
    return new QuotaUsageModel(
        {
            quota_source_label: entry.model ? `${entry.model} on ${entry.source}` : entry.source,
            quota_bytes: entry.daily_token_budget,
            total_disk_usage: entry.total_tokens,
            quota_percent: entry.budget_percent,
        },
        formatTokens,
        false,
    );
}

class QuotaUsageModel implements QuotaUsage {
    private _data: UserQuotaUsageData;
    private _formatAmount: QuotaFormatter;
    private _zeroIsUnlimited: boolean;

    constructor(data: UserQuotaUsageData, formatAmount: QuotaFormatter = formatBytes, zeroIsUnlimited = true) {
        this._data = data;
        this._formatAmount = formatAmount;
        this._zeroIsUnlimited = zeroIsUnlimited;
    }

    get rawSourceLabel(): string | null {
        return this._data.quota_source_label ?? null;
    }

    get quotaInBytes(): number | undefined | null {
        return this._data.quota_bytes;
    }

    get totalDiskUsageInBytes(): number {
        return this._data.total_disk_usage;
    }

    get quotaPercent(): number | undefined | null {
        return this._data.quota_percent;
    }

    get niceQuota(): string {
        if (this.isUnlimited) {
            return "unlimited";
        }
        if (this.quotaInBytes !== undefined && this.quotaInBytes !== null) {
            return this._formatAmount(this.quotaInBytes);
        }
        return "unknown";
    }

    get niceTotalDiskUsage(): string {
        return this._formatAmount(this.totalDiskUsageInBytes);
    }

    get isUnlimited(): boolean {
        if (this._zeroIsUnlimited) {
            // As on the server, a quota of 0 bytes means no quota
            return !this.quotaInBytes;
        }
        return this.quotaInBytes === undefined || this.quotaInBytes === null;
    }

    get isOverQuota(): boolean {
        return !this.isUnlimited && this.totalDiskUsageInBytes > (this.quotaInBytes ?? 0);
    }
}
