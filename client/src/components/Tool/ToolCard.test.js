import { getLocalVue, injectTestRouter } from "@tests/vitest/helpers";
import { setupMockConfig } from "@tests/vitest/mockConfig";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { createPinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { HttpResponse, useServerMock } from "@/api/client/__mocks__";
import { configurationHandler } from "@/api/client/__mocks__/http";
import { useUserStore } from "@/stores/userStore";

import ToolCard from "./ToolCard.vue";

const { server, http } = useServerMock();

vi.mock("@/api/schema");

vi.mock("@/composables/userLocalStorageFromHashedId", async () => {
    const { ref } = await import("vue");
    return {
        useUserLocalStorageFromHashId: (_key, initialValue) => ref(initialValue),
    };
});

const config = { enable_tool_source_display: false };
setupMockConfig(config);

const localVue = getLocalVue();
const router = injectTestRouter(localVue);

describe("ToolCard", () => {
    let wrapper;
    let userStore;

    beforeEach(async () => {
        if (router.currentRoute.value.fullPath !== "/") {
            await router.push("/");
        }

        // some child component must be bypassing useConfig - so we need to explicitly
        // stup the API endpoint also. If you can drop this without request problems in log,
        // this hack can be removed.
        server.use(
            configurationHandler({}),
            http.untyped.get("/api/webhooks", () => {
                return HttpResponse.json([]);
            }),
        );

        const pinia = createPinia();

        wrapper = mount(ToolCard, {
            propsData: {
                id: "identifier",
                version: "version",
                title: "title",
                description: "description",
                sustainVersion: false,
                options: {
                    id: "options.id",
                    name: "options.name",
                    version: "options.version",
                    versions: [],
                    sharable_url: "options.sharable_url",
                    help: "options.help",
                    help_format: "restructuredtext",
                    citations: false,
                },
                messageText: "messageText",
                messageVariant: "warning",
                disabled: false,
            },
            localVue,
            router,
            pinia,
        });
        userStore = useUserStore();
        userStore.currentUser = {
            id: "user.id",
            email: "user.email",
            is_admin: true,
            preferences: {},
        };
        await flushPromises();
    });

    it("shows props", async () => {
        const title = wrapper.find("h1");
        expect(title.text()).toBe("title");

        const description = wrapper.find("span[itemprop='description']");
        expect(description.text()).toBe("description");

        const dropdownHeader = wrapper.find(".tool-dropdown");
        expect(dropdownHeader.attributes("title")).toBe("Options");

        const dropdownItems = wrapper.findAll(".dropdown-item");
        expect(dropdownItems.length).toBe(5);

        const backdrop = wrapper.findAll(".portlet-backdrop");
        expect(backdrop.length).toBe(0);

        await wrapper.setProps({ disabled: true });
        const backdropActive = wrapper.findAll(".portlet-backdrop");
        expect(backdropActive.length).toBe(1);
        await flushPromises();
    });

    it("shows newer version badge when latest version is not active and navigates to the latest alias", async () => {
        await wrapper.setProps({
            version: "1.0",
            options: {
                ...wrapper.props("options"),
                version: "1.0",
                versions: ["1.0", "2.0"],
            },
        });

        const badge = wrapper.find("[data-description='newer tool version']");
        expect(badge.text()).toContain("Newer version available");

        await badge.trigger("click");
        await flushPromises();

        expect(router.currentRoute.value.fullPath).toBe("/?tool_id=identifier&version=latest");
    });

    it("offers a single focusable toggle for each tool menu", async () => {
        await wrapper.setProps({
            version: "1.0",
            options: { ...wrapper.props("options"), versions: ["1.0", "2.0"] },
        });
        for (const menu of [".tool-dropdown", ".tool-versions"]) {
            const toggle = wrapper.get(`${menu} button.dropdown-toggle`);
            expect(toggle.find("button, a, [tabindex]").exists()).toBe(false);
            expect(toggle.attributes("aria-label")).toBeTruthy();
            await toggle.trigger("keydown", { key: "ArrowDown" });
            await flushPromises();
            expect(toggle.attributes("aria-expanded")).toBe("true");
            await toggle.trigger("keydown", { key: "Escape" });
        }
    });

    it("renders header buttons inside the tool button group", async () => {
        const slotted = mount(ToolCard, {
            propsData: wrapper.props(),
            slots: {
                "header-buttons": '<button class="slotted-header-button" />',
            },
            localVue,
            router,
            pinia: createPinia(),
        });
        await flushPromises();
        const group = slotted.get(".tool-card-buttons");
        expect(group.find(".slotted-header-button").exists()).toBe(true);
        expect(group.find(".tool-dropdown").exists()).toBe(true);
    });

    it("does not show newer version badge for the latest lineage version", async () => {
        await wrapper.setProps({
            version: "2.0",
            options: {
                ...wrapper.props("options"),
                version: "2.0",
                versions: ["1.0", "2.0"],
            },
        });

        expect(wrapper.find("[data-description='newer tool version']").exists()).toBe(false);
    });

    it("does not show newer version badge for single-version tools", async () => {
        await wrapper.setProps({
            version: "1.0",
            options: {
                ...wrapper.props("options"),
                version: "1.0",
                versions: ["1.0"],
            },
        });

        expect(wrapper.find("[data-description='newer tool version']").exists()).toBe(false);
    });
});
