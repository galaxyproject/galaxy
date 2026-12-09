import { createTestingPinia } from "@pinia/testing";
import { getFakeQuotaUsageData, getFakeRegisteredUser, getFakeStorage } from "@tests/test-data";
import { getLocalVue, withPlugins } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { hoverPastTooltipDelay as hover } from "@tests/vitest/tooltipTestUtils";
import { mount, type VueWrapper } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia, setActivePinia } from "pinia";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AnonymousUser, RegisteredUser } from "@/api";
import { useServerMock } from "@/api/client/__mocks__";
import type { UserQuotaUsageData } from "@/components/User/DiskUsage/Quota/model/QuotaUsage";
import { vGTooltip } from "@/directives/vGTooltip";
import { useQuotaUsageStore } from "@/stores/quotaUsageStore";
import { useUserStore } from "@/stores/userStore";

import QuotaMeter from "./QuotaMeter.vue";

vi.mock("@/api/schema");

// The real tooltip directive, which the test setup replaces with a no-op
const baseLocalVue = getLocalVue();
const localVue = { ...baseLocalVue, directives: { ...baseLocalVue.directives, "g-tooltip": vGTooltip } };
const { server, http } = useServerMock();

const OTHER_SOURCES_HINT = "[data-description='other storage over quota']";
const SOURCE_USAGE = "[data-description='quota source usage']";
const SOURCE_NAME = "[data-description='quota source name']";
const SOURCE_OVER_QUOTA = "[data-description='quota source over quota']";
const DASHBOARD_BUTTON = "[data-description='storage dashboard button']";
const METER_LINK = "[data-description='storage dashboard link']";
const ANONYMOUS_OVER_QUOTA = "[data-description='anonymous over quota']";
const LOG_IN_BUTTON = "[data-description='log in button']";

// Meters attach to the document body, where a leftover one's link would take the popover's target id
const mountedWrappers: VueWrapper[] = [];

function mountQuotaMeter(options: Parameters<typeof mount>[1]) {
    const wrapper = mount(QuotaMeter as object, { ...options, attachTo: document.body });
    mountedWrappers.push(wrapper);
    return wrapper;
}

afterEach(() => {
    mountedWrappers.splice(0).forEach((wrapper) => wrapper.unmount());
});

/** Hovers the meter and returns the text of the tooltip it shows, if any. */
async function hoverForTooltip(wrapper: VueWrapper) {
    await hover(wrapper);
    return document.body.querySelector(".g-tooltip-d")?.textContent ?? null;
}

async function createQuotaMeterWrapper(config: any, user: RegisteredUser) {
    setupMockConfig(config);
    const pinia = createTestingPinia({ createSpy: vi.fn });
    const userStore = useUserStore();
    userStore.currentUser = user;
    const wrapper = mountQuotaMeter({ global: localVue, pinia });
    await flushPromises();
    return wrapper;
}

const FAKE_USER = getFakeRegisteredUser({ quota: "100 MB", total_disk_usage: 5120, quota_percent: 50 });

describe("QuotaMeter.vue", () => {
    it("shows a percentage usage", async () => {
        const config = { enable_quotas: true };
        const wrapper = await createQuotaMeterWrapper(config, FAKE_USER);
        expect(wrapper.find(".quota-progress > span").text()).toBe("Using 50% of 100 MB");
    });

    it("announces the percentage as the bar value when there is a quota", async () => {
        const wrapper = await createQuotaMeterWrapper({ enable_quotas: true }, FAKE_USER);
        const bar = wrapper.find('.quota-progress [role="progressbar"]');
        expect(bar.attributes("aria-valuenow")).toBe("50");
        expect(bar.attributes("aria-valuetext")).toBeUndefined();
    });

    it("changes appearance depending on usage", async () => {
        const config = { enable_quotas: true };
        {
            const user = { ...FAKE_USER, quota_percent: 30 };
            const wrapper = await createQuotaMeterWrapper(config, user);
            expect(wrapper.find('.quota-progress [role="progressbar"]').classes()).toContain("g-success");
        }
        {
            const user = { ...FAKE_USER, quota_percent: 80 };
            const wrapper = await createQuotaMeterWrapper(config, user);
            expect(wrapper.find('.quota-progress [role="progressbar"]').classes()).toContain("g-warning");
        }
        {
            const user = { ...FAKE_USER, quota_percent: 95 };
            const wrapper = await createQuotaMeterWrapper(config, user);
            expect(wrapper.find('.quota-progress [role="progressbar"]').classes()).toContain("g-danger");
        }
    });

    it("marks the usage text as danger from 95% usage only", async () => {
        const config = { enable_quotas: true };
        const textAt = async (quota_percent: number) =>
            (await createQuotaMeterWrapper(config, { ...FAKE_USER, quota_percent })).find(".quota-progress > span");

        expect((await textAt(94)).classes()).not.toContain("quota-text-danger");
        expect((await textAt(95)).classes()).toContain("quota-text-danger");
        expect((await textAt(100)).classes()).toContain("quota-text-danger");
    });

    it("shows a tooltip on hover", async () => {
        const wrapper = await createQuotaMeterWrapper({ enable_quotas: true }, FAKE_USER);
        const tooltip = await hoverForTooltip(wrapper);

        expect(tooltip).toBe("Storage and Usage Details");
    });

    it("shows total usage when there is no quota", async () => {
        {
            const user = { ...FAKE_USER, total_disk_usage: 7000 };
            const config = { enable_quotas: false };
            const wrapper = await createQuotaMeterWrapper(config, user);
            expect(wrapper.find("span").text()).toBe("Using 7 KB");
            expect(wrapper.find('[role="progressbar"]').attributes("aria-valuetext")).toBe("No quota, using 7 KB");
        }
        {
            const user = { ...FAKE_USER, total_disk_usage: 21000, quota: "unlimited" };
            const config = { enable_quotas: true };
            const wrapper = await createQuotaMeterWrapper(config, user);
            expect(wrapper.find("span").text()).toBe("Using 21 KB");
            expect(wrapper.find('[role="progressbar"]').attributes("aria-valuetext")).toBe("No quota, using 21 KB");
        }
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

        let wrapper: VueWrapper;
        let storageRequests: number;

        /** Mounts the meter with the usages and config as the server reports them. */
        async function mountWithUsages(usages: UserQuotaUsageData[], config: object) {
            storageRequests = 0;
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
            useUserStore().currentUser = FAKE_USER;
            wrapper = mountQuotaMeter({ global: withPlugins(localVue, pinia) });
            // As in the app, the usage per source arrives after the meter is shown
            await useQuotaUsageStore().loadQuotaUsages();
            await flushPromises();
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
            await mountWithUsages(usages, {
                enable_quotas: enableQuotas,
                quota_source_labels: Object.keys(usageBySource),
            });
        }

        it("names the sources whose quota the user exceeded", async () => {
            await mountWithSourceUsages({ secure: 1001, archive: 400 });

            expect(wrapper.find(OTHER_SOURCES_HINT).text()).toBe("Over quota on these storages: Secure Storage");
        });

        /** The rows of the open popover, as the user reads them. */
        function popoverRows() {
            return Array.from(document.body.querySelectorAll(SOURCE_USAGE), (row) => ({
                name: row.querySelector(SOURCE_NAME)?.textContent,
                text: row.textContent,
                hold: row.querySelector(SOURCE_OVER_QUOTA)?.textContent?.trim(),
            }));
        }

        it("lists every source in a popover by its storages' names, marking those over quota", async () => {
            await mountWithSourceUsages({ scratch: 1001, archive: 400, secure: 1500 });
            await hover(wrapper.find(METER_LINK));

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
            await mountWithUsages(
                [
                    getFakeQuotaUsageData(null, 400, SOURCE_QUOTA),
                    getFakeQuotaUsageData("scratch", 1024, 2048),
                    { quota_source_label: "archive", total_disk_usage: 1024 },
                ],
                { enable_quotas: true, quota_source_labels: ["scratch", "archive"] },
            );
            await hover(wrapper.find(METER_LINK));

            const rows = popoverRows();
            expect(rows[1]?.text).toContain("1 KB of 2 KB");
            expect(rows[2]?.text).toContain("1 KB (unlimited)");
        });

        it("replaces the tooltip with the popover, which links to the storage dashboard", async () => {
            await mountWithSourceUsages({ scratch: 400, archive: 400 });

            expect(await hoverForTooltip(wrapper)).toBeNull();
            expect(document.body.querySelector(DASHBOARD_BUTTON)?.getAttribute("href")).toBe("/storage");
        });

        it("loads the storages to name the sources only once the popover opens", async () => {
            await mountWithSourceUsages({ scratch: 400, archive: 400 });
            expect(storageRequests).toBe(0);

            await hover(wrapper.find(METER_LINK));

            expect(storageRequests).toBe(1);
        });

        it("keeps the tooltip and lists no sources when quotas are off, though other pages load their usage", async () => {
            await mountWithSourceUsages({ scratch: 400, archive: 400 }, { enableQuotas: false });
            await hover(wrapper.find(METER_LINK));

            expect(document.body.querySelector(SOURCE_USAGE)).toBeNull();
            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("keeps the tooltip when the only other source configured has no usage listed", async () => {
            await mountWithUsages([getFakeQuotaUsageData(null, 400)], {
                enable_quotas: true,
                quota_source_labels: ["scratch"],
            });

            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("keeps the tooltip when the usage lists a source that is no longer configured", async () => {
            await mountWithUsages([getFakeQuotaUsageData(null, 400), getFakeQuotaUsageData("retired", 400)], {
                enable_quotas: true,
                quota_source_labels: [],
            });

            expect(await hoverForTooltip(wrapper)).toBe("Storage and Usage Details");
        });

        it("shows no hint when only the default source exceeds its quota", async () => {
            await mountWithSourceUsages({ scratch: 400 }, { defaultUsage: SOURCE_QUOTA + 1 });

            expect(wrapper.find(OTHER_SOURCES_HINT).exists()).toBe(false);
        });

        it("shows no hint while no source exceeds its quota", async () => {
            await mountWithSourceUsages({ scratch: SOURCE_QUOTA, archive: 400 });

            expect(wrapper.find(OTHER_SOURCES_HINT).exists()).toBe(false);
        });
    });

    describe("for anonymous users on a server with other storage sources", () => {
        /** Mounts the meter for an anonymous user, who gets no usage per source from the server. */
        async function mountAnonymous(quotaPercent: number, quotaSourceLabels = ["scratch"]) {
            setupMockConfig({ enable_quotas: true, quota_source_labels: quotaSourceLabels });
            const pinia = createPinia();
            setActivePinia(pinia);
            const user: AnonymousUser = {
                isAnonymous: true,
                total_disk_usage: 2048,
                nice_total_disk_usage: "2 KB",
                quota_percent: quotaPercent,
            };
            useUserStore().currentUser = user;
            const wrapper = mountQuotaMeter({ global: withPlugins(localVue, pinia) });
            await flushPromises();
            await hover(wrapper.find(METER_LINK));
            return wrapper;
        }

        it("offers to log in to see the usage of each storage, in place of the tooltip", async () => {
            const wrapper = await mountAnonymous(40);

            expect(document.body.querySelector(LOG_IN_BUTTON)?.getAttribute("href")).toBe("/login/start");
            expect(document.body.querySelector(DASHBOARD_BUTTON)).toBeNull();
            expect(await hoverForTooltip(wrapper)).toBeNull();
        });

        it("keeps the login tooltip on a server without other sources", async () => {
            const wrapper = await mountAnonymous(40, []);

            expect(await hoverForTooltip(wrapper)).toBe("Login to Access Storage Details");
            expect(document.body.querySelector(LOG_IN_BUTTON)).toBeNull();
        });

        it("says when the default storage is over quota", async () => {
            await mountAnonymous(100);

            expect(document.body.querySelector(ANONYMOUS_OVER_QUOTA)?.textContent?.trim()).toBe(
                "Over quota on the default storage: jobs writing there are on hold",
            );
        });

        it("says nothing about the quota while under it", async () => {
            await mountAnonymous(99);

            expect(document.body.querySelector(ANONYMOUS_OVER_QUOTA)).toBeNull();
        });
    });
});
