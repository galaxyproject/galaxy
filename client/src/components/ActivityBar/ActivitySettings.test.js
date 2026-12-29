import { createTestingPinia } from "@pinia/testing";
import { getLocalVue } from "@tests/vitest/helpers";
import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { nextTick, ref } from "vue";

import { useServerMock } from "@/api/client/__mocks__";
import { defaultActivities } from "@/stores/activitySetup";
import { useActivityStore } from "@/stores/activityStore";
import { useUnprivilegedToolStore } from "@/stores/unprivilegedToolStore";

import mountTarget from "./ActivitySettings.vue";

const mockConfig = ref({});

vi.mock("@/composables/config", () => ({
    useConfig: vi.fn(() => ({
        config: mockConfig,
        isConfigLoaded: true,
    })),
}));

const { server, http } = useServerMock();
const activityItemSelector = ".activity-settings-item";

function testActivity(id, newOptions = {}) {
    const defaultOptions = {
        id: `activity-test-${id}`,
        description: "activity-test-description",
        icon: "activity-test-icon",
        mutable: true,
        optional: true,
        title: "activity-test-title",
        to: null,
        tooltip: "activity-test-tooltip",
        visible: true,
    };
    return { ...defaultOptions, ...newOptions };
}

function activityTitle(id) {
    return defaultActivities.find((activity) => activity.id === id).title;
}

async function testSearch(wrapper, query, result) {
    await wrapper.setProps({ query });
    const filtered = wrapper.findAll(activityItemSelector);
    expect(filtered.length).toBe(result);
}

describe("ActivitySettings", () => {
    let activityStore;
    let wrapper;

    beforeEach(async () => {
        mockConfig.value = { interactivetools_enable: true, llm_api_configured: true };
        const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
        // Mock the response of the API call
        server.use(
            http.get("/api/unprivileged_tools", ({ params, query, response }) => {
                return response("4XX").json({ err_code: 400, err_msg: "permission problem" }, { status: 403 });
            }),
        );
        activityStore = useActivityStore("test-activity-bar");
        wrapper = mount(mountTarget, {
            global: {
                ...getLocalVue(),
                stubs: {
                    FontAwesomeIcon: { template: "<div></div>" },
                },
            },
            pinia,
            props: {
                query: "",
                activityBarId: "test-activity-bar",
            },
        });
        await activityStore.sync();
    });

    it("availability of built-in activities", async () => {
        const items = wrapper.findAll(activityItemSelector);
        const nOptional = defaultActivities.filter((x) => x.optional).length - 1; // 403 for unprivileged_tools excludes user-defined-tools activity
        expect(items.length).toBe(nOptional);
    });

    it("visible and optional activity", async () => {
        activityStore.setAll([testActivity("1")]);
        await nextTick();
        const items = wrapper.findAll(activityItemSelector);
        expect(items.length).toBe(1);
        const checkbox = items.at(0).find("[data-title='Hide in Activity Bar']");
        expect(checkbox.exists()).toBeTruthy();
        const icon = wrapper.find("[icon='activity-test-icon']");
        expect(icon.exists()).toBeTruthy();
        expect(activityStore.getAll()[0].visible).toBeTruthy();
        checkbox.trigger("click");
        await wrapper.vm.$nextTick();
        expect(activityStore.getAll()[0].visible).toBeFalsy();
    });

    it("non-visible but optional activity", async () => {
        activityStore.setAll([
            testActivity("1", {
                optional: true,
                visible: false,
            }),
        ]);
        await wrapper.vm.$nextTick();
        const items = wrapper.findAll(activityItemSelector);
        expect(items.length).toBe(1);
        const checkbox = items.at(0).find("[data-title='Show in Activity Bar']");
        expect(checkbox.exists()).toBeTruthy();
        expect(activityStore.getAll()[0].visible).toBeFalsy();
        checkbox.trigger("click");
        await wrapper.vm.$nextTick();
        const visibleCheckbox = items.at(0).find("[data-title='Hide in Activity Bar']");
        expect(visibleCheckbox.exists()).toBeTruthy();
        expect(activityStore.getAll()[0].visible).toBeTruthy();
    });

    it("removable", async () => {
        activityStore.setAll([testActivity("1")]);
        await wrapper.vm.$nextTick();
        const items = wrapper.findAll(activityItemSelector);
        expect(items.length).toBe(1);
        const trash = items.at(0).find("[data-description='delete activity']");
        expect(trash.exists()).toBeTruthy();
        expect(activityStore.getAll().length).toBe(1);
        trash.trigger("click");
        await wrapper.vm.$nextTick();
        expect(activityStore.getAll().length).toBe(0);
    });

    it("keeps the actions beside the button that opens the activity", async () => {
        activityStore.setAll([testActivity("1", { click: true })]);
        await nextTick();
        const item = wrapper.get(activityItemSelector);
        expect(item.findAll("button button")).toHaveLength(0);

        await item.get("[data-title='Hide in Activity Bar']").trigger("click");
        await item.get("[data-description='delete activity']").trigger("click");
        expect(wrapper.emitted("activityClicked")).toBeUndefined();

        await item.get(".activity-settings-open").trigger("click");
        expect(wrapper.emitted("activityClicked")).toEqual([["activity-test-1"]]);
    });

    it("non-removable", async () => {
        activityStore.setAll([
            testActivity("1", {
                mutable: false,
            }),
        ]);
        await wrapper.vm.$nextTick();
        const items = wrapper.findAll(activityItemSelector);
        expect(items.length).toBe(1);
        const trash = items.at(0).find("[data-icon='trash']");
        expect(trash.exists()).toBeFalsy();
    });

    it("filter activities by title and description", async () => {
        activityStore.setAll([
            testActivity("1"),
            testActivity("2", { title: "something else" }),
            testActivity("3", { title: "SOMETHING different" }),
            testActivity("4", { description: "SOMEthing odd" }),
        ]);
        await wrapper.vm.$nextTick();
        const items = wrapper.findAll(activityItemSelector);
        expect(items.length).toBe(4);
        await testSearch(wrapper, "else", 1);
        await testSearch(wrapper, "someTHING", 3);
        await testSearch(wrapper, "odd", 1);
    });

    describe("built-in activity availability", () => {
        function renderedTitles(settings) {
            return settings.findAll(`${activityItemSelector} .font-weight-bold`).map((title) => title.text());
        }

        async function mountSettings(config, { canUseUnprivilegedTools }) {
            mockConfig.value = config;
            const pinia = createTestingPinia({ createSpy: vi.fn, stubActions: false });
            useUnprivilegedToolStore().canUseUnprivilegedTools = canUseUnprivilegedTools;
            const store = useActivityStore("test-activity-bar-gates");
            const settings = mount(mountTarget, {
                global: { ...getLocalVue(), stubs: { FontAwesomeIcon: { template: "<div></div>" } } },
                pinia,
                props: { query: "", activityBarId: "test-activity-bar-gates" },
            });
            await store.sync();
            await flushPromises();
            return { settings, store };
        }

        it("lists only optional activities when user-defined tools are permitted", async () => {
            const { settings } = await mountSettings(
                { interactivetools_enable: true, llm_api_configured: true },
                { canUseUnprivilegedTools: true },
            );
            const titles = renderedTitles(settings);
            expect(titles).toContain(activityTitle("user-defined-tools"));
            expect(titles).not.toContain(activityTitle("upload"));
            expect(titles).not.toContain(activityTitle("tools"));
        });

        it("updates config-gated activities when configuration arrives without changing saved visibility", async () => {
            const { settings, store } = await mountSettings(null, { canUseUnprivilegedTools: false });
            const interactiveTools = store.getAll().find((activity) => activity.id === "interactivetools");
            interactiveTools.visible = false;
            await nextTick();
            expect(renderedTitles(settings)).not.toContain(activityTitle("interactivetools"));
            expect(renderedTitles(settings)).not.toContain(activityTitle("galaxyai"));

            mockConfig.value = { interactivetools_enable: true, llm_api_configured: false };
            await nextTick();
            expect(renderedTitles(settings)).toContain(activityTitle("interactivetools"));
            expect(renderedTitles(settings)).not.toContain(activityTitle("galaxyai"));
            expect(interactiveTools.visible).toBe(false);

            mockConfig.value = { interactivetools_enable: false, llm_api_configured: true };
            await nextTick();
            expect(renderedTitles(settings)).not.toContain(activityTitle("interactivetools"));
            expect(renderedTitles(settings)).toContain(activityTitle("galaxyai"));
            expect(interactiveTools.visible).toBe(false);
        });

        it("updates Custom Tools when permission changes while keeping always-on activities out", async () => {
            const { settings } = await mountSettings(
                { interactivetools_enable: true, llm_api_configured: true },
                { canUseUnprivilegedTools: false },
            );
            const permissions = useUnprivilegedToolStore();
            expect(renderedTitles(settings)).not.toContain(activityTitle("user-defined-tools"));

            permissions.canUseUnprivilegedTools = true;
            await nextTick();
            expect(renderedTitles(settings)).toContain(activityTitle("user-defined-tools"));
            expect(renderedTitles(settings)).not.toContain(activityTitle("upload"));
            expect(renderedTitles(settings)).not.toContain(activityTitle("tools"));

            permissions.canUseUnprivilegedTools = false;
            await nextTick();
            expect(renderedTitles(settings)).not.toContain(activityTitle("user-defined-tools"));
            expect(renderedTitles(settings)).toContain(activityTitle("histories"));
        });

        it("hides interactive tools and GalaxyAI where the instance does not offer them", async () => {
            const { settings } = await mountSettings({}, { canUseUnprivilegedTools: true });
            const titles = renderedTitles(settings);
            expect(titles).not.toContain(activityTitle("interactivetools"));
            expect(titles).not.toContain(activityTitle("galaxyai"));
            expect(titles).toContain(activityTitle("user-defined-tools"));
        });
    });
});
