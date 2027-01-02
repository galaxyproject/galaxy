import { createMemoryHistory, createRouter, type RouteRecordRaw } from "vue-router";

/**
 * Create a test router for Vue 3, with a catch-all route after `routes` so links
 * and navigation to paths the test doesn't define still resolve. Memory history
 * keeps it independent of window.location, which some tests point elsewhere.
 * Pass it as mount's `router` option, or in `global.plugins`. Storybook's preview
 * uses it too, so nothing here may depend on vitest.
 */
export function createTestRouter(routes: RouteRecordRaw[] = []) {
    const defaultRoutes = [{ path: "/:pathMatch(.*)*", name: "not-found", component: { template: "<div></div>" } }];
    return createRouter({
        history: createMemoryHistory(),
        routes: [...routes, ...defaultRoutes],
    });
}
