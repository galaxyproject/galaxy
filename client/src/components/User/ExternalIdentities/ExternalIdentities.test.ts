import { getLocalVue } from "@tests/vitest/helpers";
import { mount } from "@vue/test-utils";
import flushPromises from "flush-promises";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { userLogout } from "@/utils/logout";

import svc from "./service";

import ExternalIdentities from "./ExternalIdentities.vue";

const { confirm } = vi.hoisted(() => ({ confirm: vi.fn() }));

vi.mock("@/app", () => ({
    getGalaxyInstance: () => ({
        config: { enable_oidc: true },
        user: { get: () => "jane.doe@example.edu" },
    }),
}));

vi.mock("./service", () => ({
    default: {
        getIdentityProviders: vi.fn(),
        disconnectIdentity: vi.fn(),
    },
}));

vi.mock("@/utils/logout", () => ({ userLogout: vi.fn() }));

vi.mock("@/composables/confirmDialog", () => ({
    useConfirmDialog: () => ({ confirm }),
}));

const localVue = getLocalVue();

const refusal = { response: { status: 404, data: { err_msg: "This login is not linked to your account." } } };

const firstLogin = { id: "1", provider: "google-openidconnect", provider_label: "google", email: "first@example.edu" };
const secondLogin = { ...firstLogin, id: "2", email: "second@example.edu" };

async function mountWith(identities: object[]) {
    vi.mocked(svc.getIdentityProviders).mockResolvedValue(identities);
    const wrapper = mount(ExternalIdentities as object, {
        global: { ...localVue, stubs: { ...localVue.stubs, ExternalLogin: true } },
    });
    await flushPromises();
    return wrapper;
}

function disconnectButtons(wrapper: Awaited<ReturnType<typeof mountWith>>) {
    return wrapper.findAll("button").filter((b) => b.text().startsWith("Disconnect"));
}

function linkedEmails(wrapper: Awaited<ReturnType<typeof mountWith>>) {
    return disconnectButtons(wrapper).map((b) => b.text().split(" - ")[1]?.trim());
}

describe("ExternalIdentities.vue", () => {
    beforeEach(() => {
        vi.clearAllMocks();
        confirm.mockResolvedValue(true);
    });

    it("names each disconnect button after its login", async () => {
        const wrapper = await mountWith([firstLogin, secondLogin]);

        // An aria-label would replace the text as the accessible name.
        expect(disconnectButtons(wrapper).map((b) => b.attributes("aria-label"))).toEqual([undefined, undefined]);
        expect(linkedEmails(wrapper)).toEqual(["first@example.edu", "second@example.edu"]);
    });

    it("disconnects the chosen login after confirmation", async () => {
        vi.mocked(svc.disconnectIdentity).mockResolvedValue(undefined);
        const wrapper = await mountWith([firstLogin, secondLogin]);

        await disconnectButtons(wrapper)[1]!.trigger("click");
        await flushPromises();

        expect(svc.disconnectIdentity).toHaveBeenCalledWith(secondLogin);
        expect(linkedEmails(wrapper)).toEqual(["first@example.edu"]);
        expect(userLogout).not.toHaveBeenCalled();
    });

    it("keeps the login and shows the error when disconnecting fails", async () => {
        vi.mocked(svc.disconnectIdentity).mockRejectedValue(refusal);
        const wrapper = await mountWith([firstLogin, secondLogin]);

        await disconnectButtons(wrapper)[1]!.trigger("click");
        await flushPromises();

        expect(linkedEmails(wrapper)).toEqual(["first@example.edu", "second@example.edu"]);
        expect(wrapper.text()).toContain("This login is not linked to your account.");
    });

    it("logs out only after the last login is disconnected", async () => {
        let finishDisconnect = () => {};
        vi.mocked(svc.disconnectIdentity).mockReturnValue(new Promise<void>((resolve) => (finishDisconnect = resolve)));
        const wrapper = await mountWith([firstLogin]);

        await disconnectButtons(wrapper)[0]!.trigger("click");
        await flushPromises();
        expect(svc.disconnectIdentity).toHaveBeenCalledWith(firstLogin);
        expect(userLogout).not.toHaveBeenCalled();

        finishDisconnect();
        await flushPromises();
        expect(userLogout).toHaveBeenCalledOnce();
    });

    it("does not log out when disconnecting the last login fails", async () => {
        vi.mocked(svc.disconnectIdentity).mockRejectedValue(refusal);
        const wrapper = await mountWith([firstLogin]);

        await disconnectButtons(wrapper)[0]!.trigger("click");
        await flushPromises();

        expect(userLogout).not.toHaveBeenCalled();
        expect(linkedEmails(wrapper)).toEqual(["first@example.edu"]);
        expect(wrapper.text()).toContain("This login is not linked to your account.");
    });
});
