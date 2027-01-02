import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useServerMock } from "@/api/client/__mocks__";

import InstallationSettings from "./InstallationSettings.vue";

vi.mock("app");
// Mock the useConfig composable
vi.mock("@/composables/config", () => ({
    useConfig: () => ({
        config: {
            install_tool_dependencies: true,
            install_repository_dependencies: true,
            install_resolver_dependencies: true,
        },
        isConfigLoaded: true,
    }),
}));

const localVue = getLocalVue();

const { server, http } = useServerMock();

function mountSettings(propsData = {}) {
    return mount(InstallationSettings, {
        propsData: {
            repo: {
                long_description: "long_description",
                description: "description",
                owner: "owner",
                name: "name",
            },
            changesetRevision: "changesetRevision",
            requiresPanel: true,
            toolshedUrl: "toolshedUrl",
            ...propsData,
        },
        localVue,
    });
}

describe("InstallationSettings", () => {
    beforeEach(() => {
        server.use(
            http.get("/api/configuration/dynamic_tool_confs", ({ response }) => {
                return response(200).json([]);
            }),
        );
    });

    it("test tool repository installer interface", () => {
        const wrapper = mountSettings({ currentPanel: {} });
        expect(wrapper.find(".g-modal-title").text()).toBe("Installing 'name'");
        expect(wrapper.find(".description").text()).toBe("long_description");
        expect(wrapper.find(".revision").text()).toBe("owner rev. changesetRevision");

        const sectionInput = wrapper.get("#repository-target-section");
        expect(wrapper.get('label[for="repository-target-section"]').text()).toBe("Target Section:");
        expect(sectionInput.attributes("list")).toBe("sectionSelect");

        expect(wrapper.vm.installToolDependencies).toBe(true);
        expect(wrapper.vm.installRepositoryDependencies).toBe(true);
        expect(wrapper.vm.installResolverDependencies).toBe(true);
    });

    it("offers no sections while the tool panel is loading", () => {
        const wrapper = mountSettings();
        expect(wrapper.find("#repository-target-section").exists()).toBe(true);
        expect(wrapper.findAll("#sectionSelect option").length).toBe(0);
    });
});
