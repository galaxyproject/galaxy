import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { userLogout } from "@/utils/logout";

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

vi.mock("@/utils/logout", () => ({ userLogout: vi.fn() }));

vi.mock("@/composables/confirmDialog", () => ({
    useConfirmDialog: () => ({ confirm }),
}));

const localVue = getLocalVue();

const refusal = { response: { status: 404, data: { err_msg: "This login is not linked to your account." } } };

const ssoLogin = { id: "1", provider: "keycloak", provider_label: "keycloak", email: "jane.doe@example.edu" };

async function mountWith(identities: object[]) {
    vi.mocked(svc.getIdentityProviders).mockResolvedValue(identities);
    const wrapper = mount(ExternalIdentities as object, {
        global: { ...localVue, stubs: { ...localVue.stubs, BreadcrumbHeading: true } },
    });
    await flushPromises();
    return wrapper;
}

function rows(wrapper: Awaited<ReturnType<typeof mountWith>>) {
    return wrapper.findAll(".external-id-row").map((row) => ({
        name: row.find("img").exists() ? row.find("img").attributes("alt") : row.find("b").text(),
        email: row.find(".external-id-email").text(),
        buttons: row.findAll("button").map((b) => b.text()),
    }));
}

function linkButtons(wrapper: Awaited<ReturnType<typeof mountWith>>) {
    // An image button is named by its image, as on the login page; a text button by its text.
    return wrapper
        .findAll(".external-id-buttons button")
        .map((b) => (b.find("img").exists() ? b.find("img").attributes("alt") : b.text()));
}

describe("ExternalIdentities.vue", () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it("lists linked logins and offers the providers not linked yet", async () => {
        const wrapper = await mountWith([ssoLogin]);

        expect(rows(wrapper)).toEqual([{ name: "Galaxy SSO", email: "jane.doe@example.edu", buttons: ["Disconnect"] }]);
        expect(linkButtons(wrapper)).toEqual(["Sign in with Google"]);
        expect(wrapper.find(".external-id-buttons img").attributes("src")).toBe("https://example.org/google.png");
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

            await wrapper.find("img[alt='Sign in with Google']").trigger("click");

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

        await wrapper.find("button[aria-label='Disconnect Google: jane@gmail.example']").trigger("click");
        await flushPromises();

        expect(svc.disconnectIdentity).toHaveBeenCalledWith(googleLogin);
        expect(rows(wrapper).map((row) => row.email)).toEqual(["jane.doe@example.edu"]);
        expect(linkButtons(wrapper)).toEqual(["Sign in with Google"]);
    });

    it("keeps the login and shows the error when disconnecting fails", async () => {
        confirm.mockResolvedValue(true);
        vi.mocked(svc.disconnectIdentity).mockRejectedValue(refusal);
        const googleLogin = { id: "2", provider: "google", provider_label: "google", email: "jane@gmail.example" };
        const wrapper = await mountWith([ssoLogin, googleLogin]);

        await wrapper.find("button[aria-label='Disconnect Google: jane@gmail.example']").trigger("click");
        await flushPromises();

        expect(rows(wrapper).map((row) => row.email)).toEqual(["jane.doe@example.edu", "jane@gmail.example"]);
        expect(linkButtons(wrapper)).toEqual([]);
        expect(wrapper.text()).toContain("This login is not linked to your account.");
    });

    it("logs out only after the last login is disconnected", async () => {
        confirm.mockResolvedValue(true);
        let finishDisconnect = () => {};
        vi.mocked(svc.disconnectIdentity).mockReturnValue(new Promise<void>((resolve) => (finishDisconnect = resolve)));
        const wrapper = await mountWith([ssoLogin]);

        await wrapper.find(".external-id-row button").trigger("click");
        await flushPromises();
        expect(svc.disconnectIdentity).toHaveBeenCalledWith(ssoLogin);
        expect(userLogout).not.toHaveBeenCalled();

        finishDisconnect();
        await flushPromises();
        expect(userLogout).toHaveBeenCalledOnce();
    });

    it("does not log out when disconnecting the last login fails", async () => {
        confirm.mockResolvedValue(true);
        vi.mocked(svc.disconnectIdentity).mockRejectedValue(refusal);
        const wrapper = await mountWith([ssoLogin]);

        await wrapper.find(".external-id-row button").trigger("click");
        await flushPromises();

        expect(userLogout).not.toHaveBeenCalled();
        expect(rows(wrapper)).toHaveLength(1);
        expect(wrapper.text()).toContain("This login is not linked to your account.");
    });

    it("shows no logins or buttons until the linked logins have loaded", async () => {
        const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
        vi.mocked(svc.getIdentityProviders).mockRejectedValue(new Error("Service unavailable"));
        const wrapper = mount(ExternalIdentities as object, {
            global: { ...localVue, stubs: { ...localVue.stubs, BreadcrumbHeading: true } },
        });
        await flushPromises();

        expect(rows(wrapper)).toEqual([]);
        expect(wrapper.find(".external-id-buttons").exists()).toBe(false);
        expect(wrapper.text()).toContain("Unable to load connected external identities.");
        warn.mockRestore();
    });

    it("lists a linked login whose provider is no longer offered, and does not offer to link it", async () => {
        const wrapper = await mountWith([
            { id: "3", provider: "elixir", provider_label: "elixir", email: "jane@elixir.example" },
        ]);

        expect(rows(wrapper)).toEqual([{ name: "Elixir", email: "jane@elixir.example", buttons: ["Disconnect"] }]);
        expect(linkButtons(wrapper)).toEqual(["Sign in with Google", "Link Galaxy SSO"]);
    });
});
