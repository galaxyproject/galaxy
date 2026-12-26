import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { setActivePinia } from "pinia";
import { describe, expect, it, vi } from "vitest";

import type { HDASummary, UserConcreteObjectStoreModel } from "@/api";
import { useObjectStoreStore } from "@/stores/objectStoreStore";

import ContentExpirationIndicator from "./ContentExpirationIndicator.vue";

const localVue = getLocalVue();

const EXPIRING_STORE = {
    object_store_id: "expiring_store",
    name: "Expiring Store",
    object_expires_after_days: 10,
} as UserConcreteObjectStoreModel;

const DAY_MS = 24 * 60 * 60 * 1000;

/** An item created `daysAgo` days ago in the expiring store, so it expires in `10 - daysAgo` days. */
function mountIndicator(daysAgo: number) {
    const pinia = createTestingPinia({ createSpy: vi.fn });
    setActivePinia(pinia);
    useObjectStoreStore().selectableObjectStores = [EXPIRING_STORE];
    const item = {
        history_content_type: "dataset",
        object_store_id: EXPIRING_STORE.object_store_id,
        create_time: new Date(Date.now() - daysAgo * DAY_MS).toISOString().replace("Z", ""),
    } as unknown as HDASummary;
    return mount(ContentExpirationIndicator as object, { props: { item }, global: localVue, pinia });
}

describe("ContentExpirationIndicator", () => {
    it("draws only its own hourglass on a soon to expire (warning) badge", () => {
        const badge = mountIndicator(7).find(".g-badge");

        expect(badge.classes()).toContain("g-warning");
        expect(badge.findAll("svg")).toHaveLength(1);
    });

    it("draws only its own hourglass on an expired (danger) badge", () => {
        const badge = mountIndicator(11).find(".g-badge");

        expect(badge.classes()).toContain("g-danger");
        expect(badge.findAll("svg")).toHaveLength(1);
    });
});
