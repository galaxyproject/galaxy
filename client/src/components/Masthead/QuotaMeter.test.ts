import { createTestingPinia } from "@pinia/testing";
import { getFakeAnonymousUser, getFakeQuotaUsageData, getFakeRegisteredUser, getFakeStorage } from "@tests/test-data";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { hoverPastTooltipDelay as hover } from "@tests/vitest/tooltipTestUtils";
import { enableAutoUnmount, mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, type Pinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RegisteredUser } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { UserQuotaUsageData } from "@/components/User/DiskUsage/Quota/model/QuotaUsage";
import { vGTooltip } from "@/directives/vGTooltip";
import { useQuotaUsageStore } from "@/stores/quotaUsageStore";
import { useUserStore } from "@/stores/userStore";

import QuotaMeter from "./QuotaMeter.vue";

// The real tooltip directive, which the test setup replaces with a no-op
const baseLocalVue = getLocalVue();
const localVue = { ...baseLocalVue, directives: { ...baseLocalVue.directives, "g-tooltip": vGTooltip } };
const { server, http } = useServerMock();

const SELECTORS = {
    USAGE: ".quota-progress > span",
    PROGRESS_BAR: '.quota-progress [role="progressbar"]',
    METER_LINK: "[data-description='storage dashboard link']",
    OTHER_SOURCES_HINT: "[data-description='other storage over quota']",
    SOURCE_USAGE: "[data-description='quota source usage']",
    SOURCE_NAME: "[data-description='quota source name']",
    SOURCE_OVER_QUOTA: "[data-description='quota source over quota']",
    DASHBOARD_BUTTON: "[data-description='storage dashboard button']",
    ANONYMOUS_OVER_QUOTA: "[data-description='anonymous over quota']",
    LOG_IN_BUTTON: "[data-description='log in button']",
};

// Meters attach to the document body, where a leftover one's link would take the popover's target id
enableAutoUnmount(afterEach);

/** Hovers the meter and returns the text of the tooltip it shows, if any. */
async function hoverForTooltip(wrapper: VueWrapper) {
    await hover(wrapper);
    return document.body.querySelector(".g-tooltip-d")?.textContent ?? null;
}

function quotaUser(overrides: Partial<RegisteredUser> = {}) {
    return getFakeRegisteredUser({ quota: "100 MB", total_disk_usage: 5120, quota_percent: 50, ...overrides });
}

async function mountAttached(pinia: Pinia) {
    const wrapper = mount(QuotaMeter as object, { global: withPlugins(localVue, pinia), attachTo: document.body });
    await flushPromises();
    return wrapper;
}

async function mountQuotaMeter({ enableQuotas, user }: { enableQuotas: boolean; user: RegisteredUser | null }) {
    setupMockConfig({ enable_quotas: enableQuotas });
    return mountAttached(createTestingPinia({ createSpy: vi.fn, initialState: { userStore: { currentUser: user } } }));
}

describe("QuotaMeter.vue", () => {
    it("shows the percentage of the quota in use", async () => {
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user: quotaUser() });

        expect(wrapper.find(SELECTORS.USAGE).text()).toBe("Using 50% of 100 MB");
    });

    it("announces the percentage as the bar value when there is a quota", async () => {
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user: quotaUser() });

        const bar = wrapper.find(SELECTORS.PROGRESS_BAR);
        expect(bar.attributes("aria-valuenow")).toBe("50");
        expect(bar.attributes("aria-valuetext")).toBeUndefined();
    });

    it.each([
        { quotaPercent: 30, variant: "g-success" },
        { quotaPercent: 80, variant: "g-warning" },
        { quotaPercent: 95, variant: "g-danger" },
    ])("colors the bar $variant at $quotaPercent% of the quota", async ({ quotaPercent, variant }) => {
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user: quotaUser({ quota_percent: quotaPercent }) });

        expect(wrapper.find(SELECTORS.PROGRESS_BAR).classes()).toContain(variant);
    });

    it.each([
        { marks: "doesn't mark", quotaPercent: 94, isDanger: false },
        { marks: "marks", quotaPercent: 95, isDanger: true },
        { marks: "marks", quotaPercent: 100, isDanger: true },
    ])("$marks the usage text as danger at $quotaPercent% of the quota", async ({ quotaPercent, isDanger }) => {
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user: quotaUser({ quota_percent: quotaPercent }) });

        expect(wrapper.find(SELECTORS.USAGE).classes("quota-text-danger")).toBe(isDanger);
    });

    it("shows a storage details tooltip on hover for a registered user", async () => {
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user: quotaUser() });

        expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
    });

    it("shows total usage when quotas are disabled", async () => {
        const wrapper = await mountQuotaMeter({ enableQuotas: false, user: quotaUser({ total_disk_usage: 7000 }) });

        expect(wrapper.find(SELECTORS.USAGE).text()).toBe("Using 7 KB");
        expect(wrapper.find(SELECTORS.PROGRESS_BAR).attributes("aria-valuetext")).toBe("No quota, using 7 KB");
    });

    it("shows total usage for an unlimited quota", async () => {
        const user = quotaUser({ total_disk_usage: 21000, quota: "unlimited" });
        const wrapper = await mountQuotaMeter({ enableQuotas: true, user });

        expect(wrapper.find(SELECTORS.USAGE).text()).toBe("Using 21 KB");
        expect(wrapper.find(SELECTORS.PROGRESS_BAR).attributes("aria-valuetext")).toBe("No quota, using 21 KB");
    });

    it("shows no usage before the user has loaded", async () => {
        const wrapper = await mountQuotaMeter({ enableQuotas: false, user: null });

        expect(wrapper.find(SELECTORS.USAGE).text()).toBe("Using 0 b");
        expect(wrapper.find(SELECTORS.PROGRESS_BAR).attributes("aria-valuenow")).toBe("0");
    });

    describe("with other storage sources", () => {
        const SOURCE_QUOTA = 1000;

        /**
         * The storages each quota source belongs to: two share ``scratch``, none uses ``archive``, and one with its
         * quota disabled doesn't count toward ``secure``.
         */
        const STORAGES = [
            getFakeStorage("default", "Default Storage"),
            getFakeStorage("scratch", "Scratch Storage", { source: "scratch" }),
            getFakeStorage("fast_scratch", "Fast Scratch", { source: "scratch" }),
            getFakeStorage("secure", "Secure Storage", { source: "secure" }),
            getFakeStorage("unmetered", "Unmetered Storage", { source: "secure", enabled: false }),
        ];

        /**
         * Mounts the meter with the usages and config as the server reports them; also returns how many times the
         * storages were requested.
         */
        async function mountWithUsages(usages: UserQuotaUsageData[], config: object) {
            let storageRequests = 0;
            server.use(
                http.get("/api/users/{user_id}/usage", ({ response }) => response(200).json(usages)),
                http.get("/api/object_stores", ({ response }) => {
                    storageRequests++;
                    return response(200).json(STORAGES);
                }),
            );
            setupMockConfig(config);
            const pinia = createPinia();
            setActivePinia(pinia);
            useUserStore().currentUser = quotaUser();
            const wrapper = await mountAttached(pinia);
            // As in the app, the usage per source arrives after the meter is shown
            await useQuotaUsageStore().loadQuotaUsages();
            await flushPromises();
            return { wrapper, storageRequestCount: () => storageRequests };
        }

        /** Mounts the meter with storage sources that each have a quota of ``SOURCE_QUOTA`` bytes. */
        async function mountWithSourceUsages(
            usageBySource: Record<string, number>,
            { enableQuotas = true, defaultUsage = 400 } = {},
        ) {
            const usages = [
                getFakeQuotaUsageData(null, defaultUsage, SOURCE_QUOTA),
                ...Object.entries(usageBySource).map(([label, usage]) =>
                    getFakeQuotaUsageData(label, usage, SOURCE_QUOTA),
                ),
            ];
            return mountWithUsages(usages, {
                enable_quotas: enableQuotas,
                quota_source_labels: Object.keys(usageBySource),
            });
        }

        /** The rows of the open popover, as the user reads them. */
        function popoverRows() {
            return Array.from(document.body.querySelectorAll(SELECTORS.SOURCE_USAGE), (row) => ({
                name: row.querySelector(SELECTORS.SOURCE_NAME)?.textContent,
                text: row.textContent,
                hold: row.querySelector(SELECTORS.SOURCE_OVER_QUOTA)?.textContent?.trim(),
            }));
        }

        it("names the sources whose quota the user exceeded", async () => {
            const { wrapper } = await mountWithSourceUsages({ secure: 1001, archive: 400 });

            expect(wrapper.find(SELECTORS.OTHER_SOURCES_HINT).text()).toBe(
                "Over quota on these storages: Secure Storage",
            );
        });

        it("lists every source in a popover by its storages' names, marking those over quota", async () => {
            const { wrapper } = await mountWithSourceUsages({ scratch: 1001, archive: 400, secure: 1500 });
            await hover(wrapper.find(SELECTORS.METER_LINK));

            const rows = popoverRows();
            const HOLD = "Over quota: jobs writing here are on hold";
            expect(rows.map(({ name, hold }) => [name, hold])).toEqual([
                ["Default storage", undefined],
                ["Scratch Storage / Fast Scratch", HOLD],
                ["archive", undefined],
                ["Secure Storage", HOLD],
            ]);
        });

        it("shows each source's usage in the popover", async () => {
            const { wrapper } = await mountWithUsages(
                [
                    getFakeQuotaUsageData(null, 400, SOURCE_QUOTA),
                    getFakeQuotaUsageData("scratch", 1024, 2048),
                    { quota_source_label: "archive", total_disk_usage: 1024 },
                ],
                { enable_quotas: true, quota_source_labels: ["scratch", "archive"] },
            );
            await hover(wrapper.find(SELECTORS.METER_LINK));

            const rows = popoverRows();
            expect(rows[1]?.text).toContain("1 KB of 2 KB");
            expect(rows[2]?.text).toContain("1 KB (unlimited)");
        });

        it("replaces the tooltip with the popover, which links to the storage dashboard", async () => {
            const { wrapper } = await mountWithSourceUsages({ scratch: 400, archive: 400 });

            expect(await hoverForTooltip(wrapper)).toBeNull();
            expect(document.body.querySelector(SELECTORS.DASHBOARD_BUTTON)?.getAttribute("href")).toBe("/storage");
        });

        it("loads the storages to name the sources only once the popover opens", async () => {
            const { wrapper, storageRequestCount } = await mountWithSourceUsages({ scratch: 400, archive: 400 });
            expect(storageRequestCount()).toBe(0);

            await hover(wrapper.find(SELECTORS.METER_LINK));

            expect(storageRequestCount()).toBe(1);
        });

        it("keeps the tooltip and lists no sources when quotas are off, though other pages load their usage", async () => {
            const { wrapper } = await mountWithSourceUsages({ scratch: 400, archive: 400 }, { enableQuotas: false });
            await hover(wrapper.find(SELECTORS.METER_LINK));

            expect(document.body.querySelector(SELECTORS.SOURCE_USAGE)).toBeNull();
            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("keeps the tooltip when the only other source configured has no usage listed", async () => {
            const { wrapper } = await mountWithUsages([getFakeQuotaUsageData(null, 400)], {
                enable_quotas: true,
                quota_source_labels: ["scratch"],
            });

            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("keeps the tooltip when the usage lists a source that is no longer configured", async () => {
            const { wrapper } = await mountWithUsages(
                [getFakeQuotaUsageData(null, 400), getFakeQuotaUsageData("retired", 400)],
                {
                    enable_quotas: true,
                    quota_source_labels: [],
                },
            );

            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("shows no hint when only the default source exceeds its quota", async () => {
            const { wrapper } = await mountWithSourceUsages({ scratch: 400 }, { defaultUsage: SOURCE_QUOTA + 1 });

            expect(wrapper.find(SELECTORS.OTHER_SOURCES_HINT).exists()).toBe(false);
        });

        it("shows no hint while no source exceeds its quota", async () => {
            const { wrapper } = await mountWithSourceUsages({ scratch: SOURCE_QUOTA, archive: 400 });

            expect(wrapper.find(SELECTORS.OTHER_SOURCES_HINT).exists()).toBe(false);
        });
    });

    describe("for anonymous users on a server with other storage sources", () => {
        /** Mounts the meter for an anonymous user, who gets no usage per source from the server. */
        async function mountAnonymous(quotaPercent: number, quotaSourceLabels = ["scratch"]) {
            setupMockConfig({ enable_quotas: true, quota_source_labels: quotaSourceLabels });
            const pinia = createPinia();
            setActivePinia(pinia);
            useUserStore().currentUser = getFakeAnonymousUser({
                total_disk_usage: 2048,
                nice_total_disk_usage: "2 KB",
                quota_percent: quotaPercent,
            });
            const wrapper = await mountAttached(pinia);
            await hover(wrapper.find(SELECTORS.METER_LINK));
            return wrapper;
        }

        it("offers to log in to see the usage of each storage, in place of the tooltip", async () => {
            const wrapper = await mountAnonymous(40);

            expect(document.body.querySelector(SELECTORS.LOG_IN_BUTTON)?.getAttribute("href")).toBe("/login/start");
            expect(document.body.querySelector(SELECTORS.DASHBOARD_BUTTON)).toBeNull();
            expect(await hoverForTooltip(wrapper)).toBeNull();
        });

        it("keeps the login tooltip on a server without other sources", async () => {
            const wrapper = await mountAnonymous(40, []);

            expect(await hoverForTooltip(wrapper)).toBe("Login to Access Storage Details");
            expect(document.body.querySelector(SELECTORS.LOG_IN_BUTTON)).toBeNull();
        });

        it("says when the default storage is over quota", async () => {
            await mountAnonymous(100);

            expect(document.body.querySelector(SELECTORS.ANONYMOUS_OVER_QUOTA)?.textContent?.trim()).toBe(
                "Over quota on the default storage: jobs writing there are on hold",
            );
        });

        it("says nothing about the quota while under it", async () => {
            await mountAnonymous(99);

            expect(document.body.querySelector(SELECTORS.ANONYMOUS_OVER_QUOTA)).toBeNull();
        });
    });
});
