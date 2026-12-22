import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { submitOIDCLogon } from "./ExternalIDHelper";
import svc from "./service";

import ExternalIdentities from "./ExternalIdentities.vue";

const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }));

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({
        config: {
            enable_oidc: true,
            oidc: {
                google: { icon: "https://example.org/google.png" },
                keycloak: { label: "Galaxy SSO" },
            },
        },
        user: { get: () => "jane.doe@example.edu" },
    }),
}));

vi.mock("./service", () => ({
    default: {
        getIdentityProviders: vi.fn(),
        disconnectIdentity: vi.fn(),
    },
}));

vi.mock("./ExternalIDHelper", async (importOriginal) => ({
    ...(await importOriginal<object>()),
    submitOIDCLogon: vi.fn(),
}));

vi.mock("@/composables/confirmDialog", () => ({
    useConfirmDialog: () => ({ confirm }),
}));

const localVue = getLocalVue();

const ssoLogin = { id: "1", provider: "keycloak", provider_label: "keycloak", email: "jane.doe@example.edu" };

async function mountWith(identities: object[]) {
    vi.mocked(svc.getIdentityProviders).mockResolvedValue(identities);
    const wrapper = mount(ExternalIdentities as object, {
        global: { ...localVue, stubs: { ...localVue.stubs, BreadcrumbHeading: true } },
    });
    await flushPromises();
    return wrapper;
}

function buttons(wrapper: Awaited<ReturnType<typeof mountWith>>, idp: string) {
    return wrapper.findAll(`#g-card-external-id-${idp} button`).map((b) => b.text());
}

describe("ExternalIdentities.vue", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it("names each provider by its configured label and shows its linked logins", async () => {
        const wrapper = await mountWith([ssoLogin]);

        const sso = wrapper.find("#g-card-external-id-keycloak");
        expect(sso.find("h2").text()).toBe("Galaxy SSO");
        expect(sso.text()).toContain("Linked as jane.doe@example.edu");
        expect(buttons(wrapper, "keycloak")).toEqual(["Disconnect"]);

        const google = wrapper.find("#g-card-external-id-google");
        expect(google.find("h2").text()).toBe("Google");
        expect(google.text()).toContain("Not linked");
        expect(buttons(wrapper, "google")).toEqual(["Link"]);
    });

    it("links a provider and keeps the page's redirect", async () => {
        vi.mocked(submitOIDCLogon).mockResolvedValue(null);
        const previousSearch = window.location.search;
        Object.defineProperty(window.location, "search", {
            configurable: true,
            writable: true,
            value: "?redirect=%2Fworkflows%2Flist",
        });
        try {
            const wrapper = await mountWith([]);

            const link = wrapper.findAll("#g-card-external-id-google button").find((b) => b.text() === "Link");
            await link!.trigger("click");

            expect(submitOIDCLogon).toHaveBeenCalledWith("google", "/workflows/list");
        } finally {
            Object.defineProperty(window.location, "search", {
                configurable: true,
                writable: true,
                value: previousSearch,
            });
        }
    });

    it("disconnects the chosen login after confirmation", async () => {
        confirm.mockResolvedValue(true);
        vi.mocked(svc.disconnectIdentity).mockResolvedValue(undefined);
        const googleLogin = { id: "2", provider: "google", provider_label: "google", email: "jane@gmail.example" };
        const wrapper = await mountWith([ssoLogin, googleLogin]);

        await wrapper
            .find("#g-card-external-id-google button[aria-label='Disconnect Google: jane@gmail.example']")
            .trigger("click");
        await flushPromises();

        expect(svc.disconnectIdentity).toHaveBeenCalledWith(googleLogin);
        expect(wrapper.find("#g-card-external-id-google").text()).toContain("Not linked");
    });

    it("shows no cards until the linked logins have loaded", async () => {
        const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
        vi.mocked(svc.getIdentityProviders).mockRejectedValue(new Error("Service unavailable"));
        const wrapper = mount(ExternalIdentities as object, {
            global: { ...localVue, stubs: { ...localVue.stubs, BreadcrumbHeading: true } },
        });
        await flushPromises();

        expect(wrapper.find(".g-card").exists()).toBe(false);
        expect(wrapper.text()).toContain("Unable to load connected external identities.");
        warn.mockRestore();
    });

    it("lists a linked login whose provider is no longer offered, without a Link button", async () => {
        const wrapper = await mountWith([
            { id: "3", provider: "elixir", provider_label: "elixir", email: "jane@elixir.example" },
        ]);

        expect(wrapper.find("#g-card-external-id-elixir").text()).toContain("Linked as jane@elixir.example");
        expect(buttons(wrapper, "elixir")).toEqual(["Disconnect"]);
    });
});
