import { describe, expect, it, vi } from "vitest";

import { getRouter } from "./router";

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({ user: {} }),
}));

describe("router", () => {
    const router = getRouter({ config: {}, user: {} });

    it.each(["/no/such/page", "/datasetz"])("resolves unknown path %s to PageNotFound", (path) => {
        expect(router.resolve(path).name).toBe("PageNotFound");
    });

    it.each([
        [
            "/dataset/details?dataset_id=f9cad7b01a4721351e55571568079ab4",
            "/datasets/f9cad7b01a4721351e55571568079ab4/details",
            "DatasetDetails",
        ],
        ["/dataset/details?dataset_id=a&dataset_id=b&displayOnly=true", "/datasets/a/details", "DatasetDetails"],
        ["/dataset/details?dataset_id=x%3Fy%23z", "/datasets/x%3Fy%23z/details", "DatasetDetails"],
        ["/dataset/details", "/dataset/details", "PageNotFound"],
    ])("redirects legacy link %s to %s", async (link, target, name) => {
        await router.push(link);
        expect(router.currentRoute.value.fullPath).toBe(target);
        expect(router.currentRoute.value.name).toBe(name);
    });

    it.each([
        ["/datasets/f9cad7b01a4721351e55571568079ab4/details", "DatasetDetails"],
        ["/datasets/f9cad7b01a4721351e55571568079ab4", "DatasetDetails"],
        ["/client-error/", "error"],
        ["/downloads", "RecentDownloads"],
    ])("keeps known path %s on route %s", (path, name) => {
        expect(router.resolve(path).name).toBe(name);
    });
});
